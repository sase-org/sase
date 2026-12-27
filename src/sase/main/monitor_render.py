"""Rendering and JSON shapes for the ``sase monitor`` command surface."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime
from typing import Any

from rich import box
from rich.console import Group, RenderableType
from rich.panel import Panel
from rich.table import Table
from rich.text import Text

from sase.core.time import get_timezone
from sase.monitor.models import MonitorRecord
from sase.monitor.naming import short_monitor_id
from sase.monitor.presentation import (
    monitor_context_budget_object,
    monitor_continuation_object,
    monitor_evidence_object,
    monitor_evidence_summary,
    monitor_next_summary,
    monitor_result_object,
    monitor_result_summary,
)
from sase.monitor_state import (
    MONITOR_TIMEOUT_GLYPH,
    NOT_ADOPTED_COLOR,
    NOT_ADOPTED_GLYPH,
    NOT_ADOPTED_STATUS,
)
from sase.monitor_status import (
    MonitorStatusPair,
    effective_monitor_status,
    monitor_status_accent,
    monitor_status_glyph,
    monitor_status_pair,
    monitor_status_style,
)

# Bumped only when the JSON payloads below change incompatibly.
MONITOR_JSON_SCHEMA_VERSION = 3

STATUS_DISPLAY: dict[str, tuple[str, str]] = {
    "running": ("●", "bold green"),
    "completed": ("✓", "bold cyan"),
    "failed": ("✗", "bold red"),
    "timeout": (MONITOR_TIMEOUT_GLYPH, "bold red"),
    "stopped": ("⊘", "bold magenta"),
    "lost": ("?", "bold red"),
}
_UNKNOWN_DISPLAY = ("?", "dim")
_RUNNING_LABEL_GLYPH = "●"
_NOT_ADOPTED_STYLE = f"bold {NOT_ADOPTED_COLOR}"
_BORDER_STYLE = "#5FAFFF"
_TERMINAL_ROW_STYLE = "dim"
_EMPTY_HINT = (
    "Nothing here yet. Start one with:\n\n"
    "  sase monitor start -- <command>\n\n"
    "Then follow it with `sase monitor show <id> --follow`."
)


def _status_display(monitor_state: str) -> tuple[str, str]:
    """Return the ``(glyph, style)`` pair for a monitor state."""
    return STATUS_DISPLAY.get(monitor_state, _UNKNOWN_DISPLAY)


def _status_text(monitor_state: str) -> Text:
    """Return the colored ``<glyph> <state>`` label for a raw monitor state."""
    glyph, style = _status_display(monitor_state)
    return Text(f"{glyph} {monitor_state}", style=style)


def _record_status_text(record: MonitorRecord) -> Text:
    """Return the raw state label, naming a held stage as such."""
    if record.stage_held:
        return Text(
            f"{NOT_ADOPTED_GLYPH} {record.monitor_state}, not adopted",
            style=_NOT_ADOPTED_STYLE,
        )
    return _status_text(record.monitor_state)


def _record_status_pair(record: MonitorRecord) -> MonitorStatusPair:
    return monitor_status_pair(record.start_status, record.stop_status)


def _effective_label(record: MonitorRecord) -> str:
    if record.stage_held:
        return NOT_ADOPTED_STATUS
    return effective_monitor_status(
        _record_status_pair(record),
        monitor_state=record.monitor_state,
        settled=record.settled,
    )


def _label_glyph(monitor_state: str) -> str:
    glyph = monitor_status_glyph(monitor_state)
    if glyph:
        return glyph
    if monitor_state == "running":
        return _RUNNING_LABEL_GLYPH
    return "?"


def _status_label_text(record: MonitorRecord) -> Text:
    """Return the colored ``<glyph> <effective label>`` cell for *record*."""
    if record.stage_held:
        return Text(
            f"{NOT_ADOPTED_GLYPH} {NOT_ADOPTED_STATUS}", style=_NOT_ADOPTED_STYLE
        )
    pair = _record_status_pair(record)
    style = monitor_status_style(pair, monitor_state=record.monitor_state)
    return Text(
        f"{_label_glyph(record.monitor_state)} {_effective_label(record)}",
        style=style,
    )


def _status_pair_text(record: MonitorRecord) -> Text:
    """Return ``start → stop`` with the effective half in its accent."""
    if record.stage_held:
        return Text(NOT_ADOPTED_STATUS, style=_NOT_ADOPTED_STYLE)
    pair = _record_status_pair(record)
    style = monitor_status_style(pair, monitor_state=record.monitor_state)
    effective = effective_monitor_status(
        pair, monitor_state=record.monitor_state, settled=record.settled
    )
    text = Text()
    if pair.start == pair.stop:
        text.append(pair.start, style=style)
        return text
    text.append(pair.start, style=style if effective == pair.start else "dim")
    text.append(" → ", style="dim")
    text.append(pair.stop, style=style if effective == pair.stop else "dim")
    return text


#: Marks a monitor whose ``--next`` follow-up did not launch (or launched
#: degraded), so a stalled lane is visible without reading ``done.json`` or
#: passing ``--json``.
_FOLLOWUP_ERROR_GLYPH = "⚑"
_FOLLOWUP_ERROR_STYLE = "bold yellow"


def _state_cell(record: MonitorRecord) -> Text:
    """Return the STATE cell, flagged when the follow-up needs a human."""
    text = _status_label_text(record)
    if record.followup_needs_attention:
        text.append(f" {_FOLLOWUP_ERROR_GLYPH}", style=_FOLLOWUP_ERROR_STYLE)
    return text


def _parse_started(timestamp: str) -> datetime | None:
    try:
        return datetime.strptime(timestamp, "%Y%m%d%H%M%S").replace(
            tzinfo=get_timezone()
        )
    except ValueError:
        return None


def _duration_seconds(record: MonitorRecord) -> float | None:
    """Return how long a monitor has run, or ``None`` when that's unknown."""
    if record.elapsed_seconds is not None:
        return record.elapsed_seconds
    if record.monitor_state != "running":
        return None
    started = _parse_started(record.timestamp)
    if started is None:
        return None
    now = datetime.now(get_timezone())
    return max(0.0, (now - started).total_seconds())


