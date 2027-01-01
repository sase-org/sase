"""Cache-key builder for agent-list agent rows.

:func:`agent_render_key` captures every input that affects the rendered row so
that a cache hit only happens when the visible output would be byte-identical
to the prior render.
"""

from collections.abc import Collection, Mapping
from datetime import datetime
from typing import TYPE_CHECKING, Any

from ..agent_completion import WaitDependencyStatusCounts
from ..models._agent_clan import (
    ClanStatusCounts,
    clan_member_counts,
    clan_project_labels,
)
from ..models.agent import Agent, AgentType
from ..models.agent_bead import agent_has_confirmed_bead
from ..models.agent_nodes import is_agents_tab_agent_node
from ..models.agent_session_members import (
    NO_TURN_LANES,
    TurnLaneCounts,
    is_sequential_agent_session_container,
    turn_lane_counts,
)
from ..models.agent_time import wait_display_agent
from ..models.agent_wait_targets import WaitTargetView
from ..models.tribe_display import TRIBE_IDENTITY_FALLBACK_COLOR
from ._agent_list_helpers import ordered_row_providers
from ._agent_list_render_agent_signature import (
    bare_wait_token,
    live_tool_run_chip_token,
    runtime_signature,
)
from ._clan_queue_budget import ClanQueueBudget, clan_queue_budget
from ._queue_weight_badge import agent_queue_budget_badge

if TYPE_CHECKING:
    from ._clan_wave_gutter import ClanWaveGutter


def _freeze_jsonish(value: Any) -> Any:
    if isinstance(value, Mapping):
        return tuple(
            sorted((str(key), _freeze_jsonish(item)) for key, item in value.items())
        )
    if isinstance(value, (list, tuple)):
        return tuple(_freeze_jsonish(item) for item in value)
    return value


def _failure_focus_token(agent: Agent) -> tuple[Any, ...] | None:
    """Compact FailureFocus token so cause-chip and failed-time renders cache."""
    focus = getattr(agent, "failure_focus", None)
    if focus is None:
        return None
    failed = focus.failed_row
    not_adopted = focus.not_adopted
    return (
        focus.member_label,
        failed.name,
        failed.stop_time,
        failed.duration_seconds,
        focus.finalizer_chip,
        focus.finalizer_chip_style,
        None
        if not_adopted is None
        else (not_adopted.name, not_adopted.kind, not_adopted.starter_name),
        focus.blocked,
        focus.extra_failed,
    )


def agent_file_change_hint(agent: Agent) -> bool:
    from .file_panel._diff import diff_badge_uses_live_hint

    classified = agent.diff_has_real_edits
    linked = agent.linked_file_change_hint
    if diff_badge_uses_live_hint(agent) and agent.live_file_change_hint is not None:
        # Active primary workspaces are fresh and win over their persisted
        # fallback. Persisted linked-repository commits remain an independent
        # pencil source, matching the separate linked DELTAS groups.
        if agent.live_file_change_hint is True or linked is True:
            return True
        if agent.live_file_change_hint is False or linked is False:
            return False
    if classified is True:
        return True
    if linked is True:
        return True
    if classified is False or linked is False:
        return False
    live = agent.live_file_change_hint
    if live is not None:
        return live
    return bool(agent.diff_path)


