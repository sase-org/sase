"""Decide when an agent that a launch unit waits on has settled.

``find_named_agent`` answers for one turn. An agent session keeps running after
a turn ends (a planner hands off to a gate and a coder, an agent to a monitor),
so a wait on the agent has to look at the whole session before it resolves.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass, replace
from pathlib import Path
from typing import TYPE_CHECKING, Any

from sase.agent.launch_code_skew import note_code_skew
from sase.core.dismissed_agent_completion import (
    FAILURE_OUTCOME,
    KNOWN_DONE_OUTCOMES,
    SUCCESS_OUTCOME,
    WAIT_SUCCESS_OUTCOMES,
)
from sase.core.index_lookup_errors import IndexLookupUnavailable

if TYPE_CHECKING:
    from sase.agent.launch_types import AgentLaunchResult
    from sase.core.wait_dependency_resolution._types import AgentSessionCandidate

#: Receipt keys written by :func:`launched_agent_evidence`.
PRODUCER_EVIDENCE_KEYS = ("artifacts_dir", "pid", "process_identity", "producers")

PID_IDENTITY_PREFIX = "pid:"


@dataclass(frozen=True)
class AgentSettlement:
    """The terminal result of an agent that will not run again."""

    identity: str
    succeeded: bool
    outcome: str


def _single_agent_evidence(item: AgentLaunchResult) -> dict[str, str | int]:
    from sase.core.process_identity import process_identity_token

    pid = int(getattr(item, "pid", 0) or 0)
    evidence: dict[str, str | int] = {
        "artifacts_dir": str(getattr(item, "artifacts_dir", "") or ""),
        "pid": max(pid, 0),
        "process_identity": process_identity_token(pid) if pid > 0 else "",
    }
    return {key: value for key, value in evidence.items() if value}


def launched_agent_evidence(
    spawned: Iterable[AgentLaunchResult],
) -> dict[str, Any]:
    """Return durable evidence that identifies one or more just-spawned agents.

    The artifacts directory tells this launch from an older agent with the same
    name, and the process identity tells its PID from a later reuse. When a
    typed unit fans out into multiple spawned agents, ``producers`` records
    every spawned agent so waits settle only after all of them finish.
    """
    items = list(spawned)
    if not items:
        return {}
    evidence: dict[str, Any] = dict(_single_agent_evidence(items[0]))
    if len(items) > 1:
        producers: list[dict[str, str | int]] = []
        for item in items:
            entry = _single_agent_evidence(item)
            agent_name = getattr(item, "agent_name", None)
            pid = int(getattr(item, "pid", 0) or 0)
            identity = (
                agent_name
                if isinstance(agent_name, str) and agent_name
                else (f"{PID_IDENTITY_PREFIX}{pid}" if pid > 0 else "")
            )
            if identity:
                entry["identity"] = identity
            if entry:
                producers.append(entry)
        if producers:
            evidence["producers"] = producers
    return evidence


def launched_agent_settlement(
    producer: Mapping[str, Any],
) -> AgentSettlement | None:
    """Return how a launched local producer settled, or ``None`` while it runs.

    *producer* is the unit's admission state. When the unit fanned out into
    multiple spawned agents (recorded under ``producers``), the unit settles
    only once every spawned agent has settled. An agent launched without a name
    is recorded as ``pid:<n>``: its runner may name itself later, and if it
    exits without recording a result the wait resolves as a failure. So does the
    wait on a named agent whose runner exits before it records that name, since
    no lookup by name can ever find it.
    """
    raw_producers = producer.get("producers")
    if (
        isinstance(raw_producers, list)
        and raw_producers
        and all(isinstance(item, Mapping) for item in raw_producers)
    ):
        settlements: list[AgentSettlement] = []
        for entry in raw_producers:
            settled = _single_launched_agent_settlement(entry)
            if settled is None:
                return None
            settlements.append(settled)
        failed = next((item for item in settlements if not item.succeeded), None)
        if failed is not None:
            return failed
        identities = ",".join(item.identity for item in settlements if item.identity)
        return AgentSettlement(
            identity=identities or str(producer.get("identity") or ""),
            succeeded=True,
            outcome=SUCCESS_OUTCOME,
        )
    return _single_launched_agent_settlement(producer)


def _single_launched_agent_settlement(
    producer: Mapping[str, Any],
) -> AgentSettlement | None:
    identity = str(producer.get("identity") or "")
    raw_dir = producer.get("artifacts_dir")
    launched_dir = Path(raw_dir) if isinstance(raw_dir, str) and raw_dir else None
    if not identity.startswith(PID_IDENTITY_PREFIX):
        settlement = named_agent_settlement(identity, launched_dir=launched_dir)
        if (
            settlement is None
            and launched_dir is not None
            and _exited_before_recording_name(launched_dir, producer)
        ):
            return _exit_settlement(identity, _done_outcome(launched_dir))
        return settlement

    name = _recorded_agent_name(launched_dir)
    if name is not None:
        settlement = named_agent_settlement(name, launched_dir=launched_dir)
        if settlement is not None:
            return settlement
    if _process_alive(
        _unnamed_producer_pid(identity), producer.get("process_identity")
    ):
        return None
    # Read the marker only after the process is gone, so a runner that finished
    # during this check is not mistaken for one that crashed.
    outcome = _done_outcome(launched_dir)
    if outcome is not None and name is not None:
        # The name lookup owns the answer; its session may still be running.
        return None
    return _exit_settlement(identity, outcome)


def named_agent_settlement(
    name: str, *, launched_dir: Path | None = None
) -> AgentSettlement | None:
    """Return how the agent *name* settled, or ``None`` while it may still run.

    Pass *launched_dir* when waiting on one particular launch: until its runner
    publishes metadata, the lookup can still find an older agent of that name.
    """
    from sase.agent.names import find_named_agent

    try:
        agent = find_named_agent(name)
        if agent is None or not agent.is_done:
            return None
        if (
            launched_dir is not None
            and Path(agent.artifacts_dir).name < launched_dir.name
        ):
            return None
        session = _agent_session_candidate(name)
    except IndexLookupUnavailable as exc:
        # A busy or rebuilding index proves nothing; the next poll asks again.
        # ``newer_schema`` means this process predates a swap that bumped the
        # index schema: its in-process lookups can never succeed, so the
        # coordinator must pause and re-exec on current code.
        if exc.availability == "newer_schema":
            note_code_skew()
        return None
    outcome = agent.outcome or FAILURE_OUTCOME
    if outcome not in KNOWN_DONE_OUTCOMES:
        outcome = FAILURE_OUTCOME
    succeeded = outcome in WAIT_SUCCESS_OUTCOMES
    if session is not None:
        if not session.is_settled:
            return None
        if session.is_resolved != succeeded:
            # The newest turn does not speak for the session: a monitor or gate
            # turn records only its kind, and an earlier turn can be the failure.
            succeeded = session.is_resolved
            outcome = SUCCESS_OUTCOME if succeeded else FAILURE_OUTCOME
    return AgentSettlement(agent.name, succeeded, outcome)


def _agent_session_candidate(name: str) -> AgentSessionCandidate | None:
    """Return the newest generation of session *name*, or ``None``.

    A name that belongs to one turn, or to an agent that never grew a session,
    has no session of its own.
    """
    from sase.core.wait_dependency_resolution import (
        WaitDependencyIndex,
        read_json_dict,
    )

    members = _session_member_dirs(name)
    if not members:
        return None
    turns: list[tuple[Path, dict[str, Any], str]] = []
    for artifact_dir, project_name in members:
        meta = read_json_dict(Path(artifact_dir) / "agent_meta.json")
        if meta is not None:
            turns.append((Path(artifact_dir), meta, project_name))
    index = WaitDependencyIndex.empty()
    index.add_many(turns)
    roots = [
        artifact
        for artifact in index.artifacts_by_dir.values()
        if not artifact.parent_timestamp
    ]
    if not roots:
        return None
    root = max(roots, key=lambda artifact: artifact.timestamp)
    candidate = index.agent_session_candidate_for_root(root)
    if (
        candidate is not None
        and candidate.is_settled
        and _session_member_dirs(name) != members
    ):
        # A successor is created before its predecessor's terminal marker, so
        # one that appeared while the markers were read continues the session.
        return replace(candidate, is_resolved=False, is_settled=False)
    return candidate


def _session_member_dirs(name: str) -> tuple[tuple[str, str], ...]:
    """Return ``(artifact_dir, project_name)`` for each turn of session *name*."""
    from sase.core.agent_artifact_lookup import lookup_agent_artifacts
    from sase.core.agent_artifact_lookup_wire import (
        AgentArtifactLookupQueryWire,
        AgentArtifactLookupTargetWire,
    )
    from sase.core.agent_identity_facade import (
        current_owner_agent_name_lookup_candidates,
    )
    from sase.core.agent_scan_facade import default_agent_artifact_index_path
    from sase.core.paths import sase_projects_dir

    result = lookup_agent_artifacts(
        default_agent_artifact_index_path(),
        sase_projects_dir(),
        AgentArtifactLookupQueryWire(
            target=AgentArtifactLookupTargetWire(
                kind="session",
                names=current_owner_agent_name_lookup_candidates(name),
            ),
        ),
    )
    if not result.complete:
        raise IndexLookupUnavailable(
            f"agent session lookup is incomplete for {name}",
            availability=result.availability,
            source=result.source,
            diagnostic=result.diagnostic,
            truncated=result.truncated,
        )
    return tuple(sorted((hit.artifact_dir, hit.project_name) for hit in result.hits))


def _recorded_agent_name(launched_dir: Path | None) -> str | None:
    """Return the agent name a runner chose for itself after launch."""
    if launched_dir is None:
        return None
    from sase.core.wait_dependency_resolution import read_json_dict
    from sase.plan_chain import agent_session_value

    meta = read_json_dict(launched_dir / "agent_meta.json") or {}
    for value in (agent_session_value(meta), meta.get("name")):
        if isinstance(value, str) and value:
            return value
    return None


def _done_outcome(launched_dir: Path | None) -> str | None:
    if launched_dir is None:
        return None
    from sase.core.wait_dependency_resolution import read_json_dict

    outcome = (read_json_dict(launched_dir / "done.json") or {}).get("outcome")
    return outcome if isinstance(outcome, str) and outcome else None


def _exit_settlement(identity: str, outcome: str | None) -> AgentSettlement:
    """Settle an agent whose process is gone by the *outcome* it recorded."""
    if outcome is None:
        return AgentSettlement(identity, False, "agent exited without a result")
    return AgentSettlement(identity, outcome in WAIT_SUCCESS_OUTCOMES, outcome)


def _exited_before_recording_name(
    launched_dir: Path, producer: Mapping[str, Any]
) -> bool:
    """Return whether a launched runner is gone and never recorded its name."""
    from sase.core.wait_dependency_resolution import read_json_dict

    # Receipts written before ``pid`` was recorded still have the runner's own
    # metadata. With neither, nothing proves that the process exited.
    meta = read_json_dict(launched_dir / "agent_meta.json") or {}
    pid = producer.get("pid") or meta.get("pid")
    if not isinstance(pid, int):
        return False
    if _process_alive(
        pid, producer.get("process_identity") or meta.get("process_identity")
    ):
        return False
    # Read the name only after the process is gone, so one recorded during this
    # check still counts.
    return _recorded_agent_name(launched_dir) is None


def _unnamed_producer_pid(identity: str) -> int:
    try:
        return int(identity.removeprefix(PID_IDENTITY_PREFIX))
    except ValueError:
        return 0


def _process_alive(pid: int, recorded_process: object) -> bool:
    from sase.ace.hooks.processes import is_process_running
    from sase.core.process_identity import pid_is_thread, process_identity_matches

    return (
        pid > 0
        and is_process_running(pid)
        and not pid_is_thread(pid)
        and process_identity_matches(pid, recorded_process)
    )


__all__ = [
    "PID_IDENTITY_PREFIX",
    "PRODUCER_EVIDENCE_KEYS",
    "AgentSettlement",
    "launched_agent_evidence",
    "launched_agent_settlement",
    "named_agent_settlement",
]
