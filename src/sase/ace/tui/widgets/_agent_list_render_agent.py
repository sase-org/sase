"""Agent row rendering — builds the ``(left, suffix, option_id)`` parts
for one agent in the list, plus a memoized wrapper backed by
:class:`AgentRenderCache`.

Leading chrome and the status parenthetical live in
``_agent_list_render_agent_prefix`` and ``_agent_list_render_agent_status``.
"""

from collections.abc import Collection, Mapping
from datetime import datetime
from typing import TYPE_CHECKING, Any

from rich.text import Text
from sase.bead.stranded_presentation import (
    STRANDED_BREADCRUMB_STYLE,
    STRANDED_GLYPH,
    STRANDED_LEAF_STYLE,
)

from ..agent_completion import WaitDependencyStatusCounts
from ..agent_count_chip import format_agent_count_chip
from ..wait_status_presentation import (
    WAIT_UNKNOWN_GLYPH,
    WAIT_UNKNOWN_GLYPH_STYLE,
)
from ..models._agent_clan import (
    ClanStatusCounts,
    clan_member_counts,
    clan_project_labels,
)
from ..models.agent import Agent, AgentType, format_compact_duration
from ..models.agent_wait_targets import WaitTargetView
from ..models.agent_bead import agent_has_confirmed_bead
from ..models.agent_session_members import (
    NO_TURN_LANES,
    TurnLaneCounts,
    is_sequential_agent_session_container,
    turn_lane_counts,
)
from ..models.agent_nodes import is_agents_tab_agent_node
from ..models.agent_panels import normalize_panel_key
from ._agent_list_render_agent_prefix import (
    append_agent_row_prefix,
    tribe_style,
)
from ._agent_list_render_agent_status import (
    append_agent_row_status,
    row_has_droppable_cause_chip,
)
from ._agent_list_render_cache import (
    AgentRenderCache,
    agent_file_change_hint,
    agent_render_key,
)
from ._agent_list_render_layout import build_runtime_suffix
from ._clan_queue_budget import (
    ClanQueueBudget,
    append_clan_queue_budget_badge,
    clan_queue_budget,
)
from ._owner_badge import append_owner_badge
from ._queue_weight_badge import append_capacity_mark

if TYPE_CHECKING:
    from ._clan_wave_gutter import ClanWaveGutter
from ._agent_list_styling import (
    _AGENT_NAME_ANNOTATION_STYLE,
    _BEAD_LINKED_AGENT_GLYPH,
    _BEAD_LINKED_AGENT_GLYPH_STYLE,
    _CLAN_NAME_STYLE,
    _AGENT_SESSION_NAME_STYLE,
    _FILE_CHANGE_GLYPH,
    _FILE_CHANGE_GLYPH_STYLE,
    _FOLD_RESTORE_GLYPH,
    _FOLD_RESTORE_GLYPH_STYLE,
    _GATE_COUNT_GLYPH_STYLE,
    _GATE_FAILED_COUNT_GLYPH_STYLE,
    _GATE_GLYPH,
    _GATE_SETTLED_COUNT_GLYPH_STYLE,
    _MONITOR_COUNT_GLYPH_STYLE,
    _MONITOR_GLYPH,
    _MONITOR_SETTLED_COUNT_GLYPH_STYLE,
    _NAMED_PROC_ID_STYLE,
)


def _has_file_change_hint(agent: Agent) -> bool:
    return agent_file_change_hint(agent)


def _inline_tribe_label(tribe_label: str | None) -> str | None:
    """Return the tribe label that belongs inline on an agent node."""
    if normalize_panel_key(tribe_label) is None:
        return None
    return tribe_label


_FLEET_HEALTHY_CONNECTION_HEALTH = frozenset({"online"})
_FLEET_HEALTHY_FRESHNESS = frozenset({"fresh"})


def _fleet_bounded_intent_list_visible(agent: Agent) -> bool:
    """Whether a remote row's intent belongs in the compact list row."""
    return bool(agent.fleet_dispatch_status)


