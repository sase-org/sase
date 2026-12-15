"""Shared ToolRun header chip/field fixture builders.

Private module (``_``-prefixed) with public helpers, so each header test
module can import them without importing a ``_``-prefixed name across
modules.
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

from sase.core.tool_run import (
    ToolRunAdmissionView,
    ToolRunBrief,
    ToolRunGlance,
    ToolRunGlanceStage,
    ToolRunNodeSummary,
    ToolRunVerdictSummary,
)

NOW = 2000.0


def make_verdict(bucket: str, **counts: Any) -> ToolRunVerdictSummary:
    return ToolRunVerdictSummary(
        bucket=bucket,
        new=int(counts.get("new", 0)),
        known=int(counts.get("known", 0)),
        unknown=int(counts.get("unknown", 0)),
        reasons=tuple(counts.get("reasons", ())),
    )


def make_brief(
    run_id: str,
    label: str = "check",
    bucket: str = "pass",
    *,
    state: str = "succeeded",
    created_ts: int = 1000,
    settled_ts: int | None = 1500,
    duration_ms: int | None = 241000,
    agent: str | None = "0t9--code",
    owner_kind: str | None = None,
    owner_id: str | None = None,
    terminal_cause: str | None = None,
    **counts: Any,
) -> ToolRunBrief:
    return ToolRunBrief(
        run_id=run_id,
        label=label,
        state=state,
        created_ts=created_ts,
        verdict=make_verdict(bucket, **counts),
        settled_ts=settled_ts,
        duration_ms=duration_ms,
        agent=agent,
        owner_kind=owner_kind,
        owner_id=owner_id,
        terminal_cause=terminal_cause,
    )


def make_glance(
    run_id: str,
    *,
    agent: str | None = "0t9--code",
    owner_kind: str | None = None,
    owner_id: str | None = None,
    state: str = "running",
    label: str = "check",
    created_ts: int = 1000,
    last_activity_ts: int = 1990,
    stages_done: int = 6,
    stages_expected: int | None = 11,
    parent_run_id: str | None = None,
    stop_requested: bool = False,
    typical_ms: int | None = None,
    stage: str | None = None,
    admission: ToolRunAdmissionView | None = None,
) -> ToolRunGlance:
    return ToolRunGlance(
        run_id=run_id,
        label=label,
        state=state,
        created_ts=created_ts,
        last_activity_ts=last_activity_ts,
        stages_done=stages_done,
        stop_requested=stop_requested,
        agent=agent,
        owner_kind=owner_kind,
        owner_id=owner_id,
        parent_run_id=parent_run_id,
        running_ts=created_ts,
        current_stage=(
            ToolRunGlanceStage(description=stage, started_ms=created_ts * 1000)
            if stage
            else None
        ),
        stages_expected=stages_expected,
        typical_ms=typical_ms,
        admission=admission,
    )


def make_waiting_admission(ahead: int, *, key: str = "check") -> ToolRunAdmissionView:
    return ToolRunAdmissionView(
        state="waiting",
        key=key,
        limit=3,
        ahead=ahead,
        holders=3,
        requested_ts_ms=900_000,
    )


def make_node(agent_name: str = "0t9--code", **over: Any) -> SimpleNamespace:
    fields: dict[str, Any] = {
        "agent_name": agent_name,
        "monitor_id": None,
        "proc_id": None,
        "is_monitor": False,
        "is_named_proc": False,
        "is_agent_session_container_row": False,
        "followup_agents": [],
        "runtime_children": [],
        "agent_session_reference_name": None,
        "fleet_origin_alias": None,
        "is_clan_container": False,
        "start_time": None,
    }
    fields.update(over)
    return SimpleNamespace(**fields)


def make_summary(
    briefs: tuple[ToolRunBrief, ...] = (),
    live: tuple[ToolRunGlance, ...] = (),
) -> ToolRunNodeSummary:
    return ToolRunNodeSummary(
        key="agent:0t9--code",
        total_runs=len(briefs),
        live=live,
        latest_by_tool=briefs,
        runs=briefs,
    )
