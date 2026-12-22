"""LRU caches and cache-key builders for agent-list row rendering.

The caches live on the AgentList widget instance (one per widget); the
key builders capture every input that affects the rendered Option so
that a cache hit only happens when the visible output would be
byte-identical to the prior render.
"""

from collections import OrderedDict
from collections.abc import Collection, Mapping
from datetime import datetime
from typing import TYPE_CHECKING, Any, Literal

from rich.text import Text
from textual.widgets.option_list import Option

from ..agent_completion import WaitDependencyStatusCounts
from ..models._agent_clan import (
    ClanStatusCounts,
    clan_member_counts,
    clan_project_labels,
)
from ..models.agent_nodes import is_agents_tab_agent_node
from ..models.agent import Agent, AgentType
from ..models.agent_wait_targets import WaitTargetView
from ..models.agent_bead import agent_has_confirmed_bead
from ..models.agent_session_members import (
    NO_TURN_LANES,
    TurnLaneCounts,
    is_sequential_agent_session_container,
    turn_lane_counts,
)
from ..models.agent_groups import GroupingMode, GroupRow
from ..models.agent_time import row_runtime_or_wait_ticks, wait_display_agent
from ..models.tribe_display import TRIBE_IDENTITY_FALLBACK_COLOR
from sase.ace.tui.tool_runs.attribution import (
    row_identity_from_agent,
    select_live_runs,
)
from sase.ace.tui.tool_runs.row_chip import tool_run_chip_token
from sase.ace.tui.tool_runs.snapshot import get_snapshot, tool_runs_disabled_reason
from sase.core.time import local_now
from ._agent_list_helpers import ordered_row_providers

if TYPE_CHECKING:
    from ._clan_wave_gutter import ClanWaveGutter

_AGENT_CACHE_MAX = 512
_BANNER_CACHE_MAX = 128
BannerMarkState = Literal["none", "partial", "all"]


def _freeze_jsonish(value: Any) -> Any:
    if isinstance(value, Mapping):
        return tuple(
            sorted((str(key), _freeze_jsonish(item)) for key, item in value.items())
        )
    if isinstance(value, (list, tuple)):
        return tuple(_freeze_jsonish(item) for item in value)
    return value


def _bounded_lru_get(cache: "OrderedDict[Any, Any]", key: Any) -> Any:
    """Move *key* to most-recent if present and return its value, else ``None``.

    LRU eviction happens in :func:`_bounded_lru_put`; ``get`` only touches
    ordering when the key already exists.
    """
    value = cache.get(key)
    if value is not None:
        cache.move_to_end(key)
    return value


def _bounded_lru_put(
    cache: "OrderedDict[Any, Any]", key: Any, value: Any, *, maxsize: int
) -> None:
    cache[key] = value
    cache.move_to_end(key)
    while len(cache) > maxsize:
        cache.popitem(last=False)


def _finalizer_summary_token(agent: Agent) -> tuple[Any, ...] | None:
    """Compact finalizer summary token (deliberate key edit, plan §3.5)."""
    from ..models.finalizer_row_state import finalizer_summary_token

    return finalizer_summary_token(agent)


def _commit_expectation_token(agent: Agent) -> tuple[Any, ...] | None:
    """Own settled-record token; session rows fold members via recursion."""
    from ..models.agent_commit_expectation import commit_expectation_token

    return commit_expectation_token(agent)


def _bare_wait_token(wait_agent: Agent) -> tuple[str | None, ...] | None:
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


