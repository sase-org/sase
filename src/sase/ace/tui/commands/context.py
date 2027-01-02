"""Live :class:`CommandContext` extraction from a running :class:`AceApp`.

This is the Phase 3 adapter that turns the app's stateful selection
into the small immutable bag of state that
:func:`is_command_available` reads. It keeps the predicate module
free of any reference to the live app object.

The extractor is intentionally defensive:

- Missing/uninitialized state (e.g. ``_axe_items`` empty during
  startup) yields conservative defaults rather than raising.
- Helper widgets that do not exist yet in the current tab (e.g. the
  agent detail panel before agents have been loaded) are looked up
  inside ``try``/``except`` so the palette can still open during
  early lifecycle windows.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from sase.ace.tui.models.agent_status import (
    is_stopped_agent,
    is_unread_completed_status,
)
from sase.ace.tui.models.agent_nodes import is_agents_tab_agent_node
from sase.ace.tui.commands.types import CommandContext, CommandTab
from sase.ace.tui.widgets.bgcmd_list import BgCmdItem, ChopItem

if TYPE_CHECKING:
    from sase.ace.tui.app import AceApp


def _safe_index(items: list[Any], idx: int) -> Any | None:
    if 0 <= idx < len(items):
        return items[idx]
    return None


def _normalize_tab(tab: object) -> CommandTab:
    if tab in {
        "patches",
        "changespecs",  # legacy compatibility alias
    }:
        return "artifacts"
    if tab == "axe":  # legacy compatibility alias
        return "services"
    if tab in {"artifacts", "agents", "services"}:
        return tab  # type: ignore[return-value]
    return "artifacts"


def _selected_patch(app: AceApp):  # type: ignore[no-untyped-def]
    patches = getattr(
        app,
        "patches",
        getattr(app, "changespecs", []),  # legacy compatibility alias
    )
    return _safe_index(patches, app.current_idx)


def _selected_agent(app: AceApp):  # type: ignore[no-untyped-def]
    archive_state = getattr(app, "_agents_archive_view", None)
    if (
        getattr(app, "current_tab", None) == "agents"
        and getattr(archive_state, "active_view", None) == "archive"
    ):
        from sase.ace.tui.actions.agents._archive_actions import archive_read_target

        return archive_read_target(app)
    resolver = getattr(app, "_get_selected_agent", None)
    if callable(resolver):
        try:
            return resolver()
        except Exception:
            return None
    agents = getattr(app, "_agents", [])
    return _safe_index(agents, app.current_idx)


def _focused_panel_state(app: AceApp) -> tuple[bool, bool, str | None]:
    """Return ``(focused, collapsed, key)`` for whole-panel selection."""
    resolver = getattr(app, "_resolve_focused_panel", None)
    if callable(resolver):
        try:
            focus = resolver()
            if focus is not None:
                return (
                    True,
                    bool(getattr(focus, "collapsed", False)),
                    getattr(focus, "panel_key", None),
                )
        except Exception:
            return (False, False, None)
    resolver = getattr(app, "_resolve_focused_collapsed_panel", None)
    if not callable(resolver):
        return (False, False, None)
    try:
        focus = resolver()
        focused = focus is not None
        return (focused, focused, getattr(focus, "panel_key", None))
    except Exception:
        return (False, False, None)


def _split_panel_count(app: AceApp) -> int:
    """Return the live split-layout panel count, or ``0`` when merged."""
    if getattr(app, "_agent_panels_grouped", False):
        return 0
    panel_group = getattr(app, "_panel_group", None)
    if panel_group is None:
        return 0
    return len(panel_group.panel_keys)


def _selected_axe_item(app: AceApp):  # type: ignore[no-untyped-def]
    items = getattr(app, "_axe_items", [])
    return _safe_index(items, app.current_idx)


def _can_jump_to_patch(app: AceApp, agent) -> bool:  # type: ignore[no-untyped-def]
    if agent is None:
        return False
    resolver = getattr(app, "_resolve_agent_cl_name", None)
    if resolver is None:
        return False
    try:
        return resolver(agent) is not None
    except Exception:
        return False


def _can_add_bead_note(app: AceApp) -> bool:  # type: ignore[no-untyped-def]
    from sase.ace.tui.actions.agents._bead_note import can_add_bead_note

    try:
        return can_add_bead_note(app)
    except Exception:
        return False


def _can_view_bead(app: AceApp) -> bool:  # type: ignore[no-untyped-def]
    from sase.ace.tui.actions.agents._view_bead import can_view_bead

    try:
        return can_view_bead(app)
    except Exception:
        return False


def _agent_enter_available(app: AceApp, agent) -> bool:  # type: ignore[no-untyped-def]
    """Return whether Enter has at least one target for *agent*.

    In-memory resolver only (safe for palette context paths). A focused
    group banner is a silent no-op, so it reports unavailable.
    """
    if agent is None:
        return False
    if getattr(app, "_current_group_key", None) is not None:
        return False
    resolver = getattr(app, "_agent_enter_resolution", None)
    if not callable(resolver):
        return False
    try:
        resolution = resolver(agent)
    except Exception:
        return False
    try:
        return bool(resolution.targets)
    except Exception:
        return False


def _file_panel_visible(app: AceApp) -> bool:  # type: ignore[no-untyped-def]
    if app.current_tab != "agents":
        return False
    try:
        from sase.ace.tui.widgets import AgentDetail

        panel = app.query_one("#agent-detail-panel", AgentDetail)
        return bool(panel.is_file_visible())
    except Exception:
        return False


def _has_agent_artifacts(app: AceApp, agent) -> bool:  # type: ignore[no-untyped-def]
    if app.current_tab != "agents":
        return False
    try:
        lister = getattr(app, "_list_selected_artifact_files", None)
        return (
            bool(lister(agent)) if lister is not None and agent is not None else False
        )
    except Exception:
        return False


def _header_toggle_available(app: AceApp) -> bool:  # type: ignore[no-untyped-def]
    if app.current_tab != "agents":
        return False
    try:
        from sase.ace.tui.widgets import AgentDetail

        panel = app.query_one("#agent-detail-panel", AgentDetail)
    except Exception:
        return False
    try:
        return bool(panel.header_toggle_available())
    except Exception:
        return False


def _jump_panel_toggle_available(app: AceApp) -> bool:  # type: ignore[no-untyped-def]
    if app.current_tab != "agents":
        return False
    try:
        from sase.ace.tui.widgets import AgentDetail

        panel = app.query_one("#agent-detail-panel", AgentDetail)
    except Exception:
        return False
    available = getattr(panel, "jump_panel_toggle_available", None)
    if not callable(available):
        return False
    try:
        return bool(available())
    except Exception:
        return False


def _card_blocks_navigable(app: AceApp) -> bool:  # type: ignore[no-untyped-def]
    if app.current_tab != "agents":
        return False
    try:
        from sase.ace.tui.widgets import AgentDetail

        detail = app.query_one("#agent-detail-panel", AgentDetail)
        panel = detail.deck_area.focused_panel()  # type: ignore[attr-defined]
        return bool(panel.card_blocks_navigable)
    except Exception:
        return False


def _agent_tab_strip_visible(app: AceApp) -> bool:  # type: ignore[no-untyped-def]
    """Return whether the Agents-tab minimal tab strip is visible."""
    if app.current_tab != "agents":
        return False
    try:
        from sase.ace.tui.actions.agents._agent_tabs import strip_visible_for_owner
    except Exception:
        return False
    try:
        return bool(strip_visible_for_owner(app))
    except Exception:
        return False


def _deck_view_state(app: AceApp) -> tuple[str | None, str | None, bool]:  # type: ignore[no-untyped-def]
    """Return ``(deck, policy, cycle_available)`` for deck-view commands.

    ``deck``/``policy`` are the focused panel's ``DeckId``/``DeckView``
    values, or ``None`` when the focused deck is empty or a Main partial
    document is shown (direct commands hide there). Explicit Main/Files
    dispatch only; Tools, FINAL, and anything else surface their real
    deck value so availability stays fail-closed.
    """
    if app.current_tab != "agents":
        return (None, None, False)
    try:
        from sase.ace.tui.widgets import AgentDetail
        from sase.ace.tui.widgets.decks.model import DeckId

        detail = app.query_one("#agent-detail-panel", AgentDetail)
        panel = detail.deck_area.focused_panel()  # type: ignore[attr-defined]
        deck = panel.deck
        try:
            cycle_available = bool(panel.deck_view_cycle_available)
        except Exception:
            cycle_available = False
        if deck is DeckId.MAIN:
            try:
                document = panel._main_document
            except Exception:
                return (None, None, cycle_available)
            try:
                if bool(document.partial) or not document.cards:
                    return (None, None, cycle_available)
            except Exception:
                return (None, None, cycle_available)
            try:
                policy = panel.view_policy(deck)
            except Exception:
                return ("main", None, cycle_available)
            return ("main", policy.value, cycle_available)
        if deck is DeckId.FILES:
            try:
                if bool(panel._deck_is_empty(deck)):
                    return (None, None, cycle_available)
            except Exception:
                return (None, None, cycle_available)
            try:
                policy = panel.view_policy(deck)
            except Exception:
                return ("files", None, cycle_available)
            return ("files", policy.value, cycle_available)
        try:
            deck_value = deck.value
        except Exception:
            deck_value = None
        return (deck_value, None, False)
    except Exception:
        return (None, None, False)


def _completed_agent_count(app: AceApp) -> int:  # type: ignore[no-untyped-def]
    agents = getattr(app, "_agents", [])
    return sum(1 for a in agents if is_unread_completed_status(a.status))


def _stopped_agent_count(app: AceApp) -> int:  # type: ignore[no-untyped-def]
    agents = getattr(app, "_agents", [])
    return sum(1 for a in agents if is_stopped_agent(a))


def _stranded_agent_count(app: AceApp) -> int:  # type: ignore[no-untyped-def]
    from sase.ace.tui.models.agent_stranded import stranded_leaf_verdict

    agents = getattr(app, "_agents", [])
    return sum(
        1
        for agent in agents
        if not getattr(agent, "is_clan_container", False)
        and stranded_leaf_verdict(agent) is not None
    )


def _continuable_pause_count(app: AceApp) -> int:  # type: ignore[no-untyped-def]
    from sase.ace.tui.actions.event_refresh._reboot import continuable_pauses

    return continuable_pauses(app)


def _unread_completed_agent_count(app: AceApp) -> int:  # type: ignore[no-untyped-def]
    agents = getattr(app, "_agents", [])
    unread_ids: set[object] = getattr(app, "_unread_completed_agent_ids", set())
    return sum(
        1
        for a in agents
        if is_unread_completed_status(a.status)
        and is_agents_tab_agent_node(a)
        and getattr(a, "identity", None) in unread_ids
    )


def _agents_mark_count(app: AceApp) -> int:  # type: ignore[no-untyped-def]
    return len(getattr(app, "_marked_agents", set()))


def _selected_node_tool_run_state(app: AceApp, agent) -> tuple[bool, bool]:  # type: ignore[no-untyped-def]
    """Return ``(has_runs, has_live)`` for the selected Agents node.

    Best-effort: anything unreadable (no snapshot, no cached summary)
    reads as no runs. Only in-memory state is touched — no stat, no
    SQLite open, no log read.
    """
    if agent is None or getattr(agent, "fleet_origin_alias", None):
        return (False, False)
    try:
        from sase.ace.tui.tool_runs import summaries
        from sase.ace.tui.tool_runs.snapshot import get_snapshot

        selector = summaries.selector_for_agent(agent)
    except Exception:
        return (False, False)
    if selector is None:
        return (False, False)
    has_live = False
    try:
        snapshot = get_snapshot()
        live = summaries.node_live_runs(
            snapshot.runs if snapshot is not None else (), selector
        )
        has_live = bool(live)
    except Exception:
        has_live = False
    if has_live:
        return (True, True)
    try:
        cached = summaries.cached_node_summary_for_selector(selector)
    except Exception:
        return (False, False)
    if cached is None:
        return (False, False)
    try:
        total = int(getattr(cached, "total_runs", 0) or 0)
    except Exception:
        total = 0
    return (total > 0, False)


def _has_live_launch_record(app: AceApp) -> bool:  # type: ignore[no-untyped-def]
    from sase.ace.tui.actions.agent_workflow._launch_records import (
        latest_live_launch_record,
    )

    return latest_live_launch_record(app) is not None


def _runner_count(app: AceApp) -> int:  # type: ignore[no-untyped-def]
    slots = getattr(app, "_bgcmd_slots", [])
    return len(slots)


def _selected_axe_slot_states(app: AceApp, item) -> tuple[bool, bool]:  # type: ignore[no-untyped-def]
    """Return ``(is_done, is_running)`` for a selected bgcmd slot.

    ``(False, False)`` for non-bgcmd rows or when the slot has no
    info.
    """
    if not isinstance(item, BgCmdItem):
        return (False, False)
    slot = item.slot
    slots: list[tuple[int, object]] = getattr(app, "_bgcmd_slots", [])
    info = None
    for s, slot_info in slots:
        if s == slot:
            info = slot_info
            break
    if info is None:
        return (False, False)
    running = bool(getattr(info, "running", False))
    # "Done" = there is a slot record but the command is no longer
    # running (i.e. it finished).
    return (not running, running)


def _selected_axe_chop_run_total(app: AceApp, item) -> int:  # type: ignore[no-untyped-def]
    if not isinstance(item, ChopItem):
        return 0
    snapshots = getattr(app, "_axe_chop_snapshots", {})
    snap = snapshots.get((item.lumberjack_name, item.chop_name))
    if snap is None:
        return 0
    return len(getattr(snap, "runs", []) or [])


def _selected_axe_chop_state(app: AceApp, item) -> tuple[bool, bool]:  # type: ignore[no-untyped-def]
    """Return cached ``(enabled, running)`` state for a selected chop."""
    if not isinstance(item, ChopItem):
        return (False, False)
    snapshots = getattr(app, "_axe_chop_snapshots", {})
    snap = snapshots.get((item.lumberjack_name, item.chop_name))
    if snap is None:
        return (True, False)
    runs = getattr(snap, "runs", []) or []
    running = bool(
        runs and getattr(runs[0].entry, "status", None) in {"running", "launched"}
    )
    return (bool(getattr(snap, "enabled", True)), running)


def extract_command_context(app: AceApp) -> CommandContext:  # type: ignore[no-untyped-def]
    """Build a :class:`CommandContext` snapshot from the live ``AceApp``.

    Phase 3 of the command palette plan. This is the single adapter
    between the running app and the pure availability predicates so
    the predicates do not have to import ``AceApp``.
    """
    tab = _normalize_tab(app.current_tab)

    cs = _selected_patch(app) if tab == "artifacts" else None
    agent = _selected_agent(app) if tab == "agents" else None
    axe_item = _selected_axe_item(app) if tab == "services" else None

    if tab == "agents":
        mark_count = _agents_mark_count(app)
    elif tab == "artifacts":
        pane_key = getattr(app, "current_artifacts_pane_key", "patches")
        marks = getattr(app, "_artifacts_marked_targets", {}) or {}
        mark_count = len(marks.get(pane_key, set()))
    else:
        mark_count = len(getattr(app, "marked_indices", set()) or set())

    completed = _completed_agent_count(app) if tab == "agents" else 0
    stopped = _stopped_agent_count(app) if tab == "agents" else 0
    stranded = _stranded_agent_count(app) if tab == "agents" else 0
    unread_completed = _unread_completed_agent_count(app) if tab == "agents" else 0
    can_jump = _can_jump_to_patch(app, agent) if tab == "agents" else False
    enter_available = _agent_enter_available(app, agent) if tab == "agents" else False
    attempt_pinned = (
        app.current_attempt_number is not None if tab == "agents" else False
    )
    panel_focused, panel_collapsed, focused_panel_key = (
        _focused_panel_state(app) if tab == "agents" else (False, False, None)
    )
    split_panel_count = _split_panel_count(app) if tab == "agents" else 0
    group_focused = (
        getattr(app, "_current_group_key", None) is not None
        if tab == "agents"
        else False
    )
    file_panel = _file_panel_visible(app)
    has_artifact_files = _has_agent_artifacts(app, agent)
    metadata_search = getattr(app, "_agent_metadata_search", None)
    metadata_search_active = bool(getattr(metadata_search, "is_active", False))
    fleet_available = getattr(app, "_fleet_mode_available", None)
    selected_remote = bool(
        tab == "agents"
        and agent is not None
        and getattr(agent, "fleet_origin_alias", None)
    )
    link_edges_present: bool | None = None
    try:
        available = getattr(app, "link_follow_available_for_selection", None)
        if callable(available):
            link_edges_present = bool(available())
        else:
            link_edges_present = bool(app.link_edges_for_selection())
    except Exception:
        link_edges_present = None

    if tab == "services":
        done, running = _selected_axe_slot_states(app, axe_item)
        chop_run_total = _selected_axe_chop_run_total(app, axe_item)
        chop_enabled, chop_running = _selected_axe_chop_state(app, axe_item)
    else:
        done, running = (False, False)
        chop_run_total = 0
        chop_enabled, chop_running = (False, False)

    try:
        from sase.ace.tui.widgets import AgentDetail as _AgentDetail
        from sase.ace.tui.widgets.decks.model import DeckLayout as _DeckLayout

        _detail = app.query_one("#agent-detail-panel", _AgentDetail)
        deck_split = _detail.deck_layout is not _DeckLayout.SINGLE  # type: ignore[attr-defined]
    except Exception:
        deck_split = False
    deck_view_deck, deck_view_policy, deck_view_cycle = _deck_view_state(app)
    node_has_runs, node_has_live = (
        _selected_node_tool_run_state(app, agent) if tab == "agents" else (False, False)
    )
    return CommandContext(
        tab=tab,
        artifacts_subtab=getattr(app, "current_artifacts_pane_key", "patches"),
        agents_archive_active=(
            getattr(getattr(app, "_agents_archive_view", None), "active_view", None)
            == "archive"
        ),
        patch=cs,
        agent=agent,
        axe_item=axe_item,
        mark_count=mark_count,
        completed_agent_count=completed,
        stopped_agent_count=stopped,
        stranded_agent_count=stranded,
        continuable_pause_count=_continuable_pause_count(app),
        unread_completed_agent_count=unread_completed,
        has_live_launch_record=_has_live_launch_record(app),
        runner_count=_runner_count(app),
        can_jump_to_patch=can_jump,
        agent_enter_available=enter_available,
        attempt_pinned=attempt_pinned,
        header_toggle_available=_header_toggle_available(app),
        jump_panel_toggle_available=_jump_panel_toggle_available(app),
        panel_focused=panel_focused,
        panel_collapsed=panel_collapsed,
        focused_panel_key=focused_panel_key,
        split_panel_count=split_panel_count,
        collapsed_panel_focused=panel_focused and panel_collapsed,
        group_focused=group_focused,
        file_panel_visible=file_panel,
        has_artifact_files=has_artifact_files,
        agents_metadata_search_active=metadata_search_active,
        agent_deck_split=deck_split,
        card_blocks_navigable=_card_blocks_navigable(app),
        deck_view_deck=deck_view_deck,
        deck_view_policy=deck_view_policy,
        deck_view_cycle_available=deck_view_cycle,
        fleet_enabled=bool(fleet_available()) if callable(fleet_available) else False,
        selected_agent_remote=selected_remote,
        can_add_bead_note=_can_add_bead_note(app),
        can_view_bead=_can_view_bead(app),
        selected_node_has_tool_runs=node_has_runs,
        selected_node_has_live_tool_run=node_has_live,
        agent_tab_strip_visible=_agent_tab_strip_visible(app),
        link_edges_present=link_edges_present,
        axe_running=bool(getattr(app, "axe_running", False)),
        selected_axe_slot_done=done and isinstance(axe_item, BgCmdItem),
        selected_axe_slot_running=running and isinstance(axe_item, BgCmdItem),
        selected_axe_chop_run_total=chop_run_total,
        selected_axe_chop_enabled=chop_enabled,
        selected_axe_chop_running=chop_running,
        artifacts_snapshot=getattr(app, "artifacts_descriptor_snapshot", None),
    )


__all__ = ["extract_command_context"]
