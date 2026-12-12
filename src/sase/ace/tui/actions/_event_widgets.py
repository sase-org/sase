"""Widget message handlers for sase's TUI."""

from __future__ import annotations

from typing import Any

from textual import events

from .._app_watchers_footprint import note_scoped_key
from ..widgets import AgentList, BgCmdList, PatchList, TabBar
from .agents._display_helpers import (
    panel_widget_id_for_key,
    panel_widget_is_retiring,
)
from .agents._paint_log import record_agents_paint_frame
from .agents._panel_fold_intent import panel_is_collapsed
from ._event_base import EventHandlersBase


class EventWidgetHandlersMixin(EventHandlersBase):
    """Mixin providing list, tab, and resize message handlers."""

    _current_group_key: tuple[str, ...] | None
    _patch_list_content_width: int

    def on_descendant_focus(self, event: events.DescendantFocus) -> None:
        """Treat mouse focus on a collapsed AgentList as whole-panel focus."""
        if self.current_tab != "agents":
            return
        from ..widgets import AgentList

        widget = event.widget
        if not isinstance(widget, AgentList):
            return
        wid = widget.id
        panel_group = getattr(self, "_panel_group", None)
        if panel_group is None:
            return
        panel_keys = panel_group.panel_keys
        panel_idx = next(
            (
                idx
                for idx, key in enumerate(panel_keys)
                if panel_widget_id_for_key(key) == wid
            ),
            None,
        )
        if panel_idx is None:
            return
        panel_key = panel_keys[panel_idx]
        if (
            not panel_is_collapsed(self, panel_key)
            or panel_idx == panel_group.focused_idx
        ):
            return
        guard = getattr(self, "_guard_agent_navigation_for_artifact_file_viewer", None)
        if callable(guard) and guard():
            return
        cancel_member_jump = getattr(self, "_cancel_member_jump_pending", None)
        if callable(cancel_member_jump):
            cancel_member_jump(refresh_footer=False)

        old_focused_idx = panel_group.focused_idx
        old_idx = self.current_idx
        old_group_key = self._current_group_key
        old_agent = (
            self._agents[old_idx]
            if old_group_key is None and 0 <= old_idx < len(self._agents)
            else None
        )
        panel_group.focused_idx = panel_idx
        self._current_group_key = None
        self.current_attempt_number = None  # type: ignore[attr-defined]
        slot = self._agent_panel_index().slice_for(panel_key)  # type: ignore[attr-defined]
        if slot.global_indices:
            self.current_idx = slot.global_indices[0]
        if old_agent is not None:
            arm_manual = getattr(self, "_arm_manual_unread_after_departure", None)
            if callable(arm_manual):
                arm_manual(old_agent)
        refresh_panel = getattr(self, "_refresh_focused_agent_panel", None)
        if callable(refresh_panel):
            refresh_panel(old_focused_idx=old_focused_idx)
        refresh_detail = getattr(self, "_refresh_agent_focus_detail", None)
        if callable(refresh_detail):
            refresh_detail()

    def on_patch_list_selection_changed(
        self, event: PatchList.SelectionChanged
    ) -> None:
        """Handle selection change in the Patch list widget."""
        patches = getattr(self, "patches", [])
        if self.current_tab in {
            "artifacts",
            "patches",
            "changespecs",  # legacy compatibility alias
        } and 0 <= event.index < len(patches):
            # Push to history when clicking on a different Patch
            if event.index != self.current_idx:
                self._push_patch_to_history()  # type: ignore[attr-defined]
            self.current_idx = event.index

    def on_change_spec_list_selection_changed(  # legacy compatibility event alias
        self, event: PatchList.SelectionChanged
    ) -> None:
        self.on_patch_list_selection_changed(event)

    def on_agent_list_selection_changed(
        self, event: AgentList.SelectionChanged
    ) -> None:
        """Handle selection change in the Agent list widget.

        Each AgentList instance is a tag-bucket panel; ``event.index`` is
        local to that panel, so we translate it back to a global agent
        index using the panel's filtered slice.
        """
        if self.current_tab != "agents":
            return

        from ..widgets import AgentList

        widget = event.control
        if not isinstance(widget, AgentList):
            return
        wid = widget.id
        panel_keys = self._panel_group.panel_keys  # type: ignore[attr-defined]
        panel_idx = next(
            (
                idx
                for idx, key in enumerate(panel_keys)
                if panel_widget_id_for_key(key) == wid
            ),
            None,
        )
        if panel_idx is None:
            return
        panel_key = panel_keys[panel_idx]

        slot = self._agent_panel_index().slice_for(panel_key)  # type: ignore[attr-defined]
        global_indices = slot.global_indices
        panel_agents = slot.agents

        if event.group_key is not None:
            # Banner row click — anchor focus on the first agent in the
            # banner's group (already mapped to a local index when
            # AgentList resolved the row).
            if not (0 <= event.index < len(panel_agents)):
                return
            target_global = global_indices[event.index]
        else:
            if not (0 <= event.index < len(panel_agents)):
                return
            target_global = global_indices[event.index]

        if (
            panel_idx != self._panel_group.focused_idx  # type: ignore[attr-defined]
            or target_global != self.current_idx
            or event.group_key != getattr(self, "_current_group_key", None)
            or event.attempt_number != self.current_attempt_number
        ):
            cancel_member_jump = getattr(self, "_cancel_member_jump_pending", None)
            if callable(cancel_member_jump):
                cancel_member_jump(refresh_footer=False)
            guard = getattr(
                self, "_guard_agent_navigation_for_artifact_file_viewer", None
            )
            if callable(guard) and guard():
                return

        # Switching panel via mouse click moves panel focus too.
        if panel_idx != self._panel_group.focused_idx:  # type: ignore[attr-defined]
            self._panel_group.focused_idx = panel_idx  # type: ignore[attr-defined]
        # A row click always descends from explicit whole-panel focus.
        self._expanded_panel_focus = False

        old_idx = self.current_idx
        old_group_key = getattr(self, "_current_group_key", None)
        if (
            old_group_key is None
            and 0 <= old_idx < len(self._agents)
            and (target_global != old_idx or event.group_key is not None)
        ):
            old_agent = self._agents[old_idx]
            arm_manual = getattr(self, "_arm_manual_unread_after_departure", None)
            if callable(arm_manual):
                arm_manual(old_agent)
            else:
                manual_ids = getattr(self, "_manual_unread_agent_ids", None)
                if manual_ids is not None:
                    manual_ids.discard(old_agent.identity)

        # Updating current_idx clears _current_attempt_number (setter
        # in AceApp). Set the attempt number after so attempt-child
        # selections land on the pinned view.
        if target_global == self.current_idx:
            self.current_attempt_number = event.attempt_number  # type: ignore[attr-defined]
        else:
            self.current_idx = target_global
            self.current_attempt_number = event.attempt_number  # type: ignore[attr-defined]
        # A banner row carries a ``group_key`` so banner-aware actions
        # can target the group; selecting an agent row clears it.
        self._current_group_key = event.group_key  # type: ignore[attr-defined]
        remember = getattr(self, "_remember_focused_panel_selection", None)
        if callable(remember):
            remember(
                ("banner", event.group_key)
                if event.group_key is not None
                else ("agent", target_global)
            )

        if event.group_key is None and 0 <= target_global < len(self._agents):
            target_agent = self._agents[target_global]
            ack_unread = getattr(self, "_acknowledge_agent_unread", None)
            if callable(ack_unread):
                ack_unread(target_agent)
                return
            manual_ids = getattr(self, "_manual_unread_agent_ids", None)
            if isinstance(manual_ids, set) and target_agent.identity in manual_ids:
                return
            unread_ids = getattr(self, "_unread_completed_agent_ids", None)
            if unread_ids is not None and target_agent.identity in unread_ids:
                unread_ids.discard(target_agent.identity)
                from sase.ace.tui.actions.agents._unread_set_generation import (
                    bump_unread_set_generation,
                )

                bump_unread_set_generation(self, removed={target_agent.identity})
                patched = False
                patch_row = getattr(self, "_try_patch_agent_row", None)
                if callable(patch_row):
                    patched = bool(patch_row(target_agent))
                if not patched:
                    refresh = getattr(self, "_refresh_agents_display", None)
                    if callable(refresh):
                        refresh(list_changed=True, defer_detail=True)

    def on_panel_tab_strip_tab_clicked(self, event: Any) -> None:
        """Handle clicks on the Agents-tab minimal tab strip.

        Other ``PanelTabStrip`` owners (help, config hub, statistics,
        plugins) live on modal screens and handle their own clicks, so
        modal-screen messages and unknown tab ids are ignored here.
        """
        try:
            from textual.screen import ModalScreen

            if isinstance(getattr(self, "screen", None), ModalScreen):
                return
        except Exception:
            pass
        if getattr(self, "current_tab", None) != "agents":
            return
        try:
            from ..widgets.panel_tab_strip import PanelTabStrip

            strip = self.query_one("#agents-tab-strip", PanelTabStrip)  # type: ignore[attr-defined]
        except Exception:
            return
        del strip
        handler = getattr(self, "_on_agents_tab_strip_clicked", None)
        if not callable(handler):
            return
        try:
            handler(event.tab_id)
        except Exception:
            return

    def on_agent_tab_strip_picker_requested(self, event: Any) -> None:
        """Open the tab picker from an overflow chip.

        Other ``PanelTabStrip`` owners (help, config hub, statistics,
        plugins) live on modal screens and handle their own clicks, so
        modal-screen messages are ignored here, mirroring the tab-click
        handler above.
        """
        try:
            from textual.screen import ModalScreen

            if isinstance(getattr(self, "screen", None), ModalScreen):
                return
        except Exception:
            pass
        if getattr(self, "current_tab", None) != "agents":
            return
        open_picker = getattr(self, "_open_agents_tab_picker", None)
        if not callable(open_picker):
            return
        try:
            opened = open_picker()
        except Exception:
            return
        if opened:
            note_scoped_key(self, "pick_agents_tab")

    def on_tab_bar_tab_clicked(self, event: TabBar.TabClicked) -> None:
        """Handle tab clicks from the tab bar."""
        if event.tab != self.current_tab:
            # Save current position before switching
            self._save_current_tab_position()  # type: ignore[attr-defined]
            # Set appropriate index for target tab
            if event.tab == "artifacts":
                self.current_idx = self._get_clamped_patches_idx()  # type: ignore[attr-defined]
            elif event.tab == "agents":
                self.current_idx = self._get_clamped_agents_idx()  # type: ignore[attr-defined]
            else:  # axe
                self.current_idx = self._get_clamped_axe_idx()  # type: ignore[attr-defined]
            self.current_tab = event.tab  # type: ignore[assignment]

    def on_patch_list_width_changed(self, event: PatchList.WidthChanged) -> None:
        """Handle width change from the list widget."""
        self._patch_list_content_width = event.width
        self._apply_patch_list_width()

    def _apply_patch_list_width(self) -> None:
        """Clamp the content-sized Patch list to the shared split mode."""
        from textual.css.query import NoMatches

        from .._app_layout import MAX_LIST_WIDTH, MIN_LIST_WIDTH
        from ..artifacts_split import artifacts_split_left_cap
        from ..widgets import ArtifactsView

        try:
            list_container = self.query_one("#list-container")  # type: ignore[attr-defined]
        except NoMatches:
            return
        available_width = 0
        try:
            artifacts_view = self.query_one(  # type: ignore[attr-defined]
                "#artifacts-view", ArtifactsView
            )
            available_width = int(artifacts_view.size.width)
        except Exception:
            pass
        if available_width <= 0:
            available_width = int(getattr(getattr(self, "size", None), "width", 0) or 0)
        width = artifacts_split_left_cap(
            getattr(self, "artifacts_split_mode", "even"),
            available_width,
            minimum=MIN_LIST_WIDTH,
            maximum=MAX_LIST_WIDTH,
        )
        width = min(width, max(MIN_LIST_WIDTH, self._patch_list_content_width))
        list_container.styles.width = width

    def on_agent_list_width_changed(self, event: AgentList.WidthChanged) -> None:
        """Handle an out-of-band width change from the agent list widget.

        Agents-tab refreshes settle the column themselves in the frame that
        changed the rows (``_settle_agent_list_container_width``); this covers
        title-only updates and any other request made outside a refresh. The
        mounted panels' current requests decide the width, so the message's own
        width (possibly stale by now) only matters before any panel has asked.
        """
        from textual.css.query import NoMatches

        from .._app_layout import agent_list_column_width

        try:
            agent_list_container = self.query_one("#agent-list-container")  # type: ignore[attr-defined]
        except NoMatches:
            return
        agent_lists = self.query("#agent-list-container AgentList").results(  # type: ignore[attr-defined]
            AgentList
        )
        width = agent_list_column_width(
            [
                getattr(widget, "_requested_width", 0)
                for widget in agent_lists
                if not panel_widget_is_retiring(widget)
            ],
            fallback=event.width,
        )
        previous_width = agent_list_container.styles.width
        agent_list_container.styles.width = width
        if agent_list_container.styles.width != previous_width:
            record_agents_paint_frame(self, kind="container_width")

    def on_resize(self, _event: events.Resize) -> None:
        """Re-apply per-panel heights when geometry changes.

        Layout cycling and terminal resizes change the agent-list
        container's available height; the panel-sizing decision is
        height-dependent, so recompute without rebuilding options.
        """
        self._apply_patch_list_width()
        reapply_axe = getattr(self, "_reapply_axe_panel_heights", None)
        if callable(reapply_axe):
            reapply_axe()
        if not hasattr(self, "_panel_group"):
            return
        reapply = getattr(self, "_reapply_panel_heights", None)
        if reapply is not None:
            reapply()

    def on_bg_cmd_list_selection_changed(
        self, event: BgCmdList.SelectionChanged
    ) -> None:
        """Handle selection change in either Services panel widget."""
        if self.current_tab != "services":
            return
        panel_key = getattr(event, "panel_key", "service_procs")
        panel_index = getattr(self, "_axe_panel_index", None)
        if panel_index is None:
            self.current_idx = event.index
            return
        try:
            panel_slice = panel_index.slice_for(panel_key)
            self.current_idx = panel_slice.global_indices[event.index]
        except (IndexError, KeyError, AttributeError):
            return

    def on_bg_cmd_list_width_changed(self, event: BgCmdList.WidthChanged) -> None:
        """Resize the AXE sidebar to fit the widest Services panel.

        Services refreshes settle the sidebar themselves in the frame that
        painted the rows (``_settle_axe_sidebar_width``); this covers
        title-only updates and any other request made outside a refresh.
        Both panels' current requests decide the width, so the message's
        own width (possibly stale by now) only matters before any panel
        has asked.
        """
        from textual.css.query import NoMatches

        from .._app_layout import services_sidebar_width

        try:
            container = self.query_one("#bgcmd-list-container")  # type: ignore[attr-defined]
        except NoMatches:
            return
        try:
            panels = self.query("#bgcmd-list-container BgCmdList").results(  # type: ignore[attr-defined]
                BgCmdList
            )
            requested = [int(getattr(w, "_requested_width", 0)) for w in panels]
        except Exception:
            requested = []
        if not any(width > 0 for width in requested):
            requested = [event.width]
        terminal_width = getattr(getattr(self, "size", None), "width", 0) or 0
        container.styles.width = services_sidebar_width(
            requested, terminal_width=terminal_width
        )