def _tool_run_chip_token(agent: Agent, now: datetime | None) -> tuple[Any, ...] | None:
    """Pure side-cache lookup for the live-only ⚒ chip (plan §3.6).

    Returns None while the snapshot is empty or the row has no live run.
    The minute bucket is part of the token so a tick repaints only when
    the text can have changed. Containers invalidate through the existing
    recursion into children in ``_runtime_signature``.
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


def _runtime_signature(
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
        _runtime_signature(child, now, seen)
        for child in getattr(agent, "runtime_children", ())
    )
    followup_signature = tuple(
        _runtime_signature(child, now, seen)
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
        _bare_wait_token(wait_agent),
        getattr(agent, "retry_next_at_epoch", None),
        agent.retry_count,
        agent.using_fallback,
        agent.fallback_model,
        _finalizer_summary_token(agent),
        _commit_expectation_token(agent),
        _tool_run_chip_token(agent, now),
        _quantize_now(now) if time_sensitive else None,
    )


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

    wait_agent = wait_display_agent(agent)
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
        _bare_wait_token(wait_agent),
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
        _runtime_signature(agent, now),
        _tool_run_chip_token(agent, now),
        _failure_focus_token(agent),
        width,
        lanes,
        tab_chip,
    )


def banner_render_key(
    group: GroupRow,
    agents: list[Agent],
    *,
    width: int,
    sequence: int,
    selectable: bool,
    mode: GroupingMode,
    tier_styles: tuple[str, ...],
    hint_char: str | None,
    mark_state: BannerMarkState = "none",
) -> tuple[Any, ...]:
    """Stable cache key for :func:`format_banner_option`.

    The chip portion of a banner reflects the agent set's status
    distribution, so the key folds in each group agent's identity, status,
    bucket, and monitor state: a row can move between running and monitoring
    without changing its status word or bucket. ``width`` and ``sequence`` are part
    of the key because they affect the rendered Option directly.
    """
    member_sig = tuple(
        (
            a.identity,
            a.status,
            a.status_bucket,
            a.monitor_state,
            a.monitor_start_status,
            a.monitor_stop_status,
            a.fleet_host_running_count,
            a.fleet_host_total_count,
            a.fleet_host_waiting_count,
            a.fleet_host_failed_count,
            a.fleet_host_done_count,
            a.fleet_host_unknown_count,
            a.fleet_host_status,
            a.fleet_host_feed_error,
            a.fleet_freshness,
            a.fleet_host_cache_age_seconds,
            a.hidden,
            a.is_workflow_child,
            a.is_clan_container,
            a.tree_parent_key,
            a.tree_depth,
            tuple(
                (
                    child.identity,
                    child.status,
                    child.status_bucket,
                    child.monitor_state,
                    child.monitor_start_status,
                    child.monitor_stop_status,
                )
                for child in a.runtime_children
            ),
        )
        for a in agents
    )
    return (
        group.group_key,
        group.level,
        bool(group.is_collapsed),
        bool(group.has_child_groups),
        width,
        sequence,
        selectable,
        mode,
        tier_styles,
        hint_char,
        mark_state,
        member_sig,
    )


class AgentRenderCache:
    """Per-widget LRU cache for agent and banner row rendering.

    Lives on the AgentList instance so each widget owns its own bounded
    cache (separate widgets render independently and a process-wide
    cache would let an idle panel pin entries for an active one).
    """

    def __init__(self) -> None:
        self._agent: OrderedDict[tuple[Any, ...], tuple[Text, Text, str]] = (
            OrderedDict()
        )
        self._banner: OrderedDict[tuple[Any, ...], Option] = OrderedDict()

    def get_agent(self, key: tuple[Any, ...]) -> tuple[Text, Text, str] | None:
        return _bounded_lru_get(self._agent, key)

    def put_agent(self, key: tuple[Any, ...], value: tuple[Text, Text, str]) -> None:
        _bounded_lru_put(self._agent, key, value, maxsize=_AGENT_CACHE_MAX)

    def get_banner(self, key: tuple[Any, ...]) -> Option | None:
        return _bounded_lru_get(self._banner, key)

    def put_banner(self, key: tuple[Any, ...], value: Option) -> None:
        _bounded_lru_put(self._banner, key, value, maxsize=_BANNER_CACHE_MAX)

    def invalidate_agent(self, identity: Any) -> None:
        """Drop every cached entry whose key starts with *identity*.

        Used by ``patch_agent_row`` callers to bust stale renders without
        flushing the whole cache. Keys are tuples whose first element is
        ``agent.identity`` (see :func:`agent_render_key`).
        """
        stale = [k for k in self._agent if k and k[0] == identity]
        for k in stale:
            self._agent.pop(k, None)

    def clear(self) -> None:
        self._agent.clear()
        self._banner.clear()

    def __len__(self) -> int:
        return len(self._agent) + len(self._banner)
