"""Agent detail-panel rendering helpers."""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING

from ._display_helpers import (
    TabName,
    agents_inbox_detail_allowed,
    cancel_inbox_detail_debounce,
    schedule_owned_inbox_detail_update,
    scheduled_agents_detail_is_current,
)
from ._display_detail_render_base import AgentDetailRenderBase

if TYPE_CHECKING:
    from ...models import Agent
    from ...util.debounce import DetailPanelDebouncer
    from ...widgets import AgentDetail, KeybindingFooter

log = logging.getLogger(__name__)


class AgentDetailRefreshMixin(AgentDetailRenderBase):
    """Refresh and render the selected agent detail panel."""

    current_attempt_number: int | None
    current_tab: TabName
    refresh_interval: int
    _agent_detail_debouncer: DetailPanelDebouncer

    if TYPE_CHECKING:

        def _sync_agents_onboarding(
            self,
            *,
            agent_detail: AgentDetail | None = None,
            footer_widget: KeybindingFooter | None = None,
        ) -> bool: ...

        def _apply_agent_footer_update(
            self,
            agent_detail: AgentDetail,
            footer_widget: KeybindingFooter,
            current_agent: Agent | None,
        ) -> None: ...

    def _focused_tribe_panel_context(self) -> object | None:
        """Resolve whole-panel focus without constructing its document."""
        for resolver_name in (
            "_resolve_focused_panel",
            "_resolve_focused_collapsed_panel",
        ):
            resolver = getattr(self, resolver_name, None)
            focus = resolver() if callable(resolver) else None
            if focus is not None:
                return focus
        return None

    def _apply_tribe_summary(
        self,
        agent_detail: AgentDetail,
        footer_widget: KeybindingFooter | None = None,
        *,
        cheap: bool = False,
    ) -> bool:
        """Render the live tribe document when whole-panel focus is active."""
        if not agents_inbox_detail_allowed(self):
            # The Archive owns the detail panel: no Inbox-originated summary
            # rendering (immediate, debounced, or refresh-driven) may paint.
            return False
        if cheap:
            try:
                focus = self._focused_tribe_panel_context()
            except Exception:
                focus = None
            if focus is not None:
                focus_identity = getattr(focus, "container_identity", None)
                shows_complete = getattr(
                    agent_detail, "shows_complete_tribe_document", None
                )
                try:
                    if callable(shows_complete) and bool(
                        shows_complete(focus_identity)
                    ):
                        return True
                except Exception:
                    pass
        resolver = getattr(self, "_focused_tribe_summary", None)
        snapshot = resolver(with_entry_target=not cheap) if callable(resolver) else None
        if snapshot is None:
            return False
        agent_detail.show_tribe_summary(snapshot, cheap=cheap)
        if footer_widget is not None:
            self._apply_agent_footer_update(agent_detail, footer_widget, None)
        return True

    def _apply_agent_detail_immediate(self) -> bool:
        """Update the detail surface without spawning agent-detail workers.

        Returns True only when no debounced agent-detail phase is required.
        Tribe and clan documents stay on the debounced path because rebuilding
        their multi-section detail on every j/k tick can delay the selection
        highlight's next paint.
        """
        if not agents_inbox_detail_allowed(self):
            # The Archive owns the detail panel: Inbox-originated immediate
            # rendering (including onboarding and summary paths below) stays
            # out. True means no debounced phase is required.
            return True
        from textual.css.query import NoMatches

        from ...widgets import AgentDetail, KeybindingFooter

        try:
            agent_detail = self.query_one("#agent-detail-panel", AgentDetail)  # type: ignore[attr-defined]
        except NoMatches:
            return False

        if self._sync_agents_onboarding(agent_detail=agent_detail):
            return False

        footer_widget = None
        try:
            footer_widget = self.query_one("#keybinding-footer", KeybindingFooter)  # type: ignore[attr-defined]
        except NoMatches:
            pass
        if self._apply_tribe_summary(
            agent_detail,
            footer_widget,
            cheap=True,
        ):
            return False

        current_agent = self._get_selected_agent()  # type: ignore[attr-defined]
        self._sync_selected_named_proc_detail_proc(current_agent)
        if current_agent is None:
            self._render_agents_detail_empty(agent_detail)
            return False
        if current_agent.is_clan_container:
            return False
        if self._defer_projected_record_detail(current_agent):
            return False
        if self._should_render_agent_detail_with_hints():
            self._render_agent_detail_with_hints(agent_detail, current_agent)
            return False
        agent_detail.update_display_immediate(
            current_agent, attempt_number=self.current_attempt_number
        )
        return False

    def watch_theme(self, old: str | None = None, new: str | None = None) -> None:
        """Rebuild authored-prompt caches so theme-derived colors cannot go stale."""
        try:
            parent = getattr(super(), "watch_theme", None)
        except TypeError:
            parent = None
        if callable(parent):
            parent(old, new)
        if getattr(self, "current_tab", None) != "agents":
            return
        self._refresh_agent_focus_detail(render_immediate=False)

    def _refresh_agent_focus_detail(self, *, render_immediate: bool = True) -> None:
        """Repaint info/detail after focus changes and debounce full documents.

        Selected-tribe ``j``/``k`` navigation suppresses even the cheap
        prompt repaint: changing that document forces a layout before the
        selected-panel chrome can paint. Other focus transitions retain the
        immediate header path.

        Runtime-state init assigns ``theme`` while ``current_tab`` is already
        ``agents`` and before the detail debouncer exists; skip until then so
        the first theme application cannot schedule a timer or crash.
        """
        if not agents_inbox_detail_allowed(self):
            # The Archive owns the detail panel: hidden Inbox focus paths
            # must neither paint immediately nor disturb the Archive's
            # pending hydration on the shared debouncer.
            return
        debouncer = getattr(self, "_agent_detail_debouncer", None)
        if debouncer is None:
            return
        if not render_immediate:
            schedule_owned_inbox_detail_update(self)
            return
        update_info = getattr(self, "_update_agents_info_panel", None)
        if callable(update_info):
            update_info()
        if self._apply_agent_detail_immediate():
            cancel_inbox_detail_debounce(self)
            return
        schedule_owned_inbox_detail_update(self)

    def _refresh_tribe_summary_only(self) -> bool:
        """Rebuild only an active tribe after mark/unread state changes."""
        if not agents_inbox_detail_allowed(self):
            return False
        resolver = getattr(self, "_focused_tribe_summary", None)
        snapshot = resolver() if callable(resolver) else None
        if snapshot is None:
            return False
        try:
            focus = self._focused_tribe_panel_context()
        except Exception:
            focus = None
        if focus is not None:
            prompt_active = getattr(self, "_prompt_input_active", None)
            try:
                is_active = bool(prompt_active()) if callable(prompt_active) else False
            except Exception:
                is_active = False
            if is_active:
                try:
                    schedule_owned_inbox_detail_update(self)
                except Exception:
                    pass
                return True
        from textual.css.query import NoMatches

        from ...widgets import AgentDetail

        try:
            agent_detail = self.query_one("#agent-detail-panel", AgentDetail)  # type: ignore[attr-defined]
        except NoMatches:
            return False
        agent_detail.show_tribe_summary(snapshot)
        return True

    def _fire_debounced_detail_update(self) -> None:
        """Apply the debounced detail update once the j/k burst quiesces."""
        if not scheduled_agents_detail_is_current(self):
            # The view switched since this update was scheduled: drop it
            # instead of repainting a panel owned by the other view.
            return
        if not agents_inbox_detail_allowed(self):
            # The Archive owns the detail panel: drop Inbox-originated
            # debounced work, including workers started before the switch.
            return
        nav_gate = getattr(self, "_nav_gate", None)
        is_navigating = getattr(nav_gate, "is_navigating", None)
        if callable(is_navigating) and is_navigating():
            # The 150 ms detail timer can land between individually painted
            # keys while the wider navigation activity window is still open.
            # Keep this pump callback thin and try again after another quiet
            # interval instead of laying out a document mid-navigation.
            schedule_owned_inbox_detail_update(self)
            return
        try:
            tribe_focus = self._focused_tribe_panel_context()
        except Exception:
            tribe_focus = None
        if tribe_focus is not None:
            prompt_active = getattr(self, "_prompt_input_active", None)
            try:
                input_active = (
                    bool(prompt_active()) if callable(prompt_active) else False
                )
            except Exception:
                input_active = False
            if input_active:
                schedule_owned_inbox_detail_update(self)
                return
        update_info = getattr(self, "_update_agents_info_panel", None)
        if callable(update_info):
            update_info()
        from textual.css.query import NoMatches

        from ...widgets import AgentDetail, KeybindingFooter

        try:
            agent_detail = self.query_one("#agent-detail-panel", AgentDetail)  # type: ignore[attr-defined]
            footer_widget = self.query_one("#keybinding-footer", KeybindingFooter)  # type: ignore[attr-defined]
        except NoMatches:
            log.debug("debounced detail update skipped: widget tree unavailable")
            return

        self._apply_agent_detail_update(agent_detail, footer_widget)

    def _apply_agent_detail_update(
        self,
        agent_detail: AgentDetail,
        footer_widget: KeybindingFooter,
    ) -> None:
        """Apply the expensive agent detail panel and footer updates.

        Args:
            agent_detail: The agent detail panel widget.
            footer_widget: The keybinding footer widget.
        """
        if not agents_inbox_detail_allowed(self):
            # The Archive owns the detail panel: no Inbox debounced update,
            # footer repaint, or hydration follow-up may paint.
            return
        if self._sync_agents_onboarding(
            agent_detail=agent_detail, footer_widget=footer_widget
        ):
            return

        if self._apply_tribe_summary(agent_detail, footer_widget):
            return

        current_agent = self._get_selected_agent()  # type: ignore[attr-defined]
        self._sync_selected_named_proc_detail_proc(current_agent)
        if current_agent is not None:
            from ._loading_helpers import hydrate_agent_attempt_history

            if (
                not current_agent.is_clan_container
                and self._defer_projected_record_detail(current_agent)
            ):
                self._apply_agent_footer_update(
                    agent_detail, footer_widget, current_agent
                )
                return

            from ...models.agent_groups import GroupingMode
            from ._display_panel_widgets_keys import painted_row_facts

            grouping_mode = getattr(self, "_grouping_mode", GroupingMode.STANDARD)
            before_facts = (
                None
                if current_agent.is_clan_container
                else painted_row_facts(current_agent, grouping_mode)
            )
            changed = (
                False
                if current_agent.is_clan_container
                else hydrate_agent_attempt_history(current_agent)
            )
            if changed:
                self._invalidate_agent_panel_cache()  # type: ignore[attr-defined]
                if (
                    before_facts is not None
                    and painted_row_facts(current_agent, grouping_mode) != before_facts
                ):
                    refresh = getattr(self, "_refresh_panel_widgets", None)
                    if callable(refresh):
                        refresh(jump_hints=None)
                    debounce = getattr(self, "_refresh_agents_display_debounced", None)
                    if callable(debounce):
                        debounce()
            if self._should_render_agent_detail_with_hints():
                self._render_agent_detail_with_hints(agent_detail, current_agent)
            else:
                agent_detail.update_display(
                    current_agent,
                    stale_threshold_seconds=self.refresh_interval,
                    attempt_number=self.current_attempt_number,
                )
        else:
            self._render_agents_detail_empty(agent_detail)

        self._apply_agent_footer_update(agent_detail, footer_widget, current_agent)

    def _render_agents_detail_empty(self, agent_detail: AgentDetail) -> None:
        """Render the empty detail: the active tab's cause, else the default.

        With the tab strip up, an empty active tab names its empty cause
        (genuinely empty, query-hidden, or unavailable feed) instead of the
        generic empty state. Falls back to the default on any failure so
        the detail panel never goes blank.
        """
        show_tab_empty = getattr(self, "_show_active_tab_empty_state", None)
        if callable(show_tab_empty):
            try:
                if show_tab_empty(agent_detail):
                    return
            except Exception:
                pass
        agent_detail.show_empty()