def _fleet_last_seen_label(agent: Agent) -> str | None:
    """Return a "last seen Xm ago" label for a remote row confirmed gone.

    Anchored on the owner's own last observation (``fleet_observed_at_unix``)
    rather than wall-clock render time, so the label is stable across
    renders between polls instead of ticking on every redraw, and immune to
    clock skew between machines.
    """
    if agent.status != "WAS RUNNING" or agent.fleet_observed_at_unix is None:
        return None
    anchor = agent.stop_time or agent.start_time
    if anchor is None:
        return None
    observed = datetime.fromtimestamp(agent.fleet_observed_at_unix, tz=anchor.tzinfo)
    elapsed = (observed - anchor).total_seconds()
    if elapsed < 0:
        return None
    return f"last seen {format_compact_duration(elapsed)} ago"


def _append_fleet_summary(text: Text, agent: Agent) -> None:
    if not agent.fleet_origin_alias:
        return
    fields: list[str] = []
    if agent.fleet_host_status == "invalid" or agent.fleet_host_feed_error:
        fields.append("feed invalid")
    health = agent.fleet_connection_health
    if health and health not in _FLEET_HEALTHY_CONNECTION_HEALTH:
        fields.append(health)
    freshness = agent.fleet_freshness
    if freshness and freshness not in _FLEET_HEALTHY_FRESHNESS:
        fields.append(freshness)
    last_seen = _fleet_last_seen_label(agent)
    if last_seen:
        fields.append(last_seen)
    if agent.fleet_bounded_intent and _fleet_bounded_intent_list_visible(agent):
        fields.append(agent.fleet_bounded_intent)
    if not fields:
        return
    brief = " · ".join(dict.fromkeys(fields))
    if len(brief) > 48:
        brief = f"{brief[:45]}..."
    text.append(" ")
    text.append(brief, style="dim #87D7D7")


def agent_option_id(index: int, agent: Agent) -> str:
    """Return the OptionList id of *agent*'s row at panel-local position *index*."""
    return f"{index}:{agent.agent_type.value}:{agent.cl_name}"