def agent_render_key(
    agent: Agent,
    index: int,
    *,
    is_selected: bool,
    fold_annotation: str,
    is_expanded: bool,
    is_marked: bool,
    fold_restore_marked: bool = False,
    is_unread: bool = False,
    hint_char: str | None = None,
    tribe_label: str | None = None,
    panel_tribe: str | None = None,
    tribe_colors: Mapping[str, str] | None = None,
    now: datetime | None = None,
    tier_styles: tuple[str, ...] = (),
    wait_deps_satisfied: bool | None = None,
    wait_dependency_counts: WaitDependencyStatusCounts | None = None,
    wait_target_views: tuple[WaitTargetView, ...] = (),
    has_unresolvable_wait_target: bool = False,
    clan_counts: ClanStatusCounts | None = None,
    clan_budget: ClanQueueBudget | None = None,
    clan_unknown_wait_count: int = 0,
    unread_agent_ids: Collection[tuple[AgentType, str, str | None]] = (),
    turn_lanes: TurnLaneCounts | None = None,
    show_machine_chip: bool = False,
    tab_chip: tuple[str, str] | None = None,
    clan_projects: tuple[str, ...] | None = None,
    clan_wave_gutter: "ClanWaveGutter | None" = None,
    stranded_signature: tuple[Any, ...] = (),
    width: int = 0,
) -> tuple[Any, ...]:
    """Build the cache key for a single agent row.

    Captures every input that affects ``format_agent_option``'s output,
    plus conservative grouping inputs such as ``agent.tribe``. The key is
    intentionally explicit (no ``vars(agent)``) so adding a new visible
    field is a deliberate edit here rather than a silent cache desync.
    """
    # Imported lazily to keep the TUI startup closure lean.
    from sase.core.wait_epic_follow_view import epic_follow_state_token

    from ._role_grant_mark import role_row_mark

    wait_agent = wait_display_agent(agent)
    if agent.is_clan_container and clan_budget is None:
        clan_budget = clan_queue_budget(agent)
    visible_clan_counts = (
        (
            clan_member_counts(agent, unread_agent_ids)
            if unread_agent_ids
            else clan_member_counts(agent)
        )
        if agent.is_clan_container and clan_counts is None
        else clan_counts
    )
    visible_clan_projects = (
        clan_project_labels(agent)
        if agent.is_clan_container and clan_projects is None
        else clan_projects
    )
    node_unread = is_unread and is_agents_tab_agent_node(agent)
    semantic_tribes = tuple(
        dict.fromkeys(
            (
                *agent.clan_tribes,
                *((tribe_label,) if tribe_label is not None else ()),
            )
        )
    )
    tribe_color_fingerprint = tuple(
        (
            tribe,
            (
                tribe_colors.get(tribe, TRIBE_IDENTITY_FALLBACK_COLOR)
                if tribe_colors is not None
                else TRIBE_IDENTITY_FALLBACK_COLOR
            ),
        )
        for tribe in semantic_tribes
    )
    is_container_row = agent.is_clan_container or is_sequential_agent_session_container(
        agent
    )
    lanes = (
        (turn_lane_counts(agent) if is_container_row else NO_TURN_LANES)
        if turn_lanes is None
        else turn_lanes
    )
    return (
        agent.identity,
        stranded_signature,
        index,
        is_selected,
        fold_annotation,
        is_expanded,
        is_marked,
        fold_restore_marked,
        node_unread,
        hint_char,
        show_machine_chip,
        tribe_label,
        panel_tribe,
        tribe_color_fingerprint,
        agent.approve,
        agent.auto_approve_plan_action,
        agent.tribe,
        agent.agent_clan,
        agent.agent_clan_generation,
        agent.is_clan_container,
        agent.is_imported_agent_session_container,
        agent.is_agent_session_container_row,
        agent.tree_parent_key,
        agent.tree_depth,
        clan_wave_gutter,
        agent.clan_waves if agent.is_clan_container else None,
        agent.clan_tribes,
        agent.agent_name,
        agent.presented_agent_name,
        None
        if agent.imported_source_owner is None
        else (
            agent.imported_source_owner.username,
            agent.imported_source_owner.machine_name,
        ),
        agent.monitor_id,
        agent.monitor_state,
        agent.monitor_label,
        agent.monitor_start_status,
        agent.monitor_stop_status,
        agent.monitor_exit_code,
        agent.monitor_followup_outcome,
        agent.monitor_followup_error,
        agent.monitor_followup_agent,
        agent.monitor_followup_degraded_reason,
        agent.monitor_host_completion_status,
        agent.gate_id,
        agent.gate_state,
        agent.gate_start_status,
        agent.gate_stop_status,
        agent.gate_accent,
        agent.gate_label,
        agent.gate_execution_active,
        agent.gate_finalize_proc_id,
        agent.gate_followup_outcome,
        agent.gate_followup_error,
        tuple(wait_agent.waiting_for),
        tuple(wait_agent.waiting_for_beads),
        tuple(wait_agent.waiting_for_hoods),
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
        tuple(wait_agent.wait_for_epics_of),
        epic_follow_state_token(wait_agent),
        wait_deps_satisfied,
        wait_dependency_counts,
        tuple(
            (
                target.label,
                target.bucket,
                target.identity,
                target.origin,
                target.turn_name,
                target.reference,
            )
            for target in wait_target_views
        ),
        has_unresolvable_wait_target,
        wait_agent.queue_weight,
        wait_agent.queue_weight_explicit,
        wait_agent.queue_weight_invalid,
        wait_agent.queue_weight_error,
        role_row_mark(agent),
        wait_agent.wait_runners,
        wait_agent.wait_runners_explicit,
        wait_agent.queue_capacity,
        wait_agent.queue_capacity_explicit,
        wait_agent.queue_capacity_multiplier,
        wait_agent.wait_priority,
        wait_agent.wait_priority_explicit,
        wait_agent.slot_requested_at,
        wait_agent.runner_slots_in_use,
        wait_agent.runner_occupied_capacity,
        wait_agent.runner_effective_limit,
        wait_agent.runner_admission_limit,
        wait_agent.runner_slot_queue_position,
        wait_agent.runner_slot_queue_size,
        _freeze_jsonish(wait_agent.runner_capacity_blockers),
        wait_agent.runner_capacity_shortfall,
        wait_agent.runner_eligible,
        # Occupancy accounting lives on the row itself (never the wait
        # display source), for agent rows and clan containers alike.
        agent.capacity_state,
        agent.capacity_charged,
        agent.capacity_weight_source,
        agent.capacity_reason,
        agent.capacity_claim_owner_key,
        agent.capacity_claim_holder_dir,
        agent.capacity_claim_holder_name,
        agent.capacity_accounting_available,
        wait_agent.held_by,
        wait_agent.hold_expires_at,
        agent_file_change_hint(agent),
        agent.reverted,
        agent_has_confirmed_bead(agent),
        ordered_row_providers(agent),
        visible_clan_counts,
        # A live session can show the budget of a folded turn, which no field of
        # its own names.
        clan_budget.badge
        if clan_budget is not None
        else agent_queue_budget_badge(agent),
        visible_clan_projects,
        clan_unknown_wait_count,
        agent.hidden,
        agent.retry_attempt,
        agent.recovery_state,
        agent.recovery_reason,
        agent.recovery_reason_text,
        agent.recovery_episode_id,
        agent.recovery_stale_pending,
        _freeze_jsonish(agent.auto_restart_provenance),
        agent.fleet_origin_alias,
        agent.fleet_origin_installation_id,
        agent.fleet_logical_key,
        agent.fleet_exact_key,
        agent.fleet_revision,
        _freeze_jsonish(agent.fleet_row_revision),
        agent.fleet_followed,
        agent.fleet_freshness,
        agent.fleet_connection_health,
        agent.fleet_observed_at_unix,
        agent.fleet_host_status,
        agent.fleet_host_feed_error,
        _freeze_jsonish(agent.fleet_capabilities),
        _freeze_jsonish(agent.fleet_content),
        agent.fleet_bounded_intent if agent.fleet_dispatch_status else None,
        agent.fleet_diagnostic,
        _freeze_jsonish(agent.fleet_dispatch_operation_key),
        agent.fleet_dispatch_status,
        agent.fleet_dispatch_message,
        agent.fleet_dispatch_prompt,
        _freeze_jsonish(agent.fleet_dispatch_payload),
        _freeze_jsonish(agent.fleet_attention),
        agent.project_display_name,
        agent.is_workflow_child,
        agent.appears_as_agent,
        agent.is_anonymous,
        agent.step_type,
        agent.embedded_workflow_name,
        agent.is_pre_prompt_step,
        agent.agent_type,
        agent.display_name,
        agent.display_status,
        agent.cl_name,
        agent.proc_label,
        agent.proc_safe_preview,
        agent.proc_language,
        tier_styles,
        runtime_signature(agent, now),
        live_tool_run_chip_token(agent, now),
        _failure_focus_token(agent),
        width,
        lanes,
        tab_chip,
    )
