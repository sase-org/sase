"""Status parenthetical for one agent-list row.

Appends ``(STATUS …)`` plus the monitor-outcome and running-retry
badges that sit immediately after it in :func:`format_agent_option`.
"""

from datetime import datetime

from rich.text import Text

from sase.agent.status_buckets import (
    LEGEND_APPROVED_STATUS,
    LEGEND_FAILED_STATUS,
    PENDING_LEGEND_STATUS,
    QUEUED_STATUS,
    QUEUED_STATUS_COLOR,
    WORKING_PLAN_STATUS,
    WORKING_TALE_STATUS,
    agent_status_bucket,
)
from sase.monitor_state import (
    MONITOR_HELD_STATE,
    NOT_ADOPTED_COLOR,
    NOT_ADOPTED_GLYPH,
    NOT_ADOPTED_STATUS,
)
from sase.ace.tui.widgets.update_accents import UPDATE_RECOVERY_GLYPH

from ..agent_completion import WaitDependencyStatusCounts
from .._agent_completion_wait_models import parse_tribe_target
from ..models.agent import (
    Agent,
    format_compact_duration,
    format_wait_until,
    wait_display_agent,
    wait_remaining_seconds,
)
from ..models.agent_wait_targets import WaitTargetView
from ..models.agent_runner_slots import format_capacity_value
from ..models.agent_status import (
    HIJACKED_COLOR,
    HIJACKED_GLYPH,
    HIJACKED_STATUS,
    RESOLVED_HIJACK_STYLE,
    RUNNING_COLOR,
    STOPPED_COLOR,
    STOPPED_GLYPH,
    STOPPED_STATUS,
)
from ..models.agent_escalation_presentation import (
    ESCALATION_CHIP_STYLE,
    escalation_chip_text,
)
from ..wait_status_presentation import (
    WAIT_BEAD_ID_STYLE,
    append_epic_follow_tokens,
    append_wait_status_badge,
    format_wait_dependency_summary,
)
from ._agent_list_helpers import short_model_name
from ._agent_list_styling import (
    _GATE_FAILURE_GLYPH_STYLE,
    _GATE_FOLLOWUP_ERROR_GLYPH,
    _GATE_FOLLOWUP_ERROR_GLYPH_STYLE,
    _MONITOR_FOLLOWUP_DEGRADED_OUTCOME,
    _MONITOR_FOLLOWUP_ERROR_GLYPH,
    _MONITOR_FOLLOWUP_ERROR_GLYPH_STYLE,
    _MONITOR_STALLED_GLYPH,
    _MONITOR_STALLED_GLYPH_STYLE,
    _UNRESOLVABLE_WAIT_TARGET_GLYPH,
    _UNRESOLVABLE_WAIT_TARGET_GLYPH_STYLE,
    gate_status_presentation,
    monitor_status_presentation,
)
from ._queue_weight_badge import append_agent_queue_badges
from ..models._agent_clan import status_display_agent
from ..models.finalizer_row_state import (
    glance_finalizer_state,
    row_status_is_finalizing,
)
from sase.bead.stranded_presentation import (
    STRANDED_BREADCRUMB_STYLE,
    STRANDED_GLYPH,
    STRANDED_LEAF_STYLE,
)
from sase.ace.tui.tool_runs.attribution import (
    row_identity_from_agent,
    select_live_runs,
)
from sase.ace.tui.tool_runs.row_chip import row_chip_for_runs
from sase.ace.tui.tool_runs.snapshot import get_snapshot, tool_runs_disabled_reason
from sase.core.time import local_now


def _failed_recovery_hint(agent: Agent) -> Text:
    """Return the dim auto-restart hint for a ``FAILED`` row, if any."""
    from sase.agent.auto_restart.ux import STALE_PENDING_HINT, declined_hint

    hint = Text()
    if agent.recovery_stale_pending:
        hint.append(f" · {STALE_PENDING_HINT}", style="dim")
        return hint
    if agent.recovery_state == "declined":
        reason = declined_hint(agent.recovery_reason, agent.recovery_reason_text)
        if reason:
            hint.append(f" · {reason}", style="dim")
    return hint


def _append_finalizer_chip(text: Text, agent: Agent) -> None:
    """Append the ⊛ chip after the status parenthesis (plan §3.5)."""
    state = glance_finalizer_state(agent)
    if state.chip_text:
        text.append(f" {state.chip_text}", style=state.chip_style or "dim")


_CAUSE_LABEL_STYLE = "dim #FF5F5F"
_CAUSE_FAIL_GLYPH_STYLE = "bold #FF5F5F"