def format_agent_option(
    agent: Agent,
    index: int,
    *,
    is_selected: bool,
    fold_annotation: str = "",
    is_expanded: bool = False,
    is_marked: bool = False,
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
    stranded_view: Any | None = None,
    width: int = 0,
) -> tuple[Text, Text, str]:
    """Build ``(left_text, suffix_text, option_id)`` parts for an agent row."""
    # Deferred so the clan-wave modules stay off the TUI startup import path;
    # after first use this is only a ``sys.modules`` hit.
    from ._clan_wave_presentation import format_clan_wave_pips
    from ..models.agent_stranded import agent_stranded_view

    tribe_label = _inline_tribe_label(tribe_label)
    stranded_view = stranded_view or agent_stranded_view(agent)
    visible_clan_projects = (
        clan_project_labels(agent)
        if clan_projects is None and agent.is_clan_container
        else clan_projects or ()
    )
    text = append_agent_row_prefix(
        agent,
        is_selected=is_selected,
        is_expanded=is_expanded,
        is_marked=is_marked,
        hint_char=hint_char,
        tribe_label=tribe_label,
        tribe_colors=tribe_colors,
        tier_styles=tier_styles,
        show_machine_chip=show_machine_chip,
        tab_chip=tab_chip,
        clan_projects=visible_clan_projects,
        clan_wave_gutter=clan_wave_gutter,
    )
    if agent.is_clan_container:
        if clan_budget is None:
            clan_budget = clan_queue_budget(agent)
        append_clan_queue_budget_badge(text, clan_budget)
    cause_span = append_agent_row_status(
        text,
        agent,
        now=now,
        wait_deps_satisfied=wait_deps_satisfied,
        wait_dependency_counts=wait_dependency_counts,
        wait_target_views=wait_target_views,
        has_unresolvable_wait_target=has_unresolvable_wait_target,
        stranded_state=getattr(getattr(stranded_view, "verdict", None), "state", None),
        waiting_on_stranded=getattr(stranded_view, "waiting_on", ()),
        waiting_on_agents=getattr(stranded_view, "waiting_on_agents", ()),
    )
    is_agent_session_container_row = agent.is_agent_session_container_row

    # Fold annotation for workflow parents.  ``×N +M`` / ``×N −M`` (with
    # extra hidden/shown info) renders dim; the bare ``×N`` collapsed
    # form keeps its dim-cyan accent so the count still pops.
    if fold_annotation:
        if "+" in fold_annotation or "−" in fold_annotation:
            text.append(fold_annotation, style="dim")
        else:
            text.append(fold_annotation, style="dim #00D7D7")
    if fold_restore_marked:
        text.append(" ")
        text.append(_FOLD_RESTORE_GLYPH, style=_FOLD_RESTORE_GLYPH_STYLE)

    if agent.is_clan_container:
        visible_clan_counts = (
            (
                clan_member_counts(agent, unread_agent_ids)
                if unread_agent_ids
                else clan_member_counts(agent)
            )
            if clan_counts is None
            else clan_counts
        )
        clan_chip = format_agent_count_chip(
            stopped=visible_clan_counts.awaiting,
            running=visible_clan_counts.running,
            monitoring=visible_clan_counts.monitoring,
            queued=visible_clan_counts.queued,
            waiting=visible_clan_counts.waiting,
            failed=visible_clan_counts.failed,
            unread=visible_clan_counts.unread,
            done=visible_clan_counts.done,
            unknown_wait=(
                clan_unknown_wait_count if visible_clan_counts.waiting else 0
            ),
        )
        if clan_chip:
            text.append(" ")
            text.append_text(clan_chip)
        # Occupancy mark: what the clan's distinct claims are charged now.
        # Clan containers carry the summed member aggregate, so a collapsed
        # clan still shows the occupancy its hidden members hold.
        append_capacity_mark(text, agent)
        if clan_unknown_wait_count > 0 and not visible_clan_counts.waiting:
            text.append(" ")
            text.append(
                f"{WAIT_UNKNOWN_GLYPH}{clan_unknown_wait_count}",
                style=WAIT_UNKNOWN_GLYPH_STYLE,
            )
        clan_stranded_ids = getattr(stranded_view, "clan_stranded_ids", ())
        clan_stranded_member_keys = getattr(
            stranded_view,
            "clan_stranded_member_keys",
            (),
        )
        if clan_stranded_ids:
            clan_leaf_direct = getattr(stranded_view, "clan_leaf_direct", False)
            text.append(" ")
            text.append(
                f"{STRANDED_GLYPH}{len(clan_stranded_ids)}",
                style=(
                    STRANDED_LEAF_STYLE
                    if clan_leaf_direct
                    else STRANDED_BREADCRUMB_STYLE
                ),
            )
        wave_pips = format_clan_wave_pips(
            agent.clan_waves,
            stranded_member_keys=frozenset(clan_stranded_member_keys),
        )
        if wave_pips:
            text.append(" ")
            text.append_text(wave_pips)

    is_container_row = agent.is_clan_container or is_sequential_agent_session_container(
        agent
    )
    lanes = (
        (turn_lane_counts(agent) if is_container_row else NO_TURN_LANES)
        if turn_lanes is None
        else turn_lanes
    )
    if lanes.monitor.running and is_container_row:
        text.append(" ")
        text.append(
            f"{_MONITOR_GLYPH}{lanes.monitor.running}",
            style=_MONITOR_COUNT_GLYPH_STYLE,
        )
    if lanes.monitor.settled and is_container_row:
        text.append(" ")
        text.append(
            f"{_MONITOR_GLYPH}{lanes.monitor.settled}",
            style=_MONITOR_SETTLED_COUNT_GLYPH_STYLE,
        )
    if lanes.gate.running and is_container_row:
        text.append(" ")
        text.append(f"{_GATE_GLYPH}{lanes.gate.running}", style=_GATE_COUNT_GLYPH_STYLE)
    if lanes.gate.settled and is_container_row:
        text.append(" ")
        text.append(
            f"{_GATE_GLYPH}{lanes.gate.settled}",
            style=_GATE_SETTLED_COUNT_GLYPH_STYLE,
        )
    if lanes.gate.failed and is_container_row:
        text.append(" ")
        text.append(
            f"{_GATE_GLYPH}{lanes.gate.failed}",
            style=_GATE_FAILED_COUNT_GLYPH_STYLE,
        )

    # Authoritative-only: modern phase launch metadata renders immediately;
    # legacy candidates render after an O(1) confirmed-cache read warmed off
    # the event loop. Cold or missing legacy candidates render no glyph.
    if not agent.is_clan_container and agent_has_confirmed_bead(agent):
        text.append(" ")
        text.append(_BEAD_LINKED_AGENT_GLYPH, style=_BEAD_LINKED_AGENT_GLYPH_STYLE)

    # Shared trailing identity block. Grouping rows distinguish their name by
    # color; bead context stays to the left and clan tribes stay to the right.
    # Kind, name, and tribe inputs already participate in ``agent_render_key``;
    # static style changes need no cache-key input.
    identity_name_style = _AGENT_NAME_ANNOTATION_STYLE
    presented_name: str | None
    if agent.is_clan_container:
        identity_name_style = _CLAN_NAME_STYLE
        presented_name = agent.display_name
    elif agent.is_named_proc:
        identity_name_style = _NAMED_PROC_ID_STYLE
        presented_name = f"[{agent.proc_language}]" if agent.proc_language else None
    else:
        presented_name = agent.presented_agent_name or agent.agent_name
        if is_agent_session_container_row:
            identity_name_style = _AGENT_SESSION_NAME_STYLE

    if presented_name:
        text.append(" ")
        text.append(presented_name, style=identity_name_style)
        append_owner_badge(text, agent)

    _append_fleet_summary(text, agent)

    if agent.is_clan_container:
        rendered_tribes = tuple(
            dict.fromkeys(
                tribe
                for tribe in agent.clan_tribes
                if normalize_panel_key(tribe) != normalize_panel_key(panel_tribe)
            )
        )
        for clan_tribe in rendered_tribes:
            text.append(
                f" @{clan_tribe}",
                style=tribe_style(clan_tribe, tribe_colors),
            )
        if tribe_label and tribe_label not in rendered_tribes:
            text.append(
                f" @{tribe_label}",
                style=tribe_style(tribe_label, tribe_colors),
            )

    # Embedded workflow annotation for child steps
    if agent.embedded_workflow_name:
        text.append(" ", style="")
        if agent.is_pre_prompt_step:
            text.append("▲", style="bold #5F87AF")
        else:
            text.append("▼", style="bold #D7AF5F")
        text.append(f"#{agent.embedded_workflow_name}", style="dim #AF87D7")

    node_unread = is_unread and is_agents_tab_agent_node(agent)
    runtime_suffix = build_runtime_suffix(agent, now=now, is_unread=node_unread)
    if not agent.is_clan_container and _has_file_change_hint(agent):
        runtime_with_file_change = Text()
        if runtime_suffix.cell_len:
            runtime_with_file_change.append_text(runtime_suffix)
            runtime_with_file_change.append(" ")
        runtime_with_file_change.append(
            _FILE_CHANGE_GLYPH,
            style=_FILE_CHANGE_GLYPH_STYLE,
        )
    else:
        runtime_with_file_change = runtime_suffix

    suffix = runtime_with_file_change
    if width > 0 and cause_span is not None:
        gap = 2 if suffix.cell_len else 0
        if text.cell_len + gap + suffix.cell_len > width:
            text = _drop_plain_span(text, cause_span)
    return text, suffix, agent_option_id(index, agent)


