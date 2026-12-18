"""Lane and caller resolution, and lane-scoped monitor queries.

Resolves a lane name, an explicit agent name, or the calling agent's own
identity to the artifact record that anchors it. Built on top of
:mod:`sase.monitor.store`'s public artifact-index query helpers, referenced
through the ``store`` module itself so tests that monkeypatch the store lookup
helpers continue to control what these lookups see.
"""

from __future__ import annotations

import os
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from sase.core.agent_identity_facade import (
    AgentIdentitySnapshot,
    AgentSessionNameKind,
    current_owner_agent_name_key,
    parse_agent_session_name,
)
from sase.core.agent_scan_wire import AgentArtifactRecordWire, AgentMetaWire
from sase.plan_chain import AGENT_SESSION_SEPARATOR, agent_session_base
from sase.procs.models import ProcStoreSnapshot

from sase.monitor import store
from .models import MonitorLaneError, MonitorRecord, is_monitor_member_record
from .reconcile import reconcile_dead_supervisor, should_reconcile_dead_supervisor

_STORE_QUERY_ANCHORS = (store.lane_monitor_records, store.project_records)


@dataclass(frozen=True)
class LaneContext:
    """A resolved agent artifact used as a monitor parent or lane member."""

    lane: str
    project_name: str
    record: AgentArtifactRecordWire


def default_caller(env: Mapping[str, str] | None = None) -> str | None:
    """Return the calling agent's exact name from its environment, if any.

    This does not collapse the name through
    :func:`~sase.plan_chain.agent_session_base`: :func:`resolve_caller_agent`
    resolves a durable agent session from the caller's own artifacts instead, so a
    phase name such as ``sase-m6.6.1.5`` is never rewritten into a broader
    agent-session lane.
    """
    current_env = env if env is not None else os.environ
    name = current_env.get("SASE_AGENT_NAME")
    if not name:
        return None
    name = name.strip()
    return name or None


def caller_artifacts_dir(env: Mapping[str, str] | None = None) -> str | None:
    """Return the calling SASE agent process's own artifacts dir, if the env names one.

    ``SASE_ARTIFACTS_DIR`` is set for every SASE agent process and points at exactly
    the artifact record that is running -- the most precise identity
    available, and one that needs no name reasoning at all.
    """
    current_env = env if env is not None else os.environ
    value = current_env.get("SASE_ARTIFACTS_DIR")
    if not value:
        return None
    value = value.strip()
    return value or None


def resolve_caller_agent(
    project_name: str,
    caller: str,
    *,
    artifacts_dir: str | None = None,
) -> LaneContext:
    """Resolve the artifact record of the SASE agent process calling right now.

    Mirrors :func:`sase.agent.identity.resolve_local_agent_name`'s
    metadata-first resolution: agent-session members can replace one another
    inside a single process, leaving ``SASE_AGENT_NAME`` set to the
    agent-session container while this run's own artifacts carry the concrete
    agent turn. Tried in order:

    1. *artifacts_dir* (the caller's own ``SASE_ARTIFACTS_DIR``), when the
       record it names belongs to *caller* -- a stale or foreign value
       falls through to the next step instead of hijacking resolution.
       A suffixed sibling of the same session (``<session>--1`` pinning
       ``<session>--code``) is accepted here. Monitor members and gate
       turns match this pin only on exact ``agent_meta.name``.
    2. An exact ``agent_meta.name`` match for *caller* (bare agents, and
       callers whose env already carries the member name, e.g.
       ``02i--code``).
    3. The newest non-monitor member of *caller*'s own agent session -- records
       whose ``agent_meta.agent_session`` equals *caller* exactly. Monitor
       members are excluded so a settled ``--mon`` row, usually the newest
       member of the agent session, is never selected as the parent.

    Step 1 reads only the pinned artifact dir, so an in-agent start never
    loads project history just to find the record it is already running in.
    The full project scan is the fallback for steps 2 and 3 and for a
    missing, stale, or foreign pin.

    Raises :class:`MonitorLaneError` naming ``-a/--agent`` when none of the
    above resolves.
    """
    if artifacts_dir:
        direct = store.artifact_dir_record(project_name, artifacts_dir)
        if direct is not None:
            pinned = _pinned_caller_record([direct], caller, artifacts_dir)
            if pinned is not None:
                return LaneContext(
                    lane=caller, project_name=project_name, record=pinned
                )

    records = store.project_records(project_name)

    pinned = _pinned_caller_record(records, caller, artifacts_dir)
    if pinned is not None:
        return LaneContext(lane=caller, project_name=project_name, record=pinned)

    exact = [record for record in records if _record_has_name(record, caller)]
    if exact:
        newest = max(exact, key=lambda record: record.timestamp)
        return LaneContext(lane=caller, project_name=project_name, record=newest)

    session_members = [
        record
        for record in records
        if _record_session_is(record, caller) and not is_monitor_member_record(record)
    ]
    if session_members:
        newest = max(session_members, key=lambda record: record.timestamp)
        return LaneContext(lane=caller, project_name=project_name, record=newest)

    raise MonitorLaneError(_no_caller_artifacts_message(project_name, caller, records))


