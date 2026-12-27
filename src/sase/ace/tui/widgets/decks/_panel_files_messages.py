"""Files and LLM Calls panel message handling for ``DeckPanel``."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from ..file_panel import (
    FileLineCountChanged,
    FileListChanged,
    FileVisibilityChanged,
)
from ..llm_calls_panel import LLMCallsVisibilityChanged
from .availability import DeckAvailability
from .model import DeckId


class PanelFilesMessagesMixin:
    """Fold child panel messages into the deck's counts and availability."""

    if TYPE_CHECKING:

        def __getattr__(self, name: str) -> Any: ...

    def _notify_duplicate_ready(self, deck: DeckId) -> None:
        """Ask AgentDetail to re-feed sibling duplicates from cache."""
        try:
            node: object | None = self.parent
            for _ in range(5):
                if node is None:
                    break
                reload = getattr(node, "_reload_duplicate_deck_from_cache", None)
                if callable(reload):
                    try:
                        reload(deck, exclude_panel_index=self._panel_index)
                    except Exception:
                        pass
                    break
                node = getattr(node, "parent", None)
        except Exception:
            pass

    def handle_deck_file_list_changed(self, message: FileListChanged) -> None:
        self._file_count = message.file_count
        self._file_index = message.file_index
        try:
            self._file_source_label = self.file_view.current_source_label()
        except Exception:
            self._file_source_label = None
        self.refresh_chrome()
        self._update_empty_state()
        self._notify_duplicate_ready(DeckId.FILES)
        # Probe when the Files deck is shown and the list changes.
        if self._deck is DeckId.FILES:
            try:
                self._schedule_files_probe(reason="file-list")
            except Exception:
                pass
        message.stop()

    def handle_deck_file_line_count_changed(
        self, message: FileLineCountChanged
    ) -> None:
        self._file_visible_lines = message.visible_lines
        self._file_total_lines = message.total_lines
        self._file_capped = message.capped
        self.refresh_chrome()
        message.stop()

    def handle_deck_file_visibility_changed(
        self, message: FileVisibilityChanged
    ) -> None:
        self._availability[DeckId.FILES] = DeckAvailability(
            bool(message.has_file), message.file_count
        )
        self._file_count = message.file_count
        self._file_index = message.file_index
        self.refresh_chrome()
        self._update_empty_state()
        self._notify_duplicate_ready(DeckId.FILES)
        if self._deck is DeckId.FILES:
            try:
                self._schedule_files_probe(reason="visibility")
            except Exception:
                pass
        message.stop()

    def handle_deck_llm_calls_visibility_changed(
        self, message: LLMCallsVisibilityChanged
    ) -> None:
        self._tools_has_content = bool(message.has_llm_calls)
        self._availability[DeckId.TOOLS] = self._merged_tools_calls_availability(
            bool(message.has_llm_calls)
        )
        try:
            self._sync_tools_hosts()  # type: ignore[attr-defined]
        except Exception:
            pass
        self.refresh_chrome()
        self._update_empty_state()
        self._notify_duplicate_ready(DeckId.TOOLS)
        message.stop()

    def _merged_tools_calls_availability(self, has_calls: bool) -> DeckAvailability:
        """Return Tools availability with the LLM Calls card merged.

        The Runs card's part is preserved, never overwritten: the deck
        has content when either card does.
        """
        try:
            current = self._availability.get(DeckId.TOOLS)
        except Exception:
            current = None
        runs_count = 0
        has_runs = False
        if current is not None:
            try:
                runs_count = int(getattr(current, "runs_count", 0) or 0)
            except (TypeError, ValueError):
                runs_count = 0
            has_runs = runs_count > 0
        if not has_runs:
            try:
                has_runs = bool(self._tool_runs_document.cards)  # type: ignore[attr-defined]
            except Exception:
                has_runs = False
            if has_runs:
                try:
                    runs_count = len(self._tool_runs_document.cards[0].blocks)  # type: ignore[attr-defined]
                except Exception:
                    runs_count = 0
        try:
            calls_count: int | None = None
            if has_calls:
                try:
                    entries = getattr(self.tools_view, "_entries", None)  # type: ignore[attr-defined]
                    calls_count = len(entries) if entries is not None else None
                except Exception:
                    calls_count = None
                if calls_count is None and current is not None:
                    calls_count = getattr(current, "calls_count", None)
        except Exception:
            calls_count = None
        has_content: bool | None = True if (has_calls or has_runs) else False
        return DeckAvailability(
            has_content,
            calls_count,
            runs_count=runs_count if has_runs else 0,
            calls_count=calls_count,
        )