def _drop_plain_span(text: Text, span: tuple[int, int]) -> Text:
    """Return *text* with the ``[start, end)`` plain-text span removed."""
    start, end = span
    if start >= end:
        return text
    dropped = Text()
    dropped.append_text(text[:start])
    dropped.append_text(text[end:])
    return dropped


type _AgentOptionInputs = tuple[
    str | None,
    Any,
    ClanStatusCounts | None,
    ClanQueueBudget | None,
    tuple[str, ...],
    TurnLaneCounts,
]


def _derive_agent_option_inputs(
    agent: Agent,
    tribe_label: str | None,
    unread_agent_ids: Collection[tuple[AgentType, str, str | None]],
) -> _AgentOptionInputs:
    """Derive the cache-key/render inputs computed from *agent* alone."""
    from ..models.agent_stranded import agent_stranded_view

    inline_label = _inline_tribe_label(tribe_label)
    stranded_view = agent_stranded_view(agent)
    visible_clan_counts = (
        (
            clan_member_counts(agent, unread_agent_ids)
            if unread_agent_ids
            else clan_member_counts(agent)
        )
        if agent.is_clan_container
        else None
    )
    visible_clan_projects = (
        clan_project_labels(agent) if agent.is_clan_container else ()
    )
    is_container_row = agent.is_clan_container or is_sequential_agent_session_container(
        agent
    )
    lanes = turn_lane_counts(agent) if is_container_row else NO_TURN_LANES
    return (
        inline_label,
        stranded_view,
        visible_clan_counts,
        clan_queue_budget(agent) if agent.is_clan_container else None,
        visible_clan_projects,
        lanes,
    )