def resolve_lane(
    project_name: str, lane: str, *, include_monitors: bool = True
) -> LaneContext:
    """Resolve *lane* to its newest agent-session member's artifact record.

    Duplicate starts fingerprint against the starter agent. Pass
    ``include_monitors=False`` so an occupying monitor member cannot change
    ``starter_run_id`` and break identical-request replay.
    """
    records = [
        record
        for record in store.project_records(project_name)
        if _record_in_lane(record, lane)
        and (include_monitors or not is_monitor_member_record(record))
    ]
    if not records:
        if not include_monitors:
            return resolve_lane(project_name, lane)
        raise MonitorLaneError(
            f"no agent artifacts found for lane {lane!r} in project {project_name!r}"
        )
    newest = max(records, key=lambda record: record.timestamp)
    return LaneContext(lane=lane, project_name=project_name, record=newest)


def resolve_exact_agent(project_name: str, agent_name: str) -> LaneContext:
    """Resolve *agent_name* to the newest artifact with that exact name."""
    records = [
        record
        for record in store.project_records(project_name)
        if _record_has_name(record, agent_name)
    ]
    if not records:
        raise MonitorLaneError(
            f"no agent artifacts found for agent {agent_name!r} "
            f"in project {project_name!r}"
        )
    newest = max(records, key=lambda record: record.timestamp)
    return LaneContext(lane=agent_name, project_name=project_name, record=newest)


def durable_lane_for_record(record: AgentArtifactRecordWire, *, fallback: str) -> str:
    """Return the durable monitor lane for *record*.

    Prefers persisted ``agent_session`` metadata. A still-bare agent falls
    back to *fallback* (the exact caller name or an explicit lane) rather
    than guessing from the spelling of ``name``.
    """
    meta = record.agent_meta
    if meta is not None:
        session = (meta.agent_session or "").strip()
        if session:
            return session
    return fallback


class LaneMonitorReads:
    """One start's lane-scoped monitor reads, each lane queried at most once.

    A monitor start asks several questions about its lane's monitors (does
    one block the start, has the lane ever had one). Sharing this object
    between them turns those into a single artifact-index read. It is only
    valid while the caller holds the lane start lock, which is what keeps
    the lane's set of monitors from changing underneath it.
    """

    def __init__(self, project_name: str) -> None:
        self._project_name = project_name
        self._by_lane: dict[str, list[AgentArtifactRecordWire]] = {}

    def records(self, lane: str) -> list[AgentArtifactRecordWire]:
        if lane not in self._by_lane:
            self._by_lane[lane] = store.lane_monitor_records(self._project_name, lane)
        return self._by_lane[lane]


class _LazyProcSnapshot:
    """Read the durable proc store at most once for one lane scan.

    The dead-supervisor guard consults the proc store for every candidate
    record. Sharing one snapshot keeps a lane scan at a single store read
    instead of one per candidate, and deferring the read keeps lanes with
    no monitor member from touching the store at all.
    """

    def __init__(self) -> None:
        self._snapshot: ProcStoreSnapshot | None = None

    def get(self) -> ProcStoreSnapshot:
        if self._snapshot is None:
            from sase.procs.store import read_proc_snapshot

            self._snapshot = read_proc_snapshot()
        return self._snapshot


def active_monitor_for_lane(
    project_name: str, lane: str
) -> AgentArtifactRecordWire | None:
    """Return the not-yet-terminal monitor member for *lane*, if any."""
    procs = _LazyProcSnapshot()
    candidates: list[AgentArtifactRecordWire] = []
    for record in store.lane_monitor_records(project_name, lane):
        try:
            monitor = MonitorRecord.from_record(record)
        except ValueError:
            continue
        if should_reconcile_dead_supervisor(monitor, snapshot=procs.get()):
            monitor = reconcile_dead_supervisor(
                monitor, get_monitor=store.read_monitor_marker
            )
        if not monitor.is_terminal:
            candidates.append(record)
    if not candidates:
        return None
    return max(candidates, key=lambda record: record.timestamp)


