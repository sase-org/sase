"""Pre-composed deck panel with Main, Files, Tools, FINAL, and RECORD views."""

from __future__ import annotations

from typing import Any, TYPE_CHECKING

if TYPE_CHECKING:
    from .titles import ZoomChrome

from textual import on
from textual.app import ComposeResult
from textual.containers import Vertical, VerticalScroll
from textual.message import Message
from textual.widgets import Static

from ..file_panel import (
    AgentFilePanel,
    FileLineCountChanged,
    FileListChanged,
    FileVisibilityChanged,
)
from ..llm_calls_panel import AgentLLMCallsPanel, LLMCallsVisibilityChanged
from sase.ace.tui.tool_runs.links_jumps import ToolRunJumpRequested
from .availability import DeckAvailability
from .block_rail import BlockRail
from .card_documents import DeckPanelCardDocumentsMixin
from .empty_state import deck_empty_state
from .files_spread import FilesSpreadView
from .final.view import FinalDeckLoaded, FinalDeckView
from .main_document import EMPTY_MAIN_DOCUMENT, MainDeckDocument
from .panel_record import DeckPanelRecordMixin
from .tool_runs.view import ToolRunsDeckLoaded, ToolRunsDeckView
from .main_view import MainDeckView
from .model import DeckId
from .spec import DECK_SPECS, coerce_known_deck
from .panel_blocks import DeckPanelBlocksMixin
from .panel_chrome import DeckPanelChromeMixin
from .panel_files import DeckPanelFilesMixin
from .panel_interaction import DeckPanelInteractionMixin
from .panel_navigation import DeckPanelNavigationMixin
from .panel_reply_landing import DeckPanelReplyLandingMixin
from .record.view import RecordDeckLoaded, RecordDeckView
from .panel_spread import DeckPanelSpreadMixin
from .panel_transitions import DeckPanelTransitionsMixin
from .panel_view import DeckPanelViewMixin

_DECK_ACCENT_CLASS = {s.deck_id: s.accent_class for s in DECK_SPECS}

_DECK_ACCENT_CLASSES = tuple(s.accent_class for s in DECK_SPECS)


class DeckPanelFocusRequested(Message):
    """Request logical focus for a deck panel."""

    def __init__(self, panel_index: int) -> None:
        """Initialize the focus request."""
        super().__init__()
        self.panel_index = panel_index


