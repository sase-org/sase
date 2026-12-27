"""Typed records and state semantics for monitor agent-session members.

A monitor has no dedicated store: its durable record is the monitor member's
own ``agent_meta.json`` (while running) and ``done.json`` (once terminal),
exactly like any other agent session member. :class:`MonitorRecord` is the
Python-side projection of those two markers.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import TYPE_CHECKING, Literal

from sase.core.time import parse_local
from sase.monitor_state import MONITOR_HELD_STATE, monitor_state_bucket
from sase.monitor_status import MonitorStatusPair, monitor_status_pair

from .next_output import DEFAULT_NEXT_OUTPUT, LEGACY_NEXT_OUTPUT

if TYPE_CHECKING:
    from sase.core.agent_scan_wire import (
        AgentArtifactRecordWire,
        AgentMetaWire,
        AgentSessionTurnWire,
        DoneMarkerWire,
    )

MonitorState = Literal[
    "staged", "running", "completed", "failed", "timeout", "stopped", "lost"
]

MONITOR_STATES: tuple[MonitorState, ...] = (
    "staged",
    "running",
    "completed",
    "failed",
    "timeout",
    "stopped",
    "lost",
)

#: Settled command states. ``staged`` is nonterminal: the member exists
#: but has not submitted a proc.
TERMINAL_MONITOR_STATES: frozenset[str] = frozenset(
    {"completed", "failed", "timeout", "stopped", "lost"}
)

#: ``workflow_state.json`` statuses after which nothing more is written to it.
#: Mirrors the artifact index, which lists a row with any other status as active.
_CLOSED_WORKFLOW_STATUSES: frozenset[str] = frozenset(
    {"completed", "failed", "cancelled", "noop"}
)

#: ``followup_outcome`` for a ``--next`` action that only launched after
#: falling back to a fresh claim or workspace 0. It carries a
#: ``followup_degraded_reason`` rather than a ``followup_error``, because the
#: follow-up *is* running -- just not necessarily where the command ran.
MONITOR_FOLLOWUP_DEGRADED_OUTCOME = "launched-degraded"

#: Busy budget (ms) for synchronous ToolRun join, reserve, activate, and
#: release calls on the monitor start, adopt, and cleanup paths. Those
#: operations are one-shot, fail-closed, and agent-visible, so a brief store
#: contention spike must not abort the monitor. Precedent:
#: ``sase.tool.admission._BUSY_TIMEOUT_MS`` uses the same 2,000 ms.
MONITOR_TOOL_RUN_BUSY_TIMEOUT_MS = 2_000


class MonitorError(RuntimeError):
    """Base class for monitor lifecycle failures."""


class MonitorLaneError(MonitorError):
    """A monitor's lane could not be resolved to an agent-session member."""


class MonitorAlreadyRunningError(MonitorError):
    """The lane already has an active monitor."""


class MonitorRefError(ValueError):
    """A monitor reference was empty, unknown, or ambiguous."""


def _monitor_turn(
    source: AgentMetaWire | DoneMarkerWire | None,
) -> AgentSessionTurnWire | None:
    shell = None if source is None else source.agent_session_turn
    return shell if shell is not None and shell.kind == "monitor" else None


def is_monitor_member_record(record: AgentArtifactRecordWire) -> bool:
    """Return whether *record* is a real monitor agent-session member.

    A row that merely claims ``agent_session_role="monitor"`` but has no
    durable ``monitor_id`` is a historical false positive, not a monitor.
    """
    meta = record.agent_meta
    if meta is None or meta.agent_session_role != "monitor":
        return False
    shell = _monitor_turn(meta)
    return shell is not None and bool(shell.id)


