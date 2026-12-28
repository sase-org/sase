"""Runtime-suffix cache signature for one agent-list row.

:func:`runtime_signature` folds in every agent field that drives the row's
runtime suffix, recursing through runtime children and follow-ups. The compact
per-feature tokens it composes live here too; ``_agent_list_render_agent_key``
reuses the ones that also affect the row outside its suffix.
"""

from datetime import datetime
from typing import Any

from sase.ace.tui.tool_runs.attribution import (
    row_identity_from_agent,
    select_live_runs,
)
from sase.ace.tui.tool_runs.row_chip import tool_run_chip_token
from sase.ace.tui.tool_runs.snapshot import get_snapshot, tool_runs_disabled_reason
from sase.core.time import local_now

from ..models.agent import Agent
from ..models.agent_time import row_runtime_or_wait_ticks, wait_display_agent


def _finalizer_summary_token(agent: Agent) -> tuple[Any, ...] | None:
    """Compact finalizer summary token (deliberate key edit, plan §3.5)."""
    from ..models.finalizer_row_state import finalizer_summary_token

    return finalizer_summary_token(agent)


def _commit_expectation_token(agent: Agent) -> tuple[Any, ...] | None:
    """Own settled-record token; session rows fold members via recursion."""
    from ..models.agent_commit_expectation import commit_expectation_token

    return commit_expectation_token(agent)


def bare_wait_token(wait_agent: Agent) -> tuple[str | None, ...] | None:
    """Cache token for the immutable bare-wait provenance record."""
    record = getattr(wait_agent, "bare_wait", None)
    if record is None:
        return None
    return (
        record.rule,
        record.name,
        record.artifact_dir,
        record.project_name,
        record.timestamp,
    )


def live_tool_run_chip_token(
    agent: Agent, now: datetime | None
) -> tuple[Any, ...] | None:
    """Pure side-cache lookup for the live-only ⚒ chip (plan §3.6).

    Returns None while the snapshot is empty or the row has no live run.
    The minute bucket is part of the token so a tick repaints only when
    the text can have changed. Containers invalidate through the existing
    recursion into children in ``runtime_signature``.
    """

    if tool_runs_disabled_reason() is not None:
        return None
    snapshot = get_snapshot()
    if snapshot is None or not snapshot.runs:
        return None
    row = row_identity_from_agent(agent)
    selected = select_live_runs(snapshot.runs, row)
    if not selected:
        return None
    if now is not None:
        try:
            now_ts = now.timestamp()
        except Exception:
            import time as _time

            now_ts = _time.time()
    else:
        try:
            now_ts = local_now().timestamp()
        except Exception:
            import time as _time

            now_ts = _time.time()
    return tool_run_chip_token(selected, now_ts, snapshot.silent_after_s)


def _quantize_now(now: datetime | None) -> tuple[int, int, int, int, int, int] | None:
    """Quantize *now* to per-second precision so cache keys are hashable + stable.

    Returns ``None`` when *now* is ``None`` so cache entries built with the
    default clock don't collide with explicit-time renders.
    """
    if now is None:
        return None
    return (now.year, now.month, now.day, now.hour, now.minute, now.second)


def runtime_signature(
    agent: Agent, now: datetime | None, _seen: set[int] | None = None
) -> tuple[Any, ...]:
    """Return a tuple of agent fields that drive the runtime suffix.

    Runtime-ticking rows fold in quantized *now* so a cache hit only
    happens within the same wall-clock second. Terminal rows have a
    stable signature regardless of *now*.
    """
    if _seen is None:
        _seen = set()
    agent_id = id(agent)
    if agent_id in _seen:
        return ("cycle", agent.identity)
    seen = _seen | {agent_id}

    time_sensitive = row_runtime_or_wait_ticks(agent)
    wait_agent = wait_display_agent(agent)
    runtime_child_signature = tuple(
        runtime_signature(child, now, seen)
        for child in getattr(agent, "runtime_children", ())
    )
    followup_signature = tuple(
        runtime_signature(child, now, seen)
        for child in getattr(agent, "followup_agents", ())
    )
    lineage = agent.escalation_lineage
    incident = agent.escalation_incident
    return (
        agent.identity,
        agent.status,
        agent.start_time,
        agent.run_start_time,
        agent.stop_time,
        agent.parent_timestamp,
        agent.parent_workflow,
        agent.step_type,
        agent.parent_step_index,
        agent.agent_session,
        agent.agent_session_role,
        agent.agent_session_parallel,
        agent.role_suffix,
        agent.agent_clan,
        agent.agent_clan_generation,
        agent.is_clan_container,
        agent.child_linkage,
        agent.agent_name,
        agent.monitor_id,
        agent.monitor_state,
        agent.gate_id,
        agent.gate_state,
        agent.gate_start_status,
        agent.gate_stop_status,
        agent.gate_accent,
        agent.gate_label,
        agent.gate_execution_active,
        agent.gate_finalize_proc_id,
        agent.proc_id,
        agent.hijack_overlay,
        agent.hijack_stop_failed,
        agent.hijack_diff_summary,
        agent.hijack_expired,
        agent.paused_for_reboot,
        (
            (agent.hijack_record or {}).get("boundary")
            if agent.hijack_overlay == "pending"
            else None
        ),
        (
            (lineage.get("incident_id"), lineage.get("to_rung"))
            if isinstance(lineage, dict)
            else None
        ),
        (
            (
                incident.get("incident_id"),
                incident.get("state"),
                incident.get("to_rung"),
            )
            if isinstance(incident, dict)
            else None
        ),
        tuple(agent.plan_times),
        tuple(agent.feedback_times),
        agent.code_time,
        tuple(agent.questions_times),
        agent.question_response_path,
        agent.runner_slot_yielded,
        runtime_child_signature,
        followup_signature,
        getattr(wait_agent, "wait_until", None),
        getattr(wait_agent, "wait_duration", None),
        tuple(getattr(wait_agent, "waiting_for", ())),
        tuple(getattr(wait_agent, "waiting_for_beads", ())),
        tuple(getattr(wait_agent, "waiting_for_hoods", ())),
        tuple(
            (binding.name, binding.turn_name)
            for binding in getattr(wait_agent, "wait_turn_bindings", ()) or ()
        ),
        tuple(
            (
                target.artifact_dir,
                target.name,
                target.requested,
                target.target,
                target.project_name,
                target.timestamp,
            )
            for target in getattr(wait_agent, "wait_identity_targets", ()) or ()
        ),
        bare_wait_token(wait_agent),
        getattr(agent, "retry_next_at_epoch", None),
        agent.retry_count,
        agent.using_fallback,
        agent.fallback_model,
        _finalizer_summary_token(agent),
        _commit_expectation_token(agent),
        live_tool_run_chip_token(agent, now),
        _quantize_now(now) if time_sensitive else None,
    )
