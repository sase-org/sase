"""Agent detail-panel rendering helpers."""

from __future__ import annotations

from typing import TYPE_CHECKING

from ...widgets.prompt_panel_messages import (
    AgentDetailHeaderEnriched,
    ClanSectionSnapshotLoaded,
    TribeSectionSnapshotLoaded,
)
from ._display_helpers import (
    agents_inbox_detail_allowed,
    schedule_owned_inbox_detail_update,
)
from ._display_detail_render_base import AgentDetailRenderBase

if TYPE_CHECKING:
    from ...models import Agent
    from ...widgets import AgentDetail, KeybindingFooter


class AgentDetailEnrichmentEventsMixin(AgentDetailRenderBase):
    """Handle agent detail enrichment events and coalesced repaints."""

    def on_agent_detail_header_enriched(
        self,
        message: AgentDetailHeaderEnriched,
    ) -> None:
        """Repaint an enriched header without clobbering active view hints.

        Detail-header enrichment now publishes once per resolved lane batch
        (bead sase-l6.4) rather than once at the very end, so this handler
        can fire several times for one selection. The non-hint branch
        routes the repaint through the shared detail debouncer -- the same
        mechanism ``on_clan_section_snapshot_loaded`` already uses below --
        so a burst of batch publishes collapses to one paint instead of
        rebuilding the document per batch. The hint-mode branch stays
        immediate (hint numbering must never lag what is on screen) but
        gains a second escape hatch: even with a typed hint value, a
        publish that finished the *last* lane is still allowed through, so
        a hint session started mid-stream is not stuck on a partial
        document until the user clears the input.
        """
        from textual.css.query import NoMatches
        from textual.widgets import Input

        from ...widgets import AgentDetail

        if self._focused_tribe_panel_context() is not None:
            return
        if not agents_inbox_detail_allowed(self):
            return
        current_agent = self._get_selected_agent()  # type: ignore[attr-defined]
        if current_agent is None or current_agent.identity != message.agent_identity:
            return

        try:
            agent_detail = self.query_one("#agent-detail-panel", AgentDetail)  # type: ignore[attr-defined]
        except (NoMatches, KeyError, LookupError):
            return

        if self._should_render_agent_detail_with_hints():
            try:
                hint_input = self.query_one("#hint-input", Input)  # type: ignore[attr-defined]
            except (NoMatches, KeyError, LookupError):
                hint_input = None
            hint_empty = hint_input is None or not hint_input.value
            if hint_empty or agent_detail.detail_header_summary_complete(current_agent):
                self._render_agent_detail_with_hints(agent_detail, current_agent)
        elif not message.content_changed:
            message.stop()
            return
        elif message.fast_lane and not self._is_navigating_for_fast_lane():
            self._schedule_fast_lane_detail_repaint()
        else:
            schedule_owned_inbox_detail_update(self)
        message.stop()

    def _is_navigating_for_fast_lane(self) -> bool:
        """Return whether a navigation burst should keep the debounced path."""
        nav_gate = getattr(self, "_nav_gate", None)
        is_navigating = getattr(nav_gate, "is_navigating", None)
        if not callable(is_navigating):
            return False
        try:
            return bool(is_navigating())
        except Exception:
            return False

    def _schedule_fast_lane_detail_repaint(self) -> None:
        """Repaint Fast-Lane arrivals on the next UI turn, coalesced.

        A burst of Fast-Lane publishes collapses to one direct
        ``_apply_agent_detail_update`` instead of paying a second 150 ms
        ``DetailPanelDebouncer`` wait per arrival; Slow-Lane arrivals keep
        the debounced coalescing path.
        """
        if getattr(self, "_fast_lane_repaint_scheduled", False):
            return
        self._fast_lane_repaint_scheduled = True  # type: ignore[attr-defined]
        call_after_refresh = getattr(self, "call_after_refresh", None)
        if not callable(call_after_refresh):
            self._fast_lane_repaint_scheduled = False  # type: ignore[attr-defined]
            schedule_owned_inbox_detail_update(self)
            return
        call_after_refresh(self._apply_fast_lane_detail_repaint)

    def _apply_fast_lane_detail_repaint(self) -> None:
        """Apply one coalesced Fast-Lane repaint directly."""
        self._fast_lane_repaint_scheduled = False  # type: ignore[attr-defined]
        if not agents_inbox_detail_allowed(self):
            return
        if self._focused_tribe_panel_context() is not None:
            return
        from textual.css.query import NoMatches

        from ...widgets import AgentDetail, KeybindingFooter

        current_agent = self._get_selected_agent()  # type: ignore[attr-defined]
        if current_agent is None:
            return
        try:
            agent_detail = self.query_one("#agent-detail-panel", AgentDetail)  # type: ignore[attr-defined]
            footer_widget = self.query_one("#keybinding-footer", KeybindingFooter)  # type: ignore[attr-defined]
        except (NoMatches, KeyError, LookupError):
            return
        self._apply_agent_detail_update(agent_detail, footer_widget)

    def on_clan_section_snapshot_loaded(
        self,
        message: ClanSectionSnapshotLoaded,
    ) -> None:
        """Debounce the repaint for a current clan enrichment result."""
        if not agents_inbox_detail_allowed(self):
            return
        current_agent = self._get_selected_agent()  # type: ignore[attr-defined]
        if (
            current_agent is None
            or not current_agent.is_clan_container
            or current_agent.identity != message.agent_identity
        ):
            return
        schedule_owned_inbox_detail_update(self)
        message.stop()

    def on_tribe_section_snapshot_loaded(
        self,
        message: TribeSectionSnapshotLoaded,
    ) -> None:
        """Debounce repaint only while the enriched tribe remains focused."""
        if not agents_inbox_detail_allowed(self):
            return
        focus = self._focused_tribe_panel_context()
        if (
            focus is None
            or getattr(focus, "container_identity", None) != message.panel_identity
        ):
            return
        schedule_owned_inbox_detail_update(self)
        message.stop()