@dataclass(frozen=True)
class MonitorRecord:
    """Projection of one monitor agent-session member's durable record."""

    monitor_id: str
    member_agent_name: str
    lane: str
    project_name: str
    artifacts_dir: str
    timestamp: str
    command: str
    cwd: str
    reason: str
    label: str
    start_status: str
    stop_status: str
    timeout_seconds: float
    tail_lines: int
    monitor_state: MonitorState
    idle_timeout_seconds: float = 0.0
    next_action: str | None = None
    next_model: str | None = None
    next_output: str = DEFAULT_NEXT_OUTPUT
    completion_ref: str | None = None
    profile: str | None = None
    policy_digest: str | None = None
    pid: int | None = None
    exit_code: int | None = None
    elapsed_seconds: float | None = None
    error: str | None = None
    output_path: str | None = None
    output_truncated: bool = False
    starter_agent: str | None = None
    followup_agent: str | None = None
    pgid: int | None = None
    supervisor_identity: str | None = None
    settled: bool = False
    request_fingerprint: str | None = None
    followup_outcome: str | None = None
    followup_error: str | None = None
    followup_degraded_reason: str | None = None
    followup_prompt_path: str | None = None
    diagnostic_manifest_ref: str | None = None
    retained_log_ref: str | None = None
    monitor_result_id: str | None = None
    monitor_result_ref: str | None = None
    continuation_checkpoint_ref: str | None = None
    continuation_node_ref: str | None = None
    continuation_manifest_ref: str | None = None
    budget_decision_path: str | None = None
    host_completion_status: str | None = None
    host_completion_message: str | None = None
    host_completion_reason: str | None = None
    tool_run_id: str | None = None
    tool_run_joined: bool = False
    #: When the command started, or the member was created when the start was
    #: never recorded. ``None`` when neither is readable.
    started_at: datetime | None = None
    #: Whether a ``workflow_state.json`` exists and was never closed. Closing it
    #: is the last settlement write, so this marks an unfinished settlement.
    workflow_open: bool = False
    #: Whether the host refused to adopt this ``staged`` monitor, so its command
    #: never ran. Always ``False`` once the monitor has left ``staged``.
    stage_held: bool = False

    @property
    def status_bucket(self) -> str:
        """Return this monitor's status bucket for its current state."""
        if self.stage_held:
            return monitor_state_bucket(MONITOR_HELD_STATE)
        if not self.is_terminal:
            return "Running"
        return monitor_state_bucket(self.monitor_state)

    @property
    def is_terminal(self) -> bool:
        """Return whether the monitored command has stopped running."""
        return self.monitor_state in TERMINAL_MONITOR_STATES and self.settled

    @property
    def followup_needs_attention(self) -> bool:
        """Return whether this monitor's ``--next`` action needs a human.

        True for both halves of the stalled-lane contract: a follow-up that
        did not launch at all (``followup_error``) and one that launched
        degraded, into a workspace the monitored command may not have run
        in. A degraded launch records no error, so checking
        ``followup_error`` alone silently misses it.
        """
        return bool(
            self.followup_error
            or self.followup_outcome == MONITOR_FOLLOWUP_DEGRADED_OUTCOME
        )

    @classmethod
    def from_record(cls, record: AgentArtifactRecordWire) -> MonitorRecord:
        """Build a record from an agent-artifact-index scan row."""
        meta = record.agent_meta
        meta_turn = _monitor_turn(meta)
        if meta is None or meta_turn is None or not meta_turn.id:
            raise ValueError(
                f"artifact record at {record.artifact_dir!r} is not a monitor member"
            )
        meta_monitor = meta_turn.monitor
        done = record.done
        done_turn = _monitor_turn(done)
        done_monitor = done_turn.monitor if done_turn is not None else None

        monitor_state: MonitorState = "running"
        if done_turn is not None and done_turn.state:
            monitor_state = done_turn.state  # type: ignore[assignment]
        elif meta_turn.state:
            monitor_state = meta_turn.state  # type: ignore[assignment]
        # The scanner projects a held stage as its own state. Here it stays the
        # durable ``staged`` plus a flag, so a held member is still adoptable.
        stage_held = monitor_state == MONITOR_HELD_STATE
        if stage_held:
            monitor_state = "staged"

        exit_code: int | None = None
        if done_monitor is not None and done_monitor.exit_code is not None:
            exit_code = done_monitor.exit_code
        elif meta_monitor is not None and meta_monitor.exit_code is not None:
            exit_code = meta_monitor.exit_code

        elapsed_seconds: float | None = None
        if done_turn is not None and done_turn.elapsed_seconds is not None:
            elapsed_seconds = done_turn.elapsed_seconds

        settled = bool((meta_monitor is not None and meta_monitor.settled) or done)

        followup_outcome = (
            done_turn.followup_outcome if done_turn is not None else None
        ) or meta_turn.followup_outcome
        followup_error = (
            done_turn.followup_error if done_turn is not None else None
        ) or meta_turn.followup_error
        followup_degraded_reason = (
            done_turn.followup_degraded_reason if done_turn is not None else None
        ) or meta_turn.followup_degraded_reason
        followup_prompt_path = (
            done_turn.followup_prompt_path if done_turn is not None else None
        ) or meta_turn.followup_prompt_path
        host_completion_status = (
            done_turn.host_completion_status if done_turn is not None else None
        ) or meta_turn.host_completion_status
        host_completion_message = (
            done_turn.host_completion_message if done_turn is not None else None
        ) or meta_turn.host_completion_message
        host_completion_reason = (
            done_turn.host_completion_reason if done_turn is not None else None
        ) or meta_turn.host_completion_reason

        status_pair: MonitorStatusPair = monitor_status_pair(
            meta_turn.start_status, meta_turn.stop_status
        )

        command = meta_monitor.command if meta_monitor is not None else None
        diagnostic_manifest_ref = _done_first(
            done, meta, "monitor_diagnostic_manifest_ref"
        )
        retained_log_ref = _done_first(done, meta, "monitor_retained_log_ref")
        monitor_result_id = _done_first(done, meta, "continuation_monitor_result_id")
        monitor_result_ref = _done_first(done, meta, "continuation_monitor_result_ref")
        continuation_checkpoint_ref = _done_first(
            done, meta, "continuation_checkpoint_ref"
        )
        continuation_node_ref = _done_first(done, meta, "continuation_node_ref")
        continuation_manifest_ref = _done_first(done, meta, "continuation_manifest_ref")
        budget_decision_path = _done_first(
            done, meta, "continuation_budget_decision_path"
        ) or _done_first(done, meta, "monitor_followup_budget_decision_path")
        return cls(
            monitor_id=meta_turn.id,
            member_agent_name=meta.name or "",
            lane=meta.agent_session or "",
            project_name=record.project_name,
            artifacts_dir=record.artifact_dir,
            timestamp=record.timestamp,
            command=command or "",
            cwd=(meta_monitor.cwd if meta_monitor is not None else None) or "",
            reason=meta_turn.reason or "",
            label=meta_turn.label or command or "",
            start_status=status_pair.start,
            stop_status=status_pair.stop,
            timeout_seconds=meta_turn.timeout_seconds or 0.0,
            tail_lines=(meta_monitor.tail_lines if meta_monitor is not None else None)
            or 200,
            monitor_state=monitor_state,
            idle_timeout_seconds=(
                meta_monitor.idle_timeout_seconds if meta_monitor is not None else None
            )
            or 0.0,
            next_action=meta_turn.next_action or None,
            next_model=meta_turn.next_model or None,
            next_output=meta_turn.next_output or LEGACY_NEXT_OUTPUT,
            completion_ref=meta_turn.completion_ref or None,
            profile=meta_turn.profile or None,
            policy_digest=meta_turn.policy_digest or None,
            pid=meta.pid,
            exit_code=exit_code,
            elapsed_seconds=elapsed_seconds,
            error=done.error if done is not None else None,
            output_path=meta_turn.output_path,
            output_truncated=meta_turn.output_truncated,
            starter_agent=(
                meta_monitor.starter_agent if meta_monitor is not None else None
            ),
            followup_agent=meta_turn.followup_agent,
            pgid=meta_monitor.pgid if meta_monitor is not None else None,
            supervisor_identity=(
                meta_monitor.supervisor_identity if meta_monitor is not None else None
            ),
            settled=settled,
            request_fingerprint=meta_turn.request_fingerprint,
            followup_outcome=followup_outcome,
            followup_error=followup_error,
            followup_degraded_reason=followup_degraded_reason,
            followup_prompt_path=followup_prompt_path,
            diagnostic_manifest_ref=diagnostic_manifest_ref,
            retained_log_ref=retained_log_ref,
            monitor_result_id=monitor_result_id,
            monitor_result_ref=monitor_result_ref,
            continuation_checkpoint_ref=continuation_checkpoint_ref,
            continuation_node_ref=continuation_node_ref,
            continuation_manifest_ref=continuation_manifest_ref,
            budget_decision_path=budget_decision_path,
            host_completion_status=host_completion_status,
            host_completion_message=host_completion_message,
            host_completion_reason=host_completion_reason,
            tool_run_id=(
                meta_monitor.tool_run_id if meta_monitor is not None else None
            ),
            tool_run_joined=bool(
                meta_monitor is not None and meta_monitor.tool_run_joined
            ),
            started_at=_started_at(meta, record.timestamp),
            workflow_open=(
                record.workflow_state is not None
                and record.workflow_state.status not in _CLOSED_WORKFLOW_STATUSES
            ),
            stage_held=stage_held,
        )


