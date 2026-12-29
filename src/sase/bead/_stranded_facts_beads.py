"""Per-bead stranded-work facts assembled from snapshot rows and members."""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path
from typing import Any

from sase.bead.standing import scheduler_managed
from sase.bead._stranded_facts_members import epoch, member_facts, record_is_remote
from sase.bead._stranded_facts_snapshot import (
    record_matches_assignee,
    session_record_cache,
)
from sase.bead.completion_failure_codec import completion_failure_to_dict
from sase.bead.model import BeadTier, Issue, IssueType
from sase.core.agent_scan_wire import AgentArtifactRecordWire
from sase.core.stranded_work_facade import STRANDED_WORK_WIRE_SCHEMA_VERSION
from sase.core.wait_dependency_resolution._types import (
    SUCCESSFUL_TURN_FOLLOWUP_OUTCOMES,
)
from sase.finalizers.declaration_manifest import (
    commit_bead_actions,
    load_latest_finalizer_submission,
)

SETTLE_GRACE_SECONDS = 120.0


def empty_payload(moment: float) -> dict[str, Any]:
    """Return an empty reducer payload stamped at *moment*."""
    return {
        "schema_version": STRANDED_WORK_WIRE_SCHEMA_VERSION,
        "now": moment,
        "settle_grace_seconds": SETTLE_GRACE_SECONDS,
        "beads": [],
    }


def payload_for_snapshot(
    project: str,
    moment: float,
    candidates: list[Issue],
    context: list[Issue],
    *,
    own_launch_proc_id: str | None = None,
) -> dict[str, Any]:
    """Build reducer input for one snapshot's candidate and context rows.

    *own_launch_proc_id* is the proc of a launch that asks for itself: its own
    relaunch hold does not count.
    """
    candidates = [issue for issue in candidates if not scheduler_managed(issue)]
    sessions = session_record_cache(
        project,
        {key for issue in candidates for key in _session_keys_for_issue(issue)},
    )
    try:
        from sase.bead.relaunch_hold import active_relaunch_held_beads

        held_beads = active_relaunch_held_beads(
            project, now=moment, own_launch_proc_id=own_launch_proc_id
        )
    except Exception:  # noqa: BLE001 - hold failures never break collection.
        held_beads = frozenset()
    beads = [
        _bead_facts(issue, sessions, candidate=True, held_beads=held_beads)
        for issue in candidates
    ]
    seen = {issue.id for issue in candidates}
    for issue in context:
        if issue.id in seen:
            continue
        seen.add(issue.id)
        beads.append(_bead_facts(issue, sessions, candidate=False))
    return {
        "schema_version": STRANDED_WORK_WIRE_SCHEMA_VERSION,
        "now": moment,
        "settle_grace_seconds": SETTLE_GRACE_SECONDS,
        "beads": beads,
    }


def titles_for_snapshot(
    candidates: list[Issue], context: list[Issue]
) -> dict[str, str]:
    """Return bead-id to title for every issue in the snapshot."""
    titles: dict[str, str] = {}
    for issue in (*candidates, *context):
        if issue.id and issue.id not in titles:
            titles[issue.id] = issue.title
    return titles


def _session_keys_for_issue(issue: Issue) -> tuple[str, ...]:
    keys: list[str] = []
    assignee = issue.assignee.strip()
    if assignee:
        keys.append(assignee)
    failure = issue.completion_failure
    if failure is not None:
        agent_name = failure.agent_name.strip()
        if agent_name and agent_name not in keys:
            keys.append(agent_name)
    return tuple(keys)


def _bead_facts(
    issue: Issue,
    sessions: dict[str, tuple[list[AgentArtifactRecordWire], bool]],
    *,
    candidate: bool,
    held_beads: frozenset[str] = frozenset(),
) -> dict[str, Any]:
    assignee = issue.assignee.strip() or None
    records_available = True
    records: list[AgentArtifactRecordWire] = []
    if candidate:
        records, records_available = _records_for_issue(issue, sessions)
    members = [member_facts(record) for record in records] if candidate else []
    if candidate:
        _attach_live_monitor_followup_handoffs(members, _session_keys_for_issue(issue))
        attach_declared_bead_action(members)
    failure = issue.completion_failure
    facts: dict[str, Any] = {
        "id": issue.id,
        "kind": _bead_kind(issue),
        "status": issue.status.value,
        "candidate": candidate,
        "assignee": assignee,
        "parent_id": issue.parent_id,
        "closed_at": epoch(issue.closed_at),
        "records_available": records_available,
        "members": members,
        "completion_failure": (
            completion_failure_to_dict(failure) if failure is not None else None
        ),
    }
    if candidate and issue.id in held_beads:
        facts["relaunch_in_flight"] = True
    return facts


def _records_for_issue(
    issue: Issue,
    sessions: dict[str, tuple[list[AgentArtifactRecordWire], bool]],
) -> tuple[list[AgentArtifactRecordWire], bool]:
    keys = _session_keys_for_issue(issue)
    if not keys:
        return [], True
    merged: list[AgentArtifactRecordWire] = []
    seen_dirs: set[str] = set()
    available = False
    for key in keys:
        key_records, key_available = sessions.get(key, ([], False))
        available = available or key_available
        for record in key_records:
            artifact_dir = record.artifact_dir
            if artifact_dir in seen_dirs:
                continue
            seen_dirs.add(artifact_dir)
            merged.append(record)
    return merged, available