class DeckPanel(  # type: ignore[misc]
    DeckPanelViewMixin,
    DeckPanelBlocksMixin,
    DeckPanelCardDocumentsMixin,
    DeckPanelChromeMixin,
    DeckPanelSpreadMixin,
    DeckPanelFilesMixin,
    DeckPanelTransitionsMixin,
    DeckPanelNavigationMixin,
    DeckPanelReplyLandingMixin,
    DeckPanelRecordMixin,
    DeckPanelInteractionMixin,
    Vertical,
):
    """One pre-composed deck panel showing a single active deck."""

    def __init__(self, panel_index: int, **kwargs: Any) -> None:
        """Initialize the deck panel."""
        super().__init__(**kwargs)
        self._panel_index = panel_index
        self._deck = DeckId.MAIN
        self._id = f"agent-deck-panel-{panel_index}"
        self._focused = panel_index == 0
        self._availability: dict[DeckId, DeckAvailability] = {}
        self._main_document: MainDeckDocument = EMPTY_MAIN_DOCUMENT
        self._main_active_card: str | None = None
        self._final_document: MainDeckDocument = EMPTY_MAIN_DOCUMENT
        self._final_switcher: Any | None = None
        self._record_document: MainDeckDocument = EMPTY_MAIN_DOCUMENT
        self._tool_runs_document: MainDeckDocument = EMPTY_MAIN_DOCUMENT
        self._tools_switcher: Any | None = None
        self._file_count = 0
        self._file_index = 0
        self._file_source_label: str | None = None
        self._file_visible_lines = 0
        self._file_total_lines = 0
        self._file_capped = False
        self._tools_has_content = False
        self._zoom_chrome: ZoomChrome | None = None
        self._init_spread_state()
        self._init_block_panel_state()
        self._init_view_state()
        self._init_document_host_state()

    @property
    def panel_index(self) -> int:
        """Return the panel index."""
        return self._panel_index

    @property
    def deck(self) -> DeckId:
        """Return the active deck."""
        return self._deck

    @property
    def availability(self) -> dict[DeckId, DeckAvailability]:
        """Return a copy of the deck availability probes."""
        return dict(self._availability)

    def deck_accents(self) -> dict[DeckId, str]:
        """Return the live accent for every deck."""
        return self._accent_for()

    def compose(self) -> ComposeResult:
        """Compose the pre-composed Main, Files, Tools, FINAL, RECORD scrolls."""
        i = self._panel_index
        yield BlockRail(classes="deck-block-rail")
        with VerticalScroll(
            id=f"agent-deck-panel-{i}-main-scroll", classes="deck-scroll -main"
        ):
            yield MainDeckView()
        with VerticalScroll(
            id=f"agent-deck-panel-{i}-files-scroll", classes="deck-scroll -files"
        ):
            yield AgentFilePanel()
            yield FilesSpreadView(classes="hidden")
        with VerticalScroll(
            id=f"agent-deck-panel-{i}-tools-scroll", classes="deck-scroll -tools"
        ):
            yield ToolRunsDeckView(classes="hidden")
            yield AgentLLMCallsPanel()
        with VerticalScroll(
            id=f"agent-deck-panel-{i}-final-scroll", classes="deck-scroll -final"
        ):
            yield FinalDeckView()
        with VerticalScroll(
            id=f"agent-deck-panel-{i}-record-scroll", classes="deck-scroll -record"
        ):
            yield RecordDeckView()
        yield Static(classes="deck-empty-state")
        with VerticalScroll(
            id=f"agent-deck-panel-{i}-search-scroll",
            classes="deck-scroll deck-search-scroll",
        ):
            yield Static(classes="deck-search-panel")
        yield Static(classes="deck-search-command")

    def on_mount(self) -> None:
        """Apply the initial deck chrome."""
        try:
            self.id = f"agent-deck-panel-{self._panel_index}"
        except Exception:
            pass
        self.set_deck(self._deck)
        try:
            self.set_focused(self._focused)
        except Exception:
            pass
        self._watch_deck_scrolls()
        self._sync_files_views()
        self._subscribe_theme_changes()

    def on_click(self, event: object) -> None:
        """Request logical focus without stealing widget focus."""
        try:
            self.post_message(DeckPanelFocusRequested(self._panel_index))
        except Exception:
            pass

    @on(BlockRail.BlockRailSelected)
    def _on_block_rail_selected(self, message: BlockRail.BlockRailSelected) -> None:
        """Select the rail-clicked block and take logical focus."""
        try:
            self.select_block(message.block_id)  # type: ignore[attr-defined]
        except Exception:
            pass
        try:
            self.post_message(DeckPanelFocusRequested(self._panel_index))
        except Exception:
            pass

    @on(ToolRunJumpRequested)
    def _on_tool_run_jump_requested(self, message: ToolRunJumpRequested) -> None:
        """Reveal the clicked run's Runs block on this panel's node."""

        try:
            from sase.ace.tui.tool_runs.reveal import reveal_selected_node_run

            reveal_selected_node_run(
                self.app, str(getattr(message, "run_id", "") or "")
            )
        except Exception:
            pass
        try:
            message.stop()
        except Exception:
            pass

    @property
    def zoom_chrome(self) -> ZoomChrome | None:
        """Return the zoom chrome context, or None when not zoomed."""
        return self._zoom_chrome

    def set_zoom_chrome(self, chrome: ZoomChrome | None) -> None:
        """Store the zoom chrome context and sync the ``-zoomed`` class."""
        self._zoom_chrome = chrome
        try:
            if chrome is None:
                self.remove_class("-zoomed")
            else:
                self.add_class("-zoomed")
        except Exception:
            pass

    def set_focused(self, focused: bool) -> None:
        """Sync focus chrome classes without moving widget focus."""
        self._focused = bool(focused)
        if self._focused:
            self.add_class("-focused")
            self.remove_class("-unfocused")
        else:
            self.add_class("-unfocused")
            self.remove_class("-focused")
        self.refresh_chrome()
        try:
            self._sync_block_rail()  # type: ignore[attr-defined]
        except Exception:
            pass

    def set_deck(self, deck: DeckId) -> None:
        """Show ``deck``, toggling scroll visibility and chrome."""
        self._deck = deck
        for existing in list(self.classes):
            if existing in _DECK_ACCENT_CLASSES:
                self.remove_class(existing)
        self.add_class(_DECK_ACCENT_CLASS[deck])
        for deck_id in DeckId:
            try:
                scroll = self.query_one(
                    f"#agent-deck-panel-{self._panel_index}-{deck_id.value}-scroll",
                    VerticalScroll,
                )
            except Exception:
                continue
            if deck_id is deck and not self._deck_is_empty(deck):
                scroll.add_class("-shown")
            else:
                scroll.remove_class("-shown")
        self._update_empty_state()
        self.refresh_chrome()
        self._sync_files_views()
        if deck is DeckId.TOOLS:
            try:
                self._sync_tools_hosts()
            except Exception:
                pass
        # Switching to Main or Files re-decides with the current geometry.
        if deck is DeckId.MAIN:
            try:
                self._refresh_main_mode_for_shown()
            except Exception:
                pass
        elif deck is DeckId.FILES:
            try:
                self._refresh_files_mode_for_shown()
            except Exception:
                pass
        try:
            self._sync_block_navigable()
        except Exception:
            pass
        try:
            self._sync_block_rail()  # type: ignore[attr-defined]
        except Exception:
            pass

    def active_tools_card(self) -> str | None:
        """Return the active Tools card id (``runs`` | ``llm-calls``)."""
        from sase.ace.tui.tool_runs.deck import (
            tools_card_ids,
            tools_default_card,
        )

        try:
            has_runs = bool(self._tool_runs_document.cards)
        except Exception:
            has_runs = False
        try:
            has_calls = bool(self.tools_view._has_displayed_content)  # type: ignore[attr-defined]
        except Exception:
            has_calls = False
        ids = tools_card_ids(has_runs, has_calls)
        try:
            stored = self._stored_document_active(DeckId.TOOLS)  # type: ignore[attr-defined]
        except Exception:
            stored = None
        if stored is not None and stored in ids:
            return stored
        try:
            view_active = self.tool_runs_view.active_card_id  # type: ignore[attr-defined]
            if view_active in ids:
                return view_active
        except Exception:
            pass
        return tools_default_card(ids, None)

    def _sync_tools_hosts(self) -> None:
        """Show exactly one Tools host for the active card (never raises)."""
        try:
            active = self.active_tools_card()
        except Exception:
            active = "llm-calls"
        show_runs = active == "runs"
        try:
            runs_view = self.tool_runs_view  # type: ignore[attr-defined]
        except Exception:
            runs_view = None
        try:
            calls_view = self.tools_view  # type: ignore[attr-defined]
        except Exception:
            calls_view = None
        try:
            if runs_view is not None:
                if show_runs:
                    runs_view.remove_class("hidden")
                else:
                    runs_view.add_class("hidden")
            if calls_view is not None:
                if show_runs:
                    calls_view.add_class("hidden")
                else:
                    calls_view.remove_class("hidden")
        except Exception:
            pass

    def _deck_is_empty(self, deck: DeckId) -> bool:
        deck = coerce_known_deck(deck, context="DeckPanel._deck_is_empty")
        if deck is DeckId.MAIN:
            return not bool(self._main_document.cards)
        avail = self._availability.get(deck)
        if avail is not None:
            return not bool(avail.has_content)
        if deck is DeckId.FILES:
            try:
                return not bool(self.file_view._has_displayed_content)
            except Exception:
                return True
        if deck is DeckId.TOOLS:
            try:
                runs = bool(self._tool_runs_document.cards)
            except Exception:
                runs = False
            try:
                calls = bool(self.tools_view._has_displayed_content)
            except Exception:
                calls = False
            return not (runs or calls)
        if deck is DeckId.FINAL:
            try:
                return not bool(self._final_document.cards)
            except Exception:
                return True
        if deck is DeckId.RECORD:
            try:
                return not bool(self._record_document.cards)
            except Exception:
                return True
        raise AssertionError(f"unhandled deck: {deck!r}")

    def _update_empty_state(self) -> None:
        try:
            empty = self.query_one(".deck-empty-state", Static)
        except Exception:
            return
        if self._deck_is_empty(self._deck):
            empty.add_class("-shown")
            try:
                empty.update(
                    deck_empty_state(
                        self._deck,
                        subject_kind="agent",
                        hint=self._deck_switch_hint(),
                        remote_machine=self._empty_state_remote_machine(),
                    )
                )
            except Exception:
                pass
        else:
            empty.remove_class("-shown")

    def _empty_state_remote_machine(self) -> str | None:
        """Return the fleet machine for the Tools remote line, if any."""
        if self._deck is not DeckId.TOOLS:
            return None
        for view_attr in ("tool_runs_view", "tools_view"):
            try:
                agent = getattr(getattr(self, view_attr), "_current_agent", None)
            except Exception:
                agent = None
            if agent is None:
                continue
            try:
                machine = getattr(agent, "fleet_origin_alias", None)
            except Exception:
                machine = None
            if machine:
                return str(machine)
        return None

    def _sync_files_views(self) -> None:
        try:
            spread_view = self.files_spread_view
            file_view = self.file_view
        except Exception:
            return
        spread = self.is_spread(DeckId.FILES) and self._deck is DeckId.FILES
        try:
            if spread:
                file_view.add_class("hidden")
                spread_view.remove_class("hidden")
            else:
                spread_view.add_class("hidden")
                file_view.remove_class("hidden")
        except Exception:
            pass
        if not spread:
            try:
                clearer = getattr(self, "_clear_files_pending_scroll", None)
                if callable(clearer):
                    clearer()
            except Exception:
                pass

    @on(FileListChanged)
    def _on_deck_file_list_changed(self, message: FileListChanged) -> None:
        self.handle_deck_file_list_changed(message)

    @on(FileLineCountChanged)
    def _on_deck_file_line_count_changed(self, message: FileLineCountChanged) -> None:
        self.handle_deck_file_line_count_changed(message)

    @on(FileVisibilityChanged)
    def _on_deck_file_visibility_changed(self, message: FileVisibilityChanged) -> None:
        self.handle_deck_file_visibility_changed(message)

    @on(LLMCallsVisibilityChanged)
    def _on_deck_llm_calls_visibility_changed(
        self, message: LLMCallsVisibilityChanged
    ) -> None:
        self.handle_deck_llm_calls_visibility_changed(message)

    @on(FinalDeckLoaded)
    def _on_final_deck_loaded(self, message: FinalDeckLoaded) -> None:
        self.handle_final_deck_loaded(message)

    @on(RecordDeckLoaded)
    def _on_record_deck_loaded(self, message: RecordDeckLoaded) -> None:
        self.handle_record_deck_loaded(message)

    @on(ToolRunsDeckLoaded)
    def _on_tool_runs_deck_loaded(self, message: ToolRunsDeckLoaded) -> None:
        self.handle_tool_runs_deck_loaded(message)


__all__ = ["DeckPanel", "DeckPanelFocusRequested"]