def row_has_droppable_cause_chip(agent: Agent) -> bool:
    """Whether *agent* can render a Failed-clan cause chip that drops by width."""
    if not agent.is_clan_container:
        return False
    focus = getattr(agent, "failure_focus", None)
    return focus is not None and bool(getattr(focus, "member_label", None))


def _append_clan_cause_chip(text: Text, agent: Agent) -> tuple[int, int] | None:
    """Append the Failed-clan cause chip and return its droppable plain span."""
    if not row_has_droppable_cause_chip(agent):
        return None
    focus = getattr(agent, "failure_focus", None)
    label = getattr(focus, "member_label", None)
    assert focus is not None and label
    start = len(text.plain)
    text.append(" · ", style="dim")
    text.append(label, style=_CAUSE_LABEL_STYLE)
    text.append(" ")
    chip = focus.finalizer_chip
    if chip:
        text.append(chip, style=focus.finalizer_chip_style or "dim")
    elif focus.not_adopted is not None:
        text.append(NOT_ADOPTED_GLYPH, style=f"bold {NOT_ADOPTED_COLOR}")
    else:
        text.append("✗", style=_CAUSE_FAIL_GLYPH_STYLE)
    if focus.extra_failed:
        text.append(f" +{focus.extra_failed}", style=_CAUSE_LABEL_STYLE)
    return (start, len(text.plain))


def _append_tool_run_chip(
    text: Text, agent: Agent, *, now: datetime | None = None
) -> None:
    """Append the live-only ⚒ row chip after the ⊛ chip (plan §3.6).

    Pure side-cache lookup: reads the app-level glance snapshot plus
    ``now``. Never stats, opens SQLite, or reads a log.
    """

    if tool_runs_disabled_reason() is not None:
        return
    snapshot = get_snapshot()
    if snapshot is None or not snapshot.runs:
        return
    row = row_identity_from_agent(agent)
    selected = select_live_runs(snapshot.runs, row)
    if not selected:
        return
    reference = now if now is not None else local_now()
    try:
        now_ts = reference.timestamp()
    except Exception:
        import time as _time

        now_ts = _time.time()
    chip = row_chip_for_runs(selected, now_ts, snapshot.silent_after_s)
    if chip is None:
        return
    chip_text, chip_style = chip
    text.append(f" {chip_text}", style=chip_style)


def _append_commit_expectation_chip(text: Text, agent: Agent) -> None:
    """Append the ``⊘ no commit`` chip from the warm settled record.

    Amber for loud statuses, dim for neutral explained kinds and
    ``optional_none``; nothing for ``met``, ``pending``, or unstamped rows.
    Pure in-memory read: the loader already parsed the record off-thread.
    """
    if agent.is_clan_container:
        return
    from ..models.agent_commit_expectation import row_commit_expectation

    view = row_commit_expectation(agent)
    if view is None:
        return
    label = view.chip_label
    if label:
        text.append(f" {label}", style=view.style)


def _append_queued_status_extras(text: Text, agent: Agent) -> None:
    """Append admission rank, legacy slot occupancy, priority, and hold extras."""
    wait_agent = wait_display_agent(agent)
    position = wait_agent.runner_slot_queue_position
    queue_size = wait_agent.runner_slot_queue_size
    if position is not None:
        queue_label = f" #{position}"
        if queue_size is not None:
            queue_label += f"/{queue_size}"
        text.append(queue_label, style=QUEUED_STATUS_COLOR)
    slot_label = ""
    if wait_agent.wait_priority_explicit and wait_agent.wait_priority is not None:
        slot_label = f"{slot_label} p{wait_agent.wait_priority}"
    if slot_label:
        text.append(slot_label, style=f"dim {QUEUED_STATUS_COLOR}")
    if wait_agent.held_by:
        text.append(
            f" held by {wait_agent.held_by}",
            style=f"dim {QUEUED_STATUS_COLOR}",
        )


def _single_agent_wait_target(
    wait_agent: Agent,
    targets: tuple[WaitTargetView, ...],
) -> WaitTargetView | None:
    """Return the sole plain agent target when no other wait token competes."""
    if (
        len(targets) != 1
        or wait_agent.waiting_for_beads
        or wait_agent.waiting_for_hoods
        or any(parse_tribe_target(name) is not None for name in wait_agent.waiting_for)
    ):
        return None
    target = targets[0]
    if target.reference is not None:
        from sase.core.wait_epic_follow_view import epic_follow_views

        for follow in epic_follow_views(wait_agent):
            if follow.target != target.reference:
                continue
            if follow.state in {"launching", "blocked"} or (
                follow.state == "following" and follow.epic_ids
            ):
                return None
    return target