def _bead_kind(issue: Issue) -> str:
    if issue.issue_type is IssueType.TASK:
        return "task"
    if issue.issue_type is IssueType.PLAN:
        return "epic" if issue.tier is BeadTier.EPIC else "plan"
    return "phase"


def _attach_live_monitor_followup_handoffs(
    members: list[dict[str, Any]],
    session_keys: tuple[str, ...],
) -> None:
    """Mark live monitor follow-ups and refresh a just-published receiver.

    Mutates *members* in place. Never writes a synthetic handoff marker to
    disk. Existing ``handoff_inflight`` flags are preserved.
    """
    original_names = {
        name
        for member in members
        if isinstance((name := member.get("name")), str) and name
    }
    original_dirs = {
        directory
        for member in members
        if isinstance((directory := member.get("artifact_dir")), str) and directory
    }
    monitors = [
        member
        for member in members
        if member.get("turn_kind") == "monitor"
        and not member.get("remote")
        and member.get("followup_outcome") in SUCCESSFUL_TURN_FOLLOWUP_OUTCOMES
        and isinstance(member.get("artifact_dir"), str)
        and member.get("artifact_dir")
        and isinstance(member.get("followup_agent"), str)
        and member["followup_agent"]
        and member["followup_agent"] not in original_names
        and not member.get("handoff_inflight")
    ]
    if not monitors:
        return
    from sase.monitor.delivery_receipts import (
        receiver_launch_strictly_alive,
        receiver_launches_for_identity,
        validated_receiver_artifacts_dir,
    )

    for member in monitors:
        artifact_dir = member["artifact_dir"]
        identity = member["followup_agent"]
        receipts = receiver_launches_for_identity(artifact_dir, identity)
        if any(
            receiver_launch_strictly_alive(receipt, identity) for receipt in receipts
        ):
            member["handoff_inflight"] = True
            continue
        for receipt in receipts:
            _try_refresh_published_receiver(
                members,
                member,
                receipt,
                session_keys=session_keys,
                original_dirs=original_dirs,
                validated_receiver_artifacts_dir=validated_receiver_artifacts_dir,
            )


def _try_refresh_published_receiver(
    members: list[dict[str, Any]],
    member: Mapping[str, Any],
    receipt: Mapping[str, Any],
    *,
    session_keys: tuple[str, ...],
    original_dirs: set[str],
    validated_receiver_artifacts_dir: Any,
) -> None:
    receiver_dir = validated_receiver_artifacts_dir(receipt, member.get("artifact_dir"))
    if receiver_dir is None:
        return
    path = str(receiver_dir)
    try:
        from sase.core.agent_scan_facade import scan_agent_artifact_dirs
        from sase.core.agent_scan_wire import AgentArtifactScanOptionsWire
        from sase.core.paths import sase_projects_dir

        scan = scan_agent_artifact_dirs(
            sase_projects_dir(),
            [path],
            AgentArtifactScanOptionsWire(
                include_prompt_step_markers=False,
                include_raw_prompt_snippets=False,
            ),
        )
    except Exception:  # noqa: BLE001 - missing evidence leaves facts unchanged.
        return
    if not scan.records:
        return
    record = scan.records[0]
    if record_is_remote(record):
        return
    name = ""
    if record.agent_meta is not None and record.agent_meta.name:
        name = record.agent_meta.name
    elif record.done is not None and record.done.name:
        name = record.done.name
    if name != member.get("followup_agent"):
        return
    if not any(record_matches_assignee(record, key) for key in session_keys):
        return
    facts = member_facts(record)
    existing = next(
        (
            index
            for index, current in enumerate(members)
            if current.get("artifact_dir") == record.artifact_dir
        ),
        None,
    )
    if existing is not None:
        members[existing] = facts
    else:
        members.append(facts)
    original_dirs.add(record.artifact_dir)


def attach_declared_bead_action(members: list[dict[str, Any]]) -> None:
    """Attach each agent member's own finalizer bead action.

    Rust's single member-ordering rule decides which member counts; Python
    only gathers per-member facts and never re-implements that choice.
    """
    for member in members:
        if member.get("turn_kind") != "agent":
            continue
        artifact_dir = member.get("artifact_dir")
        if not isinstance(artifact_dir, str) or not artifact_dir:
            continue
        member["declared_bead_action"] = _declared_bead_action(artifact_dir)


def _declared_bead_action(artifact_dir: str) -> str | None:
    try:
        envelope = load_latest_finalizer_submission(Path(artifact_dir))
    except Exception:  # noqa: BLE001 - missing or malformed submission is unclosed.
        return None
    _has_commit, actions = commit_bead_actions(envelope)
    if "close" in actions:
        return "close"
    if "keep" in actions:
        return "keep"
    return None