def _duration_label(record: MonitorRecord) -> str:
    from sase.ace.hooks.timestamps import format_duration

    seconds = _duration_seconds(record)
    return "—" if seconds is None else format_duration(seconds)


def _relative_start(record: MonitorRecord) -> str:
    from sase.notifications.models import format_relative_time

    started = _parse_started(record.timestamp)
    if started is None:
        return record.timestamp
    return format_relative_time(started.isoformat())


def _exit_code_text(record: MonitorRecord) -> Text:
    if record.exit_code is None:
        return Text("—", style="dim")
    style = "dim" if record.exit_code == 0 else "bold red"
    return Text(str(record.exit_code), style=style)


def _monitor_json(record: MonitorRecord) -> dict[str, Any]:
    """Return the stable JSON shape for one monitor."""
    return {
        "monitor_id": record.monitor_id,
        "short_id": short_monitor_id(record.monitor_id),
        "member_agent_name": record.member_agent_name,
        "lane": record.lane,
        "project_name": record.project_name,
        "artifacts_dir": record.artifacts_dir,
        "timestamp": record.timestamp,
        "command": record.command,
        "cwd": record.cwd,
        "reason": record.reason,
        "label": record.label,
        "start_status": record.start_status,
        "stop_status": record.stop_status,
        "status_label": _effective_label(record),
        "status_accent": (
            NOT_ADOPTED_COLOR
            if record.stage_held
            else monitor_status_accent(_record_status_pair(record))
        ),
        "timeout_seconds": record.timeout_seconds,
        "idle_timeout_seconds": record.idle_timeout_seconds,
        "tail_lines": record.tail_lines,
        "next_output": record.next_output,
        "monitor_state": record.monitor_state,
        "stage_held": record.stage_held,
        "status_bucket": record.status_bucket,
        "is_terminal": record.is_terminal,
        "settled": record.settled,
        "next_action": record.next_action,
        "next_model": record.next_model,
        "completion_ref": record.completion_ref,
        "profile": record.profile,
        "policy_digest": record.policy_digest,
        "pid": record.pid,
        "exit_code": record.exit_code,
        "error": record.error,
        "elapsed_seconds": _duration_seconds(record),
        "output_truncated": record.output_truncated,
        "starter_agent": record.starter_agent,
        "followup_agent": record.followup_agent,
        "request_fingerprint": record.request_fingerprint,
        "followup_outcome": record.followup_outcome,
        "followup_error": record.followup_error,
        "followup_degraded_reason": record.followup_degraded_reason,
        "followup_prompt_path": record.followup_prompt_path,
        "diagnostic_manifest_ref": record.diagnostic_manifest_ref,
        "retained_log_ref": record.retained_log_ref,
        "monitor_result_id": record.monitor_result_id,
        "monitor_result_ref": record.monitor_result_ref,
        "continuation_checkpoint_ref": record.continuation_checkpoint_ref,
        "continuation_node_ref": record.continuation_node_ref,
        "continuation_manifest_ref": record.continuation_manifest_ref,
        "host_completion_status": record.host_completion_status,
        "host_completion_message": record.host_completion_message,
        "host_completion_reason": record.host_completion_reason,
        "tool_run_id": record.tool_run_id,
        "tool_run_joined": record.tool_run_joined,
        "result": _result_object(record),
        "evidence": _evidence_object(record),
        "continuation": _continuation_object(record),
        "context_budget": _context_budget_object(record),
    }