def monitor_blocking_start_for_lane(
    project_name: str,
    lane: str,
    *,
    reads: LaneMonitorReads | None = None,
) -> MonitorRecord | None:
    """Return the monitor that prevents starting a new one in *lane*.

    Same-boot dead supervisors are reconciled to terminal ``failed`` records
    and do not block replacement. Pre-reboot monitors reconcile to ``lost``
    and do block replacement because the command's effect is unknown.

    *reads* shares one lane-scoped monitor read with the rest of a start.
    """
    procs = _LazyProcSnapshot()
    candidates: list[MonitorRecord] = []
    lane_records = (
        reads.records(lane)
        if reads is not None
        else store.lane_monitor_records(project_name, lane)
    )
    for record in lane_records:
        try:
            monitor = MonitorRecord.from_record(record)
        except ValueError:
            continue
        if monitor.is_terminal:
            continue
        if should_reconcile_dead_supervisor(monitor, snapshot=procs.get()):
            monitor = reconcile_dead_supervisor(
                monitor, get_monitor=store.read_monitor_marker
            )
        if _blocks_lane_start(monitor):
            candidates.append(monitor)
    if not candidates:
        return None
    return max(candidates, key=lambda record: record.timestamp)


def has_any_monitor(
    project_name: str,
    lane: str,
    *,
    reads: LaneMonitorReads | None = None,
) -> bool:
    """Return whether *lane* has ever had a monitor member.

    *reads* shares one lane-scoped monitor read with the rest of a start.
    """
    if reads is not None:
        return bool(reads.records(lane))
    return bool(store.lane_monitor_records(project_name, lane))


def _blocks_lane_start(monitor: MonitorRecord) -> bool:
    """Return whether *monitor* occupies the lane for a new start.

    Staged members block without a supervisor. Unknown membership facts fail
    closed to the historical non-terminal rule so a corrupt state cannot
    open the lane.
    """
    from sase.core.staged_handoff import (
        StagedHandoffContractError,
        evaluate_staged_monitor_membership,
    )

    try:
        facts = evaluate_staged_monitor_membership(
            {
                "schema_version": 1,
                "monitor_state": monitor.monitor_state,
                "supervisor_present": monitor.pid is not None,
                "inactive_stage": _inactive_stage_for_monitor(monitor),
            }
        )
    except StagedHandoffContractError:
        return monitor.monitor_state == "lost" or not monitor.is_terminal
    return bool(facts.get("blocks_lane_start"))


def _inactive_stage_for_monitor(monitor: MonitorRecord) -> dict[str, Any] | None:
    """Return inactive-stage facts for one staged monitor, or ``None``.

    ``None`` keeps the historical membership evaluation. The resolver only
    returns facts for an identity-matched current stage, so a stale owner
    index row never opens the lane for a replacement stage.
    """
    monitor_id = (monitor.monitor_id or "").strip()
    if not monitor_id:
        return None
    try:
        from sase.agent._staged_handoff_inactive import (
            observe_inactive_stage_for_monitor,
        )
    except Exception:  # noqa: BLE001 - lane evaluation fails closed.
        return None
    try:
        return observe_inactive_stage_for_monitor(monitor_id, monitor.artifacts_dir)
    except Exception:  # noqa: BLE001 - lane evaluation fails closed.
        return None


def _record_in_lane(record: AgentArtifactRecordWire, lane: str) -> bool:
    meta = record.agent_meta
    if meta is None:
        return False
    if meta.agent_session == lane or meta.workflow_name == lane:
        return True
    return meta.name == lane or agent_session_base(meta.name) == lane


def _record_has_name(record: AgentArtifactRecordWire, agent_name: str) -> bool:
    meta = record.agent_meta
    return meta is not None and meta.name == agent_name


def _record_session_is(record: AgentArtifactRecordWire, session: str) -> bool:
    meta = record.agent_meta
    return meta is not None and meta.agent_session == session