def _effective_cause_chip_width(agent: Agent, width: int) -> int:
    """Return the width that keys *agent*'s render, dropping it when inert.

    Only Failed-clan rows with a cause chip change output with *width*
    (the chip drops under a narrow clip in :func:`format_agent_option`);
    every other row renders identically, so keying them on ``0`` keeps the
    render cache hot across column-width changes.
    """
    return width if row_has_droppable_cause_chip(agent) else 0


def _agent_option_key_from_derived(
    agent: Agent,
    index: int,
    derived: _AgentOptionInputs,
    *,
    is_selected: bool,
    fold_annotation: str = "",
    is_expanded: bool = False,
    is_marked: bool = False,
    fold_restore_marked: bool = False,
    is_unread: bool = False,
    hint_char: str | None = None,
    panel_tribe: str | None = None,
    tribe_colors: Mapping[str, str] | None = None,
    now: datetime | None = None,
    tier_styles: tuple[str, ...] = (),
    wait_deps_satisfied: bool | None = None,
    wait_dependency_counts: WaitDependencyStatusCounts | None = None,
    wait_target_views: tuple[WaitTargetView, ...] = (),
    has_unresolvable_wait_target: bool = False,
    clan_unknown_wait_count: int = 0,
    unread_agent_ids: Collection[tuple[AgentType, str, str | None]] = (),
    show_machine_chip: bool = False,
    tab_chip: tuple[str, str] | None = None,
    clan_wave_gutter: "ClanWaveGutter | None" = None,
    width: int = 0,
) -> tuple[Any, ...]:
    """Build the cache key from already-derived agent inputs.

    Single key site shared by :func:`peek_cached_agent_option` and
    :func:`cached_format_agent_option` so a patch-boundary lookup and
    the render it guards can never drift apart.
    """
    (
        tribe_label,
        stranded_view,
        visible_clan_counts,
        clan_budget,
        visible_clan_projects,
        lanes,
    ) = derived
    return agent_render_key(
        agent,
        index,
        is_selected=is_selected,
        fold_annotation=fold_annotation,
        is_expanded=is_expanded,
        is_marked=is_marked,
        fold_restore_marked=fold_restore_marked,
        is_unread=is_unread,
        hint_char=hint_char,
        tribe_label=tribe_label,
        panel_tribe=panel_tribe,
        tribe_colors=tribe_colors,
        now=now,
        tier_styles=tier_styles,
        wait_deps_satisfied=wait_deps_satisfied,
        wait_dependency_counts=wait_dependency_counts,
        wait_target_views=wait_target_views,
        has_unresolvable_wait_target=has_unresolvable_wait_target,
        clan_counts=visible_clan_counts,
        clan_budget=clan_budget,
        clan_unknown_wait_count=clan_unknown_wait_count,
        unread_agent_ids=unread_agent_ids,
        turn_lanes=lanes,
        show_machine_chip=show_machine_chip,
        tab_chip=tab_chip,
        clan_projects=visible_clan_projects,
        clan_wave_gutter=clan_wave_gutter,
        stranded_signature=getattr(stranded_view, "signature", ()),
        width=_effective_cause_chip_width(agent, width),
    )