def _started_at(meta: AgentMetaWire, timestamp: str) -> datetime | None:
    """Return the command start, falling back to the artifact timestamp."""
    started = parse_local(meta.run_started_at)
    if started is not None:
        return started
    try:
        # ``parse_local`` reads ISO text only, and an artifact timestamp is a
        # bare 14-digit local wall time.
        created = datetime.strptime(timestamp, "%Y%m%d%H%M%S")
    except ValueError:
        return None
    return parse_local(created)


def _done_first(
    done: DoneMarkerWire | None,
    meta: AgentMetaWire | None,
    field_name: str,
) -> str | None:
    """Return a string marker field, preferring terminal ``done.json``."""
    for source in (done, meta):
        if source is None:
            continue
        value = getattr(source, field_name, None)
        if isinstance(value, str) and value:
            return value
    return None


__all__ = [
    "MONITOR_FOLLOWUP_DEGRADED_OUTCOME",
    "MONITOR_STATES",
    "MONITOR_TOOL_RUN_BUSY_TIMEOUT_MS",
    "TERMINAL_MONITOR_STATES",
    "MonitorAlreadyRunningError",
    "MonitorError",
    "MonitorLaneError",
    "MonitorRecord",
    "MonitorRefError",
    "MonitorState",
    "is_monitor_member_record",
    "monitor_state_bucket",
]
