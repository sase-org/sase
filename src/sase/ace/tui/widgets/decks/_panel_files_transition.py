"""Files view-policy changes and spread/paged transitions for ``DeckPanel``."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from textual.containers import VerticalScroll

from .model import DeckId, DeckView, RenderMode


class PanelFilesTransitionMixin:
    """Switch the Files deck between spread and paged without losing the page."""

    _files_media_toast_armed: bool
    _files_spread_pending: bool
    _files_spread_blocked: bool

    if TYPE_CHECKING:

        def __getattr__(self, name: str) -> Any: ...

    def _apply_files_view_change(self, *, user_initiated: bool = False) -> None:
        """Apply the stored Files policy, keeping the page and offset (D8)."""
        try:
            policy = self.view_policy(DeckId.FILES)  # type: ignore[attr-defined]
        except Exception:
            policy = DeckView.AUTO
        if policy is DeckView.SPREAD and user_initiated:
            self._files_media_toast_armed = True
        elif policy is not DeckView.SPREAD:
            self._files_media_toast_armed = False
        if policy is DeckView.PAGE_CARDS:
            self._files_spread_pending = False  # type: ignore[attr-defined]
            self._files_spread_blocked = False  # type: ignore[attr-defined]
            try:
                if self._render_mode.get(DeckId.FILES) is RenderMode.SPREAD:
                    self._apply_files_transition(RenderMode.PAGED)
                else:
                    self._sync_files_views()
                    self.refresh_chrome()
            except Exception:
                pass
            try:
                self._sync_view_cycle_available()  # type: ignore[attr-defined]
            except Exception:
                pass
            return
        if policy is DeckView.SPREAD:
            self._files_spread_blocked = False  # type: ignore[attr-defined]
            try:
                self._schedule_files_probe(reason="view-change")
            except Exception:
                pass
            try:
                pending = bool(self._files_spread_pending)  # type: ignore[attr-defined]
            except Exception:
                pending = False
            if not pending:
                # No probe in flight: complete pages are already stored,
                # so apply the fixed spread now instead of waiting.
                try:
                    complete = bool(self._files_probe_complete)
                except Exception:
                    complete = False
                try:
                    blocked = bool(  # type: ignore[attr-defined]
                        self._files_spread_blocked
                    )
                except Exception:
                    blocked = False
                try:
                    if (
                        complete
                        and not blocked
                        and self._render_mode.get(DeckId.FILES) is not RenderMode.SPREAD
                    ):
                        self._apply_files_transition(RenderMode.SPREAD)
                    else:
                        self.refresh_chrome()
                except Exception:
                    pass
            try:
                self._sync_view_cycle_available()  # type: ignore[attr-defined]
            except Exception:
                pass
            return
        # AUTO: clear fixed state and re-decide with today's bounded probe.
        self._files_spread_pending = False  # type: ignore[attr-defined]
        self._files_spread_blocked = False  # type: ignore[attr-defined]
        try:
            self._schedule_files_probe(reason="view-change-auto")
        except Exception:
            pass
        # The schedule above no-ops when stored pages are already current;
        # re-decide from them now so reset-to-AUTO never keeps a fixed mode.
        try:
            current = tuple(getattr(self.file_view, "_file_list", ()))
            anchor = getattr(self.file_view, "_anchor_agent_identity", None)
            fresh = (
                bool(self._files_probe_pages)
                and tuple(self._files_probe_slots) == tuple(current)
                and self._files_probe_subject == anchor
            )
        except Exception:
            fresh = False
            current = ()
        if fresh:
            try:
                new_mode = self._decide_files_mode(
                    same_subject=True,
                    total_rows=self._files_probe_total,
                    has_solo=False,
                    card_count=len(current) or 1,
                )
            except Exception:
                new_mode = None
            try:
                if new_mode is not None and new_mode is not self._render_mode.get(
                    DeckId.FILES, RenderMode.PAGED
                ):
                    self._apply_files_transition(new_mode)
                else:
                    self.refresh_chrome()
            except Exception:
                pass
        try:
            self._sync_view_cycle_available()  # type: ignore[attr-defined]
        except Exception:
            pass

    def _apply_files_transition(self, new_mode: RenderMode) -> None:
        self._files_transition_generation += 1  # type: ignore[attr-defined]
        generation = self._files_transition_generation  # type: ignore[attr-defined]
        try:
            self._clear_files_pending_scroll()  # type: ignore[attr-defined]
        except Exception:
            pass
        self._render_mode[DeckId.FILES] = new_mode
        self._sync_files_views()
        if new_mode is RenderMode.SPREAD:
            # Anchor the current page so the switch is viewport-stable.
            try:
                file_view = self.file_view
                current = int(getattr(file_view, "_current_file_index", 0))
            except Exception:
                current = 0
            try:
                scroll = self.query_one(
                    f"#agent-deck-panel-{self._panel_index}-files-scroll",
                    VerticalScroll,
                )
                paged_y = int(scroll.scroll_y)
            except Exception:
                paged_y = 0
            try:
                agent = getattr(self.file_view, "_current_agent", None)
                digest = None
                if agent is not None:
                    try:
                        digest = str(getattr(agent, "identity", None))
                    except Exception:
                        digest = None
                self.files_spread_view.show_pages(
                    self._files_probe_pages, digest=digest
                )
            except Exception:
                pass

            # Scroll after anchors are ready.
            def _restore() -> None:
                if generation != self._files_transition_generation:  # type: ignore[attr-defined]
                    return
                row = self._files_body_start(current)
                target = (row or 0) + paged_y if row is not None else paged_y
                try:
                    sc = self.query_one(
                        f"#agent-deck-panel-{self._panel_index}-files-scroll",
                        VerticalScroll,
                    )
                    sc.scroll_to(y=target, animate=False)
                except Exception:
                    pass
                try:
                    self.files_spread_view.enable_section_layout_reserve()
                except Exception:
                    pass

            try:
                self.call_after_refresh(_restore)
            except Exception:
                pass
        else:
            # Spread -> paged: select the spread active page without extra hop.
            try:
                active = self._files_spread_active_index()
            except Exception:
                active = 0
            try:
                scroll = self.query_one(
                    f"#agent-deck-panel-{self._panel_index}-files-scroll",
                    VerticalScroll,
                )
                spread_y = int(scroll.scroll_y)
            except Exception:
                spread_y = 0
            try:
                body = self._files_body_start(active)
                offset = max(0, spread_y - (body or 0)) if body is not None else 0
            except Exception:
                offset = 0
            try:
                self.file_view.select_file_index(active)
                self._file_index = active
                try:
                    self._file_source_label = self.file_view.current_source_label()
                except Exception:
                    pass
            except Exception:
                pass
            # Seed the paged anchor so the async static read restores to it.
            try:
                key = self.file_view._current_anchor_key()
                if key is not None:
                    self.file_view.seed_scroll_anchor(key, offset)
            except Exception:
                pass
        self.refresh_chrome()
        self._update_empty_state()