def append_agent_row_status(
    text: Text,
    agent: Agent,
    *,
    now: datetime | None = None,
    wait_deps_satisfied: bool | None = None,
    wait_dependency_counts: WaitDependencyStatusCounts | None = None,
    wait_target_views: tuple[WaitTargetView, ...] = (),
    has_unresolvable_wait_target: bool = False,
    stranded_state: str | None = None,
    waiting_on_stranded: tuple[tuple[str, str], ...] = (),
    waiting_on_agents: tuple[tuple[str, str], ...] = (),
) -> tuple[int, int] | None:
    """Append the status parenthetical and adjacent outcome badges.

    Returns the droppable clan-cause-chip span in ``text.plain``, or
    ``None`` when that chip is absent.
    """
    from sase.agent.auto_restart.ux import (
        RESTARTING_HINT_STYLE,
        RESTARTING_STATUS,
        RESTARTING_STYLE,
        restarting_hint,
    )

    # Status (wrapped in parentheses, parens are dim)
    append_agent_queue_badges(text, agent)
    display_status = agent.display_status
    row_prefix = text.plain
    status_opener = "(" if not row_prefix or row_prefix[-1].isspace() else " ("
    text.append(status_opener, style="dim")
    presentation = gate_status_presentation(agent) or monitor_status_presentation(agent)
    stranded_leaf = stranded_state == "stranded"
    stranded_done_overlay = stranded_leaf and agent_status_bucket(agent) == "Done"
    hijack_overlay = getattr(agent, "hijack_overlay", None)
    if hijack_overlay == "pending":
        from ..models.agent_hijack_presentation import pending_hijack_status_text

        text.append(
            pending_hijack_status_text(getattr(agent, "hijack_record", None)),
            style="bold #FF5FAF",
        )
    elif hijack_overlay == "hijacking":
        text.append("HIJACKING…", style="bold #FF5FAF")
    elif hijack_overlay == "recovering":
        text.append("RECOVERING…", style="bold #FF5FAF")
    elif hijack_overlay == "referred":
        alias = getattr(agent, "fleet_origin_alias", None) or "remote"
        text.append(
            f"{HIJACKED_GLYPH} hijack requested on {alias}",
            style="bold #FF5FAF",
        )
    elif agent.status == HIJACKED_STATUS:
        text.append(
            display_status
            if agent.paused_for_reboot
            else f"{HIJACKED_GLYPH} {HIJACKED_STATUS}",
            style=f"bold {HIJACKED_COLOR}",
        )
        if agent.hijack_expired:
            text.append(" · workspace released", style="dim")
    elif stranded_done_overlay:
        text.append("STRANDED", style=STRANDED_LEAF_STYLE)
    elif presentation is not None:
        style, glyph = presentation
        text.append(display_status, style=style)
        if glyph:
            text.append(f" {glyph}", style=style)
    elif agent.is_named_proc and agent.status == "SETTLING":
        text.append(display_status, style="bold #FFAF5F")
    elif agent.status == "STARTING":
        text.append(display_status, style="bold #87D7FF")  # Sky blue
    elif row_status_is_finalizing(agent):
        text.append("FINALIZING", style=f"bold {RUNNING_COLOR}")
    elif agent.status == "RUNNING":
        text.append(display_status, style=f"bold {RUNNING_COLOR}")
    elif agent.status == "DONE":
        text.append(display_status, style="bold #5FD75F")  # Green
    elif agent.status in {"ESCALATED", "CONTINUED"}:
        text.append(display_status, style=RESOLVED_HIJACK_STYLE)
    elif agent.status == STOPPED_STATUS:
        text.append(
            f"{STOPPED_GLYPH} {display_status}",
            style=f"bold {STOPPED_COLOR}",
        )
    elif agent.status == NOT_ADOPTED_STATUS or (
        agent.is_monitor and agent.monitor_state == MONITOR_HELD_STATE
    ):
        text.append(
            f"{NOT_ADOPTED_STATUS} {NOT_ADOPTED_GLYPH}",
            style=f"bold {NOT_ADOPTED_COLOR}",
        )
    elif agent.status == "FAILED":
        text.append(display_status, style="bold #FF5F5F")  # Red
        text.append_text(_failed_recovery_hint(agent))
    elif agent.status == "FAILED (RETRIED)":
        # Spawn-on-retry: dim red + warm yellow ↻ glyph indicates a
        # terminal failure that handed off to a downstream retry, as
        # opposed to a dead-end failure with no recovery attempt.
        text.append("FAILED ", style="dim #FF5F5F")
        text.append("↻", style="bold #FFAF00")
        text.append(" (RETRIED)", style="dim #FF5F5F")
    elif agent.status == WORKING_PLAN_STATUS:
        text.append(display_status, style="bold #00AF87")  # Deep teal
    elif agent.status == WORKING_TALE_STATUS:
        text.append(display_status, style="bold #00AFAF")  # Deep turquoise
    elif agent.status == PENDING_LEGEND_STATUS:
        text.append(display_status, style="bold #FF8700")
    elif agent.status in {LEGEND_APPROVED_STATUS, "LEGEND CREATED"}:
        text.append(display_status, style="bold #5FD7AF")
    elif agent.status == LEGEND_FAILED_STATUS:
        text.append(display_status, style="bold #FF5F5F")
    elif agent.status == QUEUED_STATUS:
        text.append(display_status, style=f"bold {QUEUED_STATUS_COLOR}")
        _append_queued_status_extras(text, agent)
    elif agent.status == "WAITING":
        text.append(display_status, style="bold #AF87FF")  # Amethyst
        wait_agent = wait_display_agent(agent)
        single_bead_id = (
            wait_agent.waiting_for_beads[0]
            if not wait_agent.waiting_for
            and not wait_agent.waiting_for_hoods
            and len(wait_agent.waiting_for_beads) == 1
            else None
        )
        single_target = _single_agent_wait_target(wait_agent, wait_target_views)
        if single_target is not None:
            append_wait_status_badge(text, single_target.bucket)
            text.append(" ")
            text.append(single_target.label, style=WAIT_BEAD_ID_STYLE)
            if single_target.turn_name:
                text.append(f" → turn {single_target.turn_name}", style="dim #AF87FF")
            count_text = Text()
        else:
            count_text = format_wait_dependency_summary(
                wait_dependency_counts,
                single_bead_id=single_bead_id,
                stranded_bead_states=dict(waiting_on_stranded),
            )
        if count_text.cell_len:
            text.append(" ")
            text.append_text(count_text)
        turn_bindings = [
            binding
            for binding in getattr(wait_agent, "wait_turn_bindings", ()) or ()
            if getattr(binding, "name", None)
            and getattr(binding, "turn_name", None)
            and not (
                single_target is not None and binding.name == single_target.reference
            )
        ]
        if turn_bindings:
            from sase.core.agent_scan_wire_markers_wait_turn import (
                format_wait_turn_binding,
            )

            text.append(" ")
            text.append(
                ", ".join(
                    format_wait_turn_binding(binding.name, binding.turn_name)
                    for binding in turn_bindings
                ),
                style="#AF87FF",
            )
        append_epic_follow_tokens(
            text,
            views=wait_agent,
            waiting_for=wait_agent.waiting_for,
            follows=(
                wait_dependency_counts.follows
                if wait_dependency_counts is not None
                else None
            ),
        )
        if has_unresolvable_wait_target and wait_agent.waiting_for:
            text.append(" ")
            text.append(
                _UNRESOLVABLE_WAIT_TARGET_GLYPH,
                style=_UNRESOLVABLE_WAIT_TARGET_GLYPH_STYLE,
            )
        deps_satisfied = (
            not wait_agent.waiting_for
            and not wait_agent.waiting_for_beads
            and not wait_agent.waiting_for_hoods
            if wait_deps_satisfied is None
            else wait_deps_satisfied
            and not wait_agent.waiting_for_beads
            and not wait_agent.waiting_for_hoods
        )
        wait_remaining = wait_remaining_seconds(agent, now=now)
        if wait_remaining is not None and wait_remaining > 0 and deps_satisfied:
            text.append(
                f" {format_compact_duration(wait_remaining)}",
                style="#AF87FF",
            )
        elif (
            (
                wait_agent.waiting_for
                or wait_agent.waiting_for_beads
                or wait_agent.waiting_for_hoods
            )
            and wait_agent.wait_duration is not None
            and not wait_agent.wait_until
        ):
            text.append(
                f" +{format_compact_duration(wait_agent.wait_duration)}",
                style="#AF87FF",
            )
        elif wait_agent.wait_until:
            target_label = format_wait_until(wait_agent.wait_until, now=now)
            if wait_remaining is not None and wait_remaining > 0:
                text.append(
                    f" (until {target_label}, "
                    f"{format_compact_duration(wait_remaining)})",
                    style="#AF87FF",
                )
            else:
                text.append(f" (until {target_label})", style="#AF87FF")
    elif agent.status == RESTARTING_STATUS:
        text.append(
            f"{UPDATE_RECOVERY_GLYPH} {RESTARTING_STATUS}", style=RESTARTING_STYLE
        )
        hint = restarting_hint(
            agent.recovery_state,
            reason_text=agent.recovery_reason_text,
            episode_id=agent.recovery_episode_id,
        )
        text.append(f" · {hint}", style=RESTARTING_HINT_STYLE)
    elif agent.status == "RETRYING":
        countdown = ""
        retry_source = status_display_agent(agent).retry_next_at_epoch
        if retry_source:
            import time

            remaining = max(0, int(retry_source - time.time()))
            countdown = f" ({remaining}s)"
        text.append(f"RETRYING{countdown}", style="bold #FF8700")  # Orange
    else:
        text.append(display_status, style="dim")
    if agent.is_monitor and agent.monitor_state in {"failed", "timeout", "lost"}:
        if agent.monitor_state == "timeout":
            text.append(" ⧖", style="bold #FFAF5F")
        elif agent.monitor_state == "failed" and agent.monitor_exit_code is not None:
            text.append(f" ✗ {agent.monitor_exit_code}", style="bold #FF5F5F")
    if (
        agent.is_monitor
        and agent.monitor_state in {"completed", "failed", "timeout", "stopped", "lost"}
        and agent.monitor_exit_code is None
    ):
        # A terminal monitor whose supervisor never reported a real exit
        # code (dead on arrival, or a pre-reboot supervisor whose command
        # outcome is unknown): distinct from the "✗ <code>"/"⧖" badges
        # above, which mean the command itself ran and reported.
        text.append(f" {_MONITOR_STALLED_GLYPH}", style=_MONITOR_STALLED_GLYPH_STYLE)
    if agent.is_gate and agent.gate_state == "failed":
        text.append(" ✗", style=_GATE_FAILURE_GLYPH_STYLE)
    if stranded_done_overlay:
        text.append(f" {STRANDED_GLYPH}", style=STRANDED_LEAF_STYLE)
    elif not waiting_on_stranded and waiting_on_agents:
        text.append(f" {STRANDED_GLYPH}", style=STRANDED_BREADCRUMB_STYLE)
    elif not waiting_on_stranded and stranded_state == "blocked":
        text.append(f" {STRANDED_GLYPH}", style=STRANDED_BREADCRUMB_STYLE)
    elif not waiting_on_stranded and stranded_leaf:
        text.append(f" {STRANDED_GLYPH}", style=STRANDED_LEAF_STYLE)
    text.append(")", style="dim")
    from ._role_grant_mark import role_row_mark

    role_mark = role_row_mark(agent)
    if role_mark is not None:
        text.append(" ")
        text.append(*role_mark)
    chip = escalation_chip_text(
        getattr(agent, "escalation_lineage", None),
        getattr(agent, "escalation_incident", None),
    )
    if chip:
        text.append(f" {chip}", style=ESCALATION_CHIP_STYLE)
    if getattr(agent, "hijack_stop_failed", False):
        text.append(" ⏏ stop failed", style="bold #FF5F5F")
    cause_span = _append_clan_cause_chip(text, agent)
    if cause_span is None:
        _append_finalizer_chip(text, agent)
    _append_tool_run_chip(text, agent, now=now)
    _append_commit_expectation_chip(text, agent)
    if agent.is_monitor and (
        agent.monitor_followup_error
        or agent.monitor_followup_outcome == _MONITOR_FOLLOWUP_DEGRADED_OUTCOME
    ):
        text.append(
            f" {_MONITOR_FOLLOWUP_ERROR_GLYPH}",
            style=_MONITOR_FOLLOWUP_ERROR_GLYPH_STYLE,
        )
    if agent.is_gate and (
        agent.gate_followup_error
        or agent.gate_followup_outcome == _MONITOR_FOLLOWUP_DEGRADED_OUTCOME
    ):
        text.append(
            f" {_GATE_FOLLOWUP_ERROR_GLYPH}",
            style=_GATE_FOLLOWUP_ERROR_GLYPH_STYLE,
        )
    # Retry/fallback annotations for RUNNING agents that have retried
    if agent.status == "RUNNING" and agent.retry_count > 0:
        annotation = f" ↻{agent.retry_count}"
        if agent.using_fallback and agent.fallback_model:
            short_name = short_model_name(agent.fallback_model)
            annotation += f"▸{short_name}"
        text.append(annotation, style="bold #FF8700")  # Orange
    return cause_span