def peek_cached_agent_option(
    cache: AgentRenderCache,
    agent: Agent,
    index: int,
    **kwargs: Any,
) -> tuple[Text, Text, str] | None:
    """Return the cached ``(left, suffix, option_id)`` without rendering.

    Takes the same keyword inputs as :func:`cached_format_agent_option`.
    A hit means the visible row is byte-identical to the cached triple,
    so the caller can skip re-rendering and ``replace_option_prompt``.
    """
    # Already folded into *derived*; the key site takes the rest.
    tribe_label = kwargs.pop("tribe_label", None)
    unread_agent_ids = kwargs.pop("unread_agent_ids", ())
    derived = _derive_agent_option_inputs(agent, tribe_label, unread_agent_ids)
    key = _agent_option_key_from_derived(agent, index, derived, **kwargs)
    return cache.get_agent(key)


def cached_format_agent_option(
    cache: AgentRenderCache,
    agent: Agent,
    index: int,
    *,
    is_selected: bool,
    fold_annotation: str = "",
    is_expanded: bool = False,
    is_marked: bool = False,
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
    clan_unknown_wait_count: int = 0,
    unread_agent_ids: Collection[tuple[AgentType, str, str | None]] = (),
    show_machine_chip: bool = False,
    tab_chip: tuple[str, str] | None = None,
    clan_wave_gutter: "ClanWaveGutter | None" = None,
    width: int = 0,
) -> tuple[Text, Text, str]:
    """Memoized wrapper for :func:`format_agent_option`.

    Reuses ``(left, suffix, option_id)`` from *cache* when every input
    matches a prior call. ``Text`` objects from Rich are immutable for
    our purposes (we don't mutate them after assemble); returning the
    cached object avoids rebuilding an O(rows) Text tree on each refresh.
    """
    derived = _derive_agent_option_inputs(agent, tribe_label, unread_agent_ids)
    effective_width = _effective_cause_chip_width(agent, width)
    key = _agent_option_key_from_derived(
        agent,
        index,
        derived,
        is_selected=is_selected,
        fold_annotation=fold_annotation,
        is_expanded=is_expanded,
        is_marked=is_marked,
        fold_restore_marked=fold_restore_marked,
        is_unread=is_unread,
        hint_char=hint_char,
        panel_tribe=panel_tribe,
        tribe_colors=tribe_colors,
        now=now,
        tier_styles=tier_styles,
        wait_deps_satisfied=wait_deps_satisfied,
        wait_dependency_counts=wait_dependency_counts,
        wait_target_views=wait_target_views,
        has_unresolvable_wait_target=has_unresolvable_wait_target,
        clan_unknown_wait_count=clan_unknown_wait_count,
        unread_agent_ids=unread_agent_ids,
        show_machine_chip=show_machine_chip,
        tab_chip=tab_chip,
        clan_wave_gutter=clan_wave_gutter,
        width=effective_width,
    )
    hit = cache.get_agent(key)
    if hit is not None:
        return hit
    (
        tribe_label,
        stranded_view,
        visible_clan_counts,
        clan_budget,
        visible_clan_projects,
        lanes,
    ) = derived
    parts = format_agent_option(
        agent,
        index,
        is_selected=is_selected,
        fold_annotation=fold_annotation,
        is_expanded=is_expanded,
        is_marked=is_marked,
        fold_restore_marked=fold_restore_marked,
        is_unread=is_unread,
        hint_char=hint_char,
        tribe_label=tribe_label,
        panel_tribe=panel_tribe,
        tribe_colors=tribe_colors,
        now=now,
        tier_styles=tier_styles,
        wait_deps_satisfied=wait_deps_satisfied,
        wait_dependency_counts=wait_dependency_counts,
        wait_target_views=wait_target_views,
        has_unresolvable_wait_target=has_unresolvable_wait_target,
        clan_counts=visible_clan_counts,
        clan_budget=clan_budget,
        clan_unknown_wait_count=clan_unknown_wait_count,
        unread_agent_ids=unread_agent_ids,
        turn_lanes=lanes,
        show_machine_chip=show_machine_chip,
        tab_chip=tab_chip,
        clan_projects=visible_clan_projects,
        clan_wave_gutter=clan_wave_gutter,
        stranded_view=stranded_view,
        width=effective_width,
    )
    cache.put_agent(key, parts)
    return parts