def _joined_waiting_suffix(run_id: str) -> str:
    """Return the waiting suffix for a joined run, or ``""`` when not queued.

    Fail-open: the monitor detail must render even when the ToolRun store
    is unreachable or the run never queued for a slot.
    """

    try:
        from sase.core.tool_run import tool_run_show
        from sase.tool.admission_display import (
            is_live_waiting,
            live_admission_view,
            stored_admission,
            waiting_ahead,
            waiting_key,
        )

        envelope = tool_run_show(run_id)
        if not isinstance(envelope, dict):
            return ""
        run = envelope.get("run")
        if not isinstance(run, dict):
            return ""
        view = live_admission_view(envelope)
        if not is_live_waiting(
            run, view if view is not None else stored_admission(run)
        ):
            return ""
        ahead = waiting_ahead(view, stored_admission(run))
        key = waiting_key(view if view is not None else stored_admission(run))
        if ahead is None:
            return f" · waiting for a {key} slot"
        return f" · waiting for a {key} slot ({ahead} ahead)"
    except Exception:  # noqa: BLE001 - the detail line covers a miss.
        return ""


def monitor_list_json(
    records: Sequence[MonitorRecord],
    *,
    scope: dict[str, Any],
) -> dict[str, Any]:
    """Return the stable ``sase monitor list`` JSON envelope."""
    return {
        "schema_version": MONITOR_JSON_SCHEMA_VERSION,
        "count": len(records),
        "scope": scope,
        "monitors": [_monitor_json(record) for record in records],
    }


