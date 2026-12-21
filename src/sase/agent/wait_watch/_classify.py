"""Classify wait target state from one artifact snapshot."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import asdict

from sase.agent.names._common import is_process_alive
from sase.core.agent_scan_wire import (
    AgentArtifactRecordWire,
    AgentArtifactScanWire,
)
from sase.core.dismissed_agent_completion import (
    FAILURE_OUTCOMES,
    KNOWN_DONE_OUTCOMES,
    WAIT_SUCCESS_OUTCOMES,
    effective_done_outcome,
)
from sase.plan_chain import AGENT_SESSION_TURN_KEY

from ._resolve import LivenessChecker, record_is_live, record_name, target_records
from ._types import (
    WaitMemberState,
    WaitState,
    WaitTarget,
    WaitTargetKind,
    WaitTargetState,
    is_blocked_state,
)


def classify_wait_targets(
    targets: Sequence[WaitTarget],
    snapshot: AgentArtifactScanWire,
    *,
    wait_blocked: bool = False,
    liveness_checker: LivenessChecker = is_process_alive,
) -> tuple[WaitTargetState, ...]:
    """Classify every target from a single already-loaded artifact snapshot."""

    records = tuple(snapshot.records)
    return tuple(
        classify_wait_target(
            target,
            records,
            wait_blocked=wait_blocked,
            liveness_checker=liveness_checker,
        )
        for target in targets
    )


def classify_wait_target(
    target: WaitTarget,
    records: Sequence[AgentArtifactRecordWire],
    *,
    wait_blocked: bool = False,
    liveness_checker: LivenessChecker = is_process_alive,
) -> WaitTargetState:
    """Classify one target from the same snapshot used for its peers."""

    target_member_records = _member_records_for_target(target, records)
    if not target_member_records:
        return _missing_target_state(
            target,
            records,
            wait_blocked=wait_blocked,
            liveness_checker=liveness_checker,
        )
    member_states = tuple(
        _classify_record(record, liveness_checker) for record in target_member_records
    )
    aggregate_states = member_states
    if target.kind is WaitTargetKind.AGENT_SESSION:
        # A readopted monitor that completed with no follow-up owed releases
        # a session wait while the failed starter stays failed on disk. Filter
        # only the aggregate; the original member outcomes stay in the JSON
        # for diagnosis, and exact-turn, workflow, and clan waits keep their
        # own semantics.
        try:
            superseded_dirs = _readopted_superseded_dirs(target_member_records)
        except Exception:  # noqa: BLE001 - readoption proof fails closed.
            superseded_dirs = frozenset()
        if superseded_dirs:
            aggregate_states = (
                tuple(
                    state
                    for state, record in zip(
                        member_states, target_member_records, strict=False
                    )
                    if _canonical_record_dir(record.artifact_dir) not in superseded_dirs
                )
                or member_states
            )
    target_state = _aggregate_member_states(aggregate_states, wait_blocked=wait_blocked)
    return WaitTargetState(
        target=target,
        state=target_state,
        members=member_states,
        reason=_target_reason(target_state, aggregate_states),
    )


def _canonical_record_dir(value: str) -> str:
    try:
        from sase.core.wait_dependency_resolution._artifact_state import (
            artifact_dir_key,
        )

        return artifact_dir_key(value)
    except Exception:  # noqa: BLE001 - canonicalization failure keeps the raw path.
        return value


def _readopted_superseded_dirs(
    records: Sequence[AgentArtifactRecordWire],
) -> frozenset[str]:
    """Return canonical starter dirs proven recovered by a readopted monitor."""
    from sase.core.wait_dependency_resolution._artifact_state import (
        done_outcome_from_data,
        finished_at_from_done,
        monitor_raw_facts_from_markers,
        turn_followup_handoff_agent,
        turn_followup_outcome,
        turn_member_kind_for_meta,
    )
    from sase.core.wait_dependency_resolution._readopted import (
        readopted_superseded_starters,
    )
    from sase.core.wait_dependency_resolution._scope import artifact_row_identity
    from sase.core.wait_dependency_resolution._types import ArtifactCandidate

    candidates: list[ArtifactCandidate] = []
    for record in records:
        meta_dict = asdict(record.agent_meta) if record.agent_meta is not None else {}
        if record.done is not None and record.has_done_marker:
            done_dict: dict[str, object] | None = asdict(record.done)
        elif record.has_done_marker:
            done_dict = {}
        else:
            done_dict = None
        try:
            identity = artifact_row_identity(meta_dict)
        except Exception:  # noqa: BLE001 - malformed meta skips readoption.
            continue
        try:
            monitor_facts = monitor_raw_facts_from_markers(meta_dict, done_dict)
        except Exception:  # noqa: BLE001 - malformed markers fail closed.
            monitor_facts = {}
        try:
            outcome = done_outcome_from_data(done_dict)
        except Exception:  # noqa: BLE001 - malformed done fails closed.
            outcome = None
        try:
            turn_kind = turn_member_kind_for_meta(meta_dict)
        except Exception:  # noqa: BLE001 - malformed meta fails closed.
            turn_kind = None
        try:
            finished = (
                finished_at_from_done(done_dict) if done_dict is not None else None
            )
        except Exception:  # noqa: BLE001 - malformed done fails closed.
            finished = None
        try:
            followup_agent = turn_followup_handoff_agent(
                meta_dict,
                done_dict,
                artifacts_dir=record.artifact_dir,
            )
        except Exception:  # noqa: BLE001 - malformed markers fail closed.
            followup_agent = None
        try:
            followup_outcome = turn_followup_outcome(meta_dict, done_dict)
        except Exception:  # noqa: BLE001 - malformed markers fail closed.
            followup_outcome = None
        parent = meta_dict.get("parent_timestamp")
        parent_timestamp = parent if isinstance(parent, str) else None
        session = identity.agent_session_name
        if session is None and record.agent_meta is not None:
            session = record.agent_meta.agent_session
        candidates.append(
            ArtifactCandidate(
                name=record.agent_meta.name
                if record.agent_meta is not None and record.agent_meta.name
                else (identity.name or record.timestamp),
                timestamp=record.timestamp,
                project_name=record.project_name,
                artifact_dir=record.artifact_dir,
                parent_timestamp=parent_timestamp,
                agent_session_name=session,
                is_resolved=False,
                is_done=bool(record.has_done_marker),
                is_identity_success=False,
                has_done_marker=bool(record.has_done_marker),
                outcome=outcome,
                turn_followup_agent=followup_agent,
                turn_followup_outcome=followup_outcome,
                turn_member_kind=turn_kind,
                finished_at=finished,
                monitor_id=monitor_facts.get("monitor_id")
                if isinstance(monitor_facts, dict)
                else None,
                monitor_state=monitor_facts.get("monitor_state")
                if isinstance(monitor_facts, dict)
                else None,
                monitor_settled=monitor_facts.get("monitor_settled")
                if isinstance(monitor_facts, dict)
                else None,
                monitor_exit_code=monitor_facts.get("monitor_exit_code")
                if isinstance(monitor_facts, dict)
                else None,
                monitor_next_action=monitor_facts.get("monitor_next_action")
                if isinstance(monitor_facts, dict)
                else None,
                monitor_completion_ref=monitor_facts.get("monitor_completion_ref")
                if isinstance(monitor_facts, dict)
                else None,
                monitor_followup_error=monitor_facts.get("monitor_followup_error")
                if isinstance(monitor_facts, dict)
                else None,
            )
        )
    return readopted_superseded_starters(tuple(candidates))


def _member_records_for_target(
    target: WaitTarget,
    records: Sequence[AgentArtifactRecordWire],
) -> tuple[AgentArtifactRecordWire, ...]:
    selected = target_records(target, records)
    if target.kind is not WaitTargetKind.AGENT:
        return selected
    if not selected:
        return ()
    return (_follow_retry_chain(selected[0], records),)


def _missing_target_state(
    target: WaitTarget,
    records: Sequence[AgentArtifactRecordWire],
    *,
    wait_blocked: bool = False,
    liveness_checker: LivenessChecker = is_process_alive,
) -> WaitTargetState:
    """Classify a wait target whose artifacts are gone from the snapshot.

    The healer's forced-reuse wipe removes the failed row, so an
    identity-pinned wait can outlive its directory. When the restart
    ledger names a replacement, classify the replacement instead; when a
    recovery is still in flight, stay parked instead of going terminal.
    """
    from sase.agent.auto_restart.forward import (
        find_replacement_artifacts_dir,
        recovery_in_flight,
    )

    old_dir = target.artifact_dir
    if old_dir:
        replacement = find_replacement_artifacts_dir(old_dir)
        if replacement:
            matches = [
                record for record in records if record.artifact_dir == replacement
            ]
            if matches:
                record = _follow_retry_chain(matches[0], records)
                member = _classify_record(record, liveness_checker)
                state = _aggregate_member_states((member,), wait_blocked=wait_blocked)
                return WaitTargetState(
                    target=target,
                    state=state,
                    members=(member,),
                    reason=(
                        "followed auto-restart replacement"
                        + (f": {member.reason}" if member.reason else "")
                    ),
                )
        if recovery_in_flight(old_dir):
            return WaitTargetState(
                target=target,
                state=WaitState.WAITING,
                reason="auto-restart recovery in flight",
            )
    return WaitTargetState(
        target=target,
        state=WaitState.STALLED,
        reason="target artifact is missing",
    )


def _classify_record(
    record: AgentArtifactRecordWire,
    liveness_checker: LivenessChecker,
) -> WaitMemberState:
    outcome = _record_done_outcome(record)
    if record.has_done_marker:
        if outcome in WAIT_SUCCESS_OUTCOMES:
            return _member(record, WaitState.SUCCEEDED, outcome)
        if outcome == "hijacked":
            return _member(record, WaitState.NEEDS_INPUT, outcome, "hijacked")
        if outcome in FAILURE_OUTCOMES:
            return _member(record, WaitState.FAILED, outcome)
        if outcome in KNOWN_DONE_OUTCOMES or outcome is not None:
            return _member(record, WaitState.TERMINAL_OTHER, outcome)
        return _member(record, WaitState.TERMINAL_OTHER, None, "unreadable done marker")

    live = record_is_live(record, liveness_checker)
    if record.pending_question is not None:
        return _member(record, WaitState.NEEDS_INPUT, reason="pending question")
    if live and _waiting_slot_requested(record):
        return _member(record, WaitState.QUEUED, reason="runner slot requested")
    if live and _wait_dependencies(record):
        return _member(record, WaitState.WAITING, reason="waiting on dependencies")
    if not live and _has_plan_path(record):
        return _member(record, WaitState.NEEDS_REVIEW, reason="plan awaits review")
    if not live:
        return _member(record, WaitState.STALLED, reason="process exited without done")
    state = WaitState.RUNNING if _has_started(record) else WaitState.STARTING
    return _member(record, state)


def _aggregate_member_states(
    members: Sequence[WaitMemberState],
    *,
    wait_blocked: bool,
) -> WaitState:
    member_states = tuple(member.state for member in members)
    if any(state is WaitState.FAILED for state in member_states):
        return WaitState.FAILED
    if any(state is WaitState.TERMINAL_OTHER for state in member_states):
        return WaitState.TERMINAL_OTHER
    if any(is_blocked_state(state) for state in member_states):
        if not wait_blocked or all(
            state is WaitState.SUCCEEDED or is_blocked_state(state)
            for state in member_states
        ):
            return _first_present(
                member_states,
                (WaitState.NEEDS_INPUT, WaitState.NEEDS_REVIEW, WaitState.STALLED),
            )
    if all(state is WaitState.SUCCEEDED for state in member_states):
        return WaitState.SUCCEEDED
    return _first_present(
        member_states,
        (WaitState.QUEUED, WaitState.WAITING, WaitState.RUNNING, WaitState.STARTING),
    )


def _first_present(
    states: Sequence[WaitState],
    precedence: Sequence[WaitState],
) -> WaitState:
    for state in precedence:
        if state in states:
            return state
    return states[0] if states else WaitState.STALLED


def _target_reason(
    state: WaitState,
    members: Sequence[WaitMemberState],
) -> str | None:
    if len(members) == 1:
        return members[0].reason
    for member in members:
        if member.state is state and member.reason:
            return f"{member.name}: {member.reason}"
    return None


def _follow_retry_chain(
    record: AgentArtifactRecordWire,
    records: Sequence[AgentArtifactRecordWire],
) -> AgentArtifactRecordWire:
    by_project_workflow_timestamp = {
        (
            candidate.project_name,
            candidate.workflow_dir_name,
            candidate.timestamp,
        ): candidate
        for candidate in records
    }
    current = record
    seen: set[tuple[str, str, str]] = set()
    while True:
        key = (current.project_name, current.workflow_dir_name, current.timestamp)
        if key in seen:
            return current
        seen.add(key)
        retry_timestamp = _retry_successor_timestamp(current)
        if retry_timestamp is None:
            return current
        successor = by_project_workflow_timestamp.get(
            (current.project_name, current.workflow_dir_name, retry_timestamp)
        )
        if successor is None:
            return current
        current = successor


def _retry_successor_timestamp(record: AgentArtifactRecordWire) -> str | None:
    if record.done is not None and record.done.retried_as_timestamp:
        return record.done.retried_as_timestamp
    if record.agent_meta is not None and record.agent_meta.retried_as_timestamp:
        return record.agent_meta.retried_as_timestamp
    return None


def _record_done_outcome(record: AgentArtifactRecordWire) -> str | None:
    if record.done is None:
        return None
    done_data: dict[str, object] = {"outcome": record.done.outcome}
    if record.done.agent_session_turn is not None:
        done_data[AGENT_SESSION_TURN_KEY] = asdict(record.done.agent_session_turn)
    if record.done.recovery is not None:
        done_data["recovery"] = asdict(record.done.recovery)
    return effective_done_outcome(done_data)


def _member(
    record: AgentArtifactRecordWire,
    state: WaitState,
    outcome: str | None = None,
    reason: str | None = None,
) -> WaitMemberState:
    return WaitMemberState(
        name=record_name(record),
        artifact_dir=record.artifact_dir,
        state=state,
        outcome=outcome,
        project_name=record.project_name,
        timestamp=record.timestamp,
        reason=reason,
    )


def _waiting_slot_requested(record: AgentArtifactRecordWire) -> bool:
    return bool(record.waiting is not None and record.waiting.slot_requested_at)


def _wait_dependencies(record: AgentArtifactRecordWire) -> bool:
    if record.waiting is not None and (
        record.waiting.waiting_for
        or record.waiting.wait_for_beads
        or record.waiting.wait_for_hoods
    ):
        return True
    meta = record.agent_meta
    return bool(
        meta is not None
        and (meta.wait_for or meta.wait_for_beads or meta.wait_for_hoods)
    )


def _has_plan_path(record: AgentArtifactRecordWire) -> bool:
    if record.plan_path is not None and record.plan_path.plan_path:
        return True
    meta = record.agent_meta
    return bool(meta is not None and meta.plan_path)


def _has_started(record: AgentArtifactRecordWire) -> bool:
    meta = record.agent_meta
    if meta is None:
        return False
    return bool(meta.run_started_at or meta.wait_completed_at)