def _caller_session_name(caller: str) -> str | None:
    """Return the session container for a suffixed *caller*, or ``None``."""
    if AGENT_SESSION_SEPARATOR not in caller:
        return None
    parsed = parse_agent_session_name(caller, AgentIdentitySnapshot.unconfigured())
    if parsed.kind is AgentSessionNameKind.MEMBER:
        return parsed.agent_session_name
    return None


def _record_session_name(meta: AgentMetaWire) -> str | None:
    """Return the durable session for *meta*, preferring ``agent_session``."""
    session = (meta.agent_session or "").strip()
    if session:
        return session
    name = meta.name
    if not isinstance(name, str) or AGENT_SESSION_SEPARATOR not in name:
        return None
    parsed = parse_agent_session_name(name, AgentIdentitySnapshot.unconfigured())
    if parsed.kind is AgentSessionNameKind.MEMBER:
        return parsed.agent_session_name
    return None


def _sessions_match(left: str, right: str) -> bool:
    """Return whether *left* and *right* name the same current-owned session."""
    if left == right:
        return True
    if "." not in left and "." not in right:
        return False
    return current_owner_agent_name_key(left) == current_owner_agent_name_key(right)


def _is_non_agent_session_turn(record: AgentArtifactRecordWire) -> bool:
    """Return whether *record* is a monitor member or a gate turn."""
    if is_monitor_member_record(record):
        return True
    meta = record.agent_meta
    return meta is not None and (
        meta.agent_session_role == "gate" or meta.turn_kind == "gate"
    )


def _pinned_caller_record(
    records: Sequence[AgentArtifactRecordWire],
    caller: str,
    artifacts_dir: str | None,
) -> AgentArtifactRecordWire | None:
    """Return the record at *artifacts_dir* if it belongs to *caller*.

    A record belongs to *caller* on exact name, as a same-session sibling of
    a suffixed caller, or as a session-container / agent-session-base match.
    Monitor members and gate turns match only on exact name. A stale or
    foreign ``SASE_ARTIFACTS_DIR`` must fall through to the name/agent-session
    steps instead of hijacking start.
    """
    if not artifacts_dir:
        return None
    for record in records:
        if not _same_artifact_dir(record.artifact_dir, artifacts_dir):
            continue
        meta = record.agent_meta
        if meta is None:
            return None
        if meta.name == caller:
            return record
        if _is_non_agent_session_turn(record):
            return None
        record_session = _record_session_name(meta)
        if record_session is not None and _sessions_match(caller, record_session):
            return record
        if not (meta.agent_session or "").strip() and (
            agent_session_base(meta.name, agent_clan=meta.agent_clan) == caller
        ):
            return record
        caller_session = _caller_session_name(caller)
        if (
            caller_session is not None
            and record_session is not None
            and _sessions_match(caller_session, record_session)
        ):
            return record
        return None
    return None


def _same_artifact_dir(left: str, right: str) -> bool:
    try:
        return Path(left).expanduser().resolve(strict=False) == Path(
            right
        ).expanduser().resolve(strict=False)
    except OSError:
        return left.rstrip("/") == right.rstrip("/")


def _no_caller_artifacts_message(
    project_name: str, caller: str, records: Sequence[AgentArtifactRecordWire]
) -> str:
    base = (
        f"no artifacts found for the calling agent {caller!r} in project "
        f"{project_name!r}; pass -a/--agent explicitly"
    )
    nearest = _nearest_caller_artifact_names(records, caller)
    if not nearest:
        return base
    return f"{base} (nearest artifacts: {', '.join(nearest)})"


def _nearest_caller_artifact_names(
    records: Sequence[AgentArtifactRecordWire], caller: str
) -> list[str]:
    """Return up to five near-miss names for *caller*, newest first."""
    candidates = [
        record
        for record in records
        if record.agent_meta is not None
        and record.agent_meta.name
        and (
            record.agent_meta.name.startswith(caller)
            or record.agent_meta.agent_session == caller
        )
    ]
    candidates.sort(key=lambda record: record.timestamp, reverse=True)
    names: list[str] = []
    for record in candidates[:5]:
        meta = record.agent_meta
        if meta is not None and meta.name:
            names.append(meta.name)
    return names


__all__ = [
    "LaneContext",
    "LaneMonitorReads",
    "active_monitor_for_lane",
    "caller_artifacts_dir",
    "default_caller",
    "durable_lane_for_record",
    "has_any_monitor",
    "monitor_blocking_start_for_lane",
    "resolve_caller_agent",
    "resolve_exact_agent",
    "resolve_lane",
]