def monitor_show_json(
    record: MonitorRecord,
    *,
    output: str,
    evidence: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Return the stable ``sase monitor show`` JSON envelope."""
    monitor = _monitor_json(record)
    if evidence is not None:
        monitor["evidence"] = _evidence_object(record, requested_output=evidence)
    payload = {
        "schema_version": MONITOR_JSON_SCHEMA_VERSION,
        "monitor": monitor,
        "output": output,
    }
    if evidence is not None:
        payload["output_evidence"] = evidence
    return payload


def monitor_start_json(record: MonitorRecord, *, handed_off: bool) -> dict[str, Any]:
    """Return the stable ``sase monitor start`` JSON envelope."""
    return {
        "schema_version": MONITOR_JSON_SCHEMA_VERSION,
        "monitor": _monitor_json(record),
        "handed_off": handed_off,
    }


def monitor_stop_json(record: MonitorRecord, *, changed: bool) -> dict[str, Any]:
    """Return the stable ``sase monitor stop`` JSON envelope."""
    return {
        "schema_version": MONITOR_JSON_SCHEMA_VERSION,
        "changed": changed,
        "monitor": _monitor_json(record),
    }


def monitor_table(records: Sequence[MonitorRecord], *, title: str) -> Panel:
    """Render monitors as the newest-first table panel."""
    table = Table(
        box=box.SIMPLE_HEAD,
        expand=True,
        pad_edge=False,
        show_edge=False,
    )
    table.add_column("STATE", no_wrap=True)
    table.add_column("ID", no_wrap=True)
    table.add_column("LABEL", overflow="ellipsis", no_wrap=True, ratio=1)
    table.add_column("AGENT/MEMBER", overflow="ellipsis", no_wrap=True)
    table.add_column("ELAPSED", justify="right", no_wrap=True)
    table.add_column("EXIT", justify="right", no_wrap=True)
    table.add_column("STARTED", justify="right", no_wrap=True)

    for record in records:
        terminal = record.is_terminal
        row_style = _TERMINAL_ROW_STYLE if terminal else ""
        table.add_row(
            _state_cell(record),
            Text(short_monitor_id(record.monitor_id), style=row_style or "bold"),
            Text(record.label, style=row_style),
            Text(f"{record.lane}/{record.member_agent_name}", style=row_style or "dim"),
            Text(_duration_label(record), style=row_style or "dim"),
            _exit_code_text(record),
            Text(_relative_start(record), style=row_style or "dim"),
        )

    return Panel(
        table,
        title=title,
        title_align="left",
        border_style=_BORDER_STYLE,
        box=box.ROUNDED,
    )


def empty_monitor_panel(title: str, *, hint: str | None = None) -> Panel:
    """Render the friendly empty state that names ``sase monitor start``."""
    body = Text(_EMPTY_HINT, style="dim")
    if hint:
        body.append(f"\n\n{hint}", style="#FFD700")
    return Panel(
        body,
        title=title,
        title_align="left",
        border_style=_BORDER_STYLE,
        box=box.ROUNDED,
    )


def monitor_list_markdown(records: Sequence[MonitorRecord]) -> str:
    """Render monitors as a plain markdown table."""
    if not records:
        return "_No monitors._\n"
    header = "| State | Id | Label | Agent/Member | Elapsed | Exit | Started |"
    divider = "| --- | --- | --- | --- | --- | --- | --- |"
    rows = [header, divider]
    for record in records:
        exit_code = "—" if record.exit_code is None else str(record.exit_code)
        state = _effective_label(record)
        if record.followup_needs_attention:
            state = f"{state} {_FOLLOWUP_ERROR_GLYPH}"
        rows.append(
            "| {state} | {id} | {label} | {member} | {elapsed} | {exit} | {started} |".format(
                state=state,
                id=short_monitor_id(record.monitor_id),
                label=record.label,
                member=f"{record.lane}/{record.member_agent_name}",
                elapsed=_duration_label(record),
                exit=exit_code,
                started=_relative_start(record),
            )
        )
    return "\n".join(rows) + "\n"


def monitor_detail(record: MonitorRecord) -> Panel:
    """Render the header panel shown by ``sase monitor show``."""
    table = Table(box=None, show_header=False, pad_edge=False, expand=True)
    table.add_column("field", style="dim", no_wrap=True)
    table.add_column("value", overflow="fold", ratio=1)

    rows: list[tuple[str, RenderableType]] = [
        (
            "Result",
            Text(
                monitor_result_summary(
                    monitor_state=record.monitor_state,
                    exit_code=record.exit_code,
                    profile=record.profile,
                    stage_held=record.stage_held,
                )
            ),
        ),
        (
            "Next",
            Text(
                monitor_next_summary(
                    monitor_state=record.monitor_state,
                    next_action=record.next_action,
                    next_model=record.next_model,
                    followup_agent=record.followup_agent,
                    followup_outcome=record.followup_outcome,
                    followup_error=record.followup_error,
                    followup_degraded_reason=record.followup_degraded_reason,
                    completion_ref=record.completion_ref,
                    host_completion_status=record.host_completion_status,
                    host_completion_message=record.host_completion_message,
                    stage_held=record.stage_held,
                )
            ),
        ),
        (
            "Evidence",
            Text(
                monitor_evidence_summary(
                    next_output=record.next_output,
                    output_truncated=record.output_truncated,
                    diagnostic_manifest_ref=record.diagnostic_manifest_ref,
                    retained_log_ref=record.retained_log_ref,
                    monitor_result_ref=record.monitor_result_ref,
                )
            ),
        ),
        ("Status label", _status_pair_text(record)),
        ("Status", _record_status_text(record)),
        (
            "Id",
            Text(f"{record.monitor_id}  ({short_monitor_id(record.monitor_id)})"),
        ),
        ("Agent", Text(record.lane)),
        ("Member", Text(record.member_agent_name)),
        ("Command", Text(record.command)),
        ("Cwd", Text(record.cwd)),
        ("Reason", Text(record.reason)),
    ]
    if record.stage_held and record.starter_agent:
        rows.append(("To start it", Text(f"sase agent readopt {record.starter_agent}")))
    if record.next_action:
        rows.append(("Next action", Text(record.next_action)))
    if record.next_model:
        rows.append(("Next model", Text(record.next_model)))
    if record.next_output:
        rows.append(("Next output", Text(record.next_output)))
    if record.profile:
        rows.append(("Profile", Text(record.profile)))
    if record.policy_digest:
        rows.append(("Policy", Text(record.policy_digest)))
    if record.completion_ref:
        rows.append(("Completion", Text(record.completion_ref)))
    if record.tool_run_id:
        joined_mark = " (joined)" if record.tool_run_joined else ""
        rows.append(
            (
                "Tool run",
                Text(
                    f"{record.tool_run_id}{joined_mark}"
                    f"{_joined_waiting_suffix(record.tool_run_id)}  "
                    f"(sase tool show {record.tool_run_id})"
                ),
            )
        )
    if record.host_completion_status:
        rows.append(("Host completion", Text(record.host_completion_status)))
    if record.host_completion_message:
        rows.append(("Host message", Text(record.host_completion_message)))
    if record.diagnostic_manifest_ref:
        rows.append(("Diagnostics", Text(record.diagnostic_manifest_ref)))
    if record.retained_log_ref:
        rows.append(("Retained log", Text(record.retained_log_ref)))
    if record.monitor_result_ref:
        rows.append(("Result ref", Text(record.monitor_result_ref)))
    if record.continuation_checkpoint_ref:
        rows.append(("Checkpoint", Text(record.continuation_checkpoint_ref)))
    if record.continuation_node_ref:
        rows.append(("Continuation node", Text(record.continuation_node_ref)))
    if record.continuation_manifest_ref:
        rows.append(("Continuation manifest", Text(record.continuation_manifest_ref)))
    rows.extend(
        [
            ("Started", Text(_relative_start(record))),
            ("Elapsed", Text(_duration_label(record))),
            (
                "Timeout",
                Text(_duration_label_seconds(record.timeout_seconds)),
            ),
        ]
    )
    if record.idle_timeout_seconds > 0:
        rows.append(
            (
                "Idle timeout",
                Text(_duration_label_seconds(record.idle_timeout_seconds)),
            )
        )
    if record.exit_code is not None:
        rows.append(("Exit code", _exit_code_text(record)))
    if record.error:
        rows.append(("Error", Text(record.error, style="bold red")))
    if record.pid is not None:
        rows.append(("Supervisor pid", Text(str(record.pid))))
    if record.starter_agent:
        rows.append(("Starter", Text(record.starter_agent)))
    if record.followup_agent:
        rows.append(("Follow-up", Text(record.followup_agent)))
    if record.followup_error:
        rows.append(
            (
                "Follow-up error",
                Text(record.followup_error, style="bold yellow"),
            )
        )
    if record.followup_degraded_reason:
        rows.append(
            (
                "Follow-up degraded",
                Text(record.followup_degraded_reason, style="bold yellow"),
            )
        )
    if record.output_truncated:
        rows.append(
            ("Output", Text("truncated (head + tail retained)", style="yellow"))
        )

    for name, value in rows:
        table.add_row(name, value)

    return Panel(
        Group(table),
        title=record.label,
        title_align="left",
        border_style=_BORDER_STYLE,
        box=box.ROUNDED,
    )


def _duration_label_seconds(seconds: float) -> str:
    from sase.ace.hooks.timestamps import format_duration

    return format_duration(seconds)


def _result_object(record: MonitorRecord) -> dict[str, Any]:
    return monitor_result_object(
        monitor_state=record.monitor_state,
        exit_code=record.exit_code,
        profile=record.profile,
        stage_held=record.stage_held,
    )


def _continuation_object(record: MonitorRecord) -> dict[str, Any]:
    return monitor_continuation_object(
        monitor_state=record.monitor_state,
        next_action=record.next_action,
        next_model=record.next_model,
        next_output=record.next_output,
        followup_agent=record.followup_agent,
        followup_outcome=record.followup_outcome,
        followup_error=record.followup_error,
        followup_degraded_reason=record.followup_degraded_reason,
        followup_prompt_path=record.followup_prompt_path,
        completion_ref=record.completion_ref,
        host_completion_status=record.host_completion_status,
        host_completion_message=record.host_completion_message,
        host_completion_reason=record.host_completion_reason,
        checkpoint_ref=record.continuation_checkpoint_ref,
        continuation_node_ref=record.continuation_node_ref,
        continuation_manifest_ref=record.continuation_manifest_ref,
        stage_held=record.stage_held,
    )


def _evidence_object(
    record: MonitorRecord,
    requested_output: dict[str, Any] | None = None,
) -> dict[str, Any]:
    return monitor_evidence_object(
        next_output=record.next_output,
        output_truncated=record.output_truncated,
        diagnostic_manifest_ref=record.diagnostic_manifest_ref,
        retained_log_ref=record.retained_log_ref,
        monitor_result_id=record.monitor_result_id,
        monitor_result_ref=record.monitor_result_ref,
        checkpoint_ref=record.continuation_checkpoint_ref,
        requested_output=requested_output,
    )


def _context_budget_object(record: MonitorRecord) -> dict[str, Any]:
    return monitor_context_budget_object(
        budget_decision_path=record.budget_decision_path
    )


__all__ = [
    "MONITOR_JSON_SCHEMA_VERSION",
    "STATUS_DISPLAY",
    "empty_monitor_panel",
    "monitor_detail",
    "monitor_list_json",
    "monitor_list_markdown",
    "monitor_show_json",
    "monitor_start_json",
    "monitor_stop_json",
    "monitor_table",
]
