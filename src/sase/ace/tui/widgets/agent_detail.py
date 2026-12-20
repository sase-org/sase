"""Agent detail widget for sase's TUI."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from textual.app import ComposeResult
from textual.containers import Vertical
from textual.message import Message
from textual.widgets import Static

from ._agent_detail_context_landing import AgentDetailContextLandingMixin
from ._agent_detail_deck_layout import AgentDetailDeckLayoutMixin
from ._agent_detail_deck_targets import AgentDetailDeckTargetsMixin
from ._agent_detail_deck_view import AgentDetailDeckViewMixin
from ._agent_detail_decks import AgentDetailDeckMixin
from ._agent_detail_deck_source import agent_document_subject
from ._agent_detail_display import AgentDetailDisplayMixin
from ._agent_detail_helpers import agent_prompt_panel_type
from ._agent_detail_jump import AgentDetailJumpMixin
from ._agent_detail_state import AgentDetailStateMixin

if TYPE_CHECKING:
    from ..models.agent import Agent
    from ..models.agent_tribe_summary import TribePanelIdentity


class AgentMetadataIdentityChanged(Message):
    """The document represented by the metadata panel changed identity."""

    def __init__(self, identity: object | None) -> None:
        super().__init__()
        self.identity = identity


class AgentDetail(
    AgentDetailContextLandingMixin,
    AgentDetailDeckLayoutMixin,
    AgentDetailDeckTargetsMixin,
    AgentDetailDeckViewMixin,
    AgentDetailDeckMixin,
    AgentDetailDisplayMixin,
    AgentDetailStateMixin,
    AgentDetailJumpMixin,
    Static,
):
    """Combined widget with prompt and file panels."""

    def __init__(self, **kwargs: Any) -> None:
        """Initialize the agent detail view."""
        super().__init__(**kwargs)
        self._current_agent: Agent | None = None
        self._current_record_subject: Any | None = None
        self._current_tribe_identity: TribePanelIdentity | None = None
        self._tribe_document_complete: bool = False
        self._attempt_view_mode: str = "merged"
        self._current_attempt_number: int | None = None
        # Two-phase update guard. ``update_display_immediate`` and
        # ``update_display`` bump this counter when they publish a new or
        # refreshed document. A same-subject immediate refresh skips the
        # header-only paint while a complete document is shown, preserving
        # workers already rendering that subject.
        self._agent_detail_generation: int = 0
        from .decks.main_document import EMPTY_MAIN_DOCUMENT

        self._main_deck_document = EMPTY_MAIN_DOCUMENT
        self._main_context_landing: Any | None = None

    def compose(self) -> ComposeResult:
        """Compose the deck layout."""
        from .agent_header_panel import AgentHeaderPanel
        from .agent_jump_panel import AgentJumpPanel
        from .decks.area import DeckArea

        AgentPromptPanel = agent_prompt_panel_type()
        with Vertical(id="agent-detail-layout"):
            yield AgentHeaderPanel(id="agent-header-panel", classes="hidden")
            with Vertical(id="agent-deck-main-source"):
                yield AgentPromptPanel(id="agent-prompt-panel", classes="-deck-source")
            yield DeckArea(id="agent-deck-area", classes="-single")
            yield AgentJumpPanel(id="agent-jump-panel", classes="hidden")
        placeholder = Static(id="agent-archive-placeholder", classes="hidden")
        placeholder.display = False
        yield placeholder

    def shows_complete_tribe_document(self, identity: object | None) -> bool:
        """Return whether the Main deck holds the complete document for identity."""
        try:
            return (
                identity is not None
                and getattr(self, "_current_tribe_identity", None) == identity
                and bool(getattr(self, "_tribe_document_complete", False))
            )
        except Exception:
            return False

    @property
    def metadata_identity(self) -> object | None:
        """Return a stable identity for the document in the metadata panel."""
        tribe_identity = getattr(self, "_current_tribe_identity", None)
        if tribe_identity is not None:
            return ("tribe", tribe_identity)
        current_agent = getattr(self, "_current_agent", None)
        if current_agent is not None:
            return agent_document_subject(
                current_agent,
                getattr(self, "_current_attempt_number", None),
            )
        return None

    def on_mount(self) -> None:
        """Attach the prompt panel's sinks to the header and jump panels."""
        try:
            prompt_panel = self.query_one(
                "#agent-prompt-panel", agent_prompt_panel_type()
            )
        except Exception:
            return
        try:
            prompt_panel.attach_identity_header_sink(
                self._on_identity_header,
                detach_raw_prompt=True,
                header_expanded=self._header_expanded,
            )
        except Exception:
            pass
        try:
            prompt_panel.attach_main_document_sink(self._on_main_document)
        except Exception:
            pass
        self._sync_header_visibility()
        self._attach_jump_panel_sink()

    def _header_panel_or_none(self) -> Any | None:
        """Return the header panel when mounted, else None."""
        try:
            from .agent_header_panel import AgentHeaderPanel

            return self.query_one("#agent-header-panel", AgentHeaderPanel)
        except Exception:
            return None

    def _header_expanded(self) -> bool:
        """Return whether the sticky header panel is expanded."""
        panel = self._header_panel_or_none()
        if panel is None:
            return False
        try:
            return bool(panel.is_expanded)
        except Exception:
            return False

    def _on_identity_header(self, header: Any | None) -> None:
        """Show the published identity, then sync header visibility."""
        panel = self._header_panel_or_none()
        if panel is None:
            return
        try:
            before = int(panel.rendered_row_count)
        except Exception:
            before = -1
        try:
            panel.show_identity(header)
        except Exception:
            pass
        try:
            if int(panel.rendered_row_count) != before:
                self.reapply_main_view_pins()  # type: ignore[attr-defined]
        except Exception:
            pass
        self._sync_header_visibility()

    def on_resize(self, event: Any = None) -> None:
        """Refit the header preview when the detail column height changes."""
        panel = self._header_panel_or_none()
        if panel is None:
            return
        rows: int | None = None
        try:
            if event is not None:
                rows = int(event.size.height)
        except Exception:
            rows = None
        if rows is None or rows <= 0:
            try:
                rows = int(self.size.height or 0)
            except Exception:
                rows = None
        if rows is None or rows <= 0:
            return
        try:
            before = int(panel.rendered_row_count)
        except Exception:
            before = -1
        try:
            panel.set_column_rows(rows)
        except Exception:
            return
        try:
            if int(panel.rendered_row_count) != before:
                self.reapply_main_view_pins()  # type: ignore[attr-defined]
        except Exception:
            pass

    def _sync_header_visibility(self) -> None:
        """Hide the header unless the current document published an identity."""
        panel = self._header_panel_or_none()
        if panel is None:
            return
        try:
            visible = bool(panel.has_identity)
        except Exception:
            visible = False
        try:
            if visible:
                panel.remove_class("hidden")
            else:
                panel.add_class("hidden")
        except Exception:
            pass

    def header_toggle_available(self) -> bool:
        """Return whether the header panel can be toggled."""
        panel = self._header_panel_or_none()
        if panel is None:
            return False
        try:
            return bool(panel.has_identity) and not panel.has_class("hidden")
        except Exception:
            return False

    def toggle_header_expanded(self) -> bool:
        """Flip the header panel state and keep a bottom pin in place."""
        panel = self._header_panel_or_none()
        if panel is None:
            return False
        try:
            expanded = bool(panel.toggle_expanded())
        except Exception:
            return False
        try:
            self.reapply_main_view_pins()  # type: ignore[attr-defined]
        except Exception:
            pass
        return expanded

    def try_scroll_expanded_header(self, direction: int) -> bool:
        """Scroll an overflowing expanded header; report whether it claimed the key."""
        panel = self._header_panel_or_none()
        if panel is None:
            return False
        try:
            scroller = getattr(panel, "scroll_header_half_page", None)
            if callable(scroller):
                return bool(scroller(1 if direction >= 0 else -1))
        except Exception:
            return False
        return False

    def try_scroll_expanded_sticky_panel(self, direction: int) -> bool:
        """Scroll an overflowing expanded sticky panel; the jump panel (footer) wins over the header."""
        try:
            if bool(self.try_scroll_expanded_jump_panel(direction)):
                return True
        except Exception:
            pass
        return bool(self.try_scroll_expanded_header(direction))

    def on_agent_metadata_identity_changed(
        self, message: AgentMetadataIdentityChanged
    ) -> None:
        """Reset panel scrolls when the metadata document identity changes."""
        panel = self._header_panel_or_none()
        if panel is not None:
            try:
                panel.scroll_to(y=0, animate=False)
            except Exception:
                pass
        self._reset_jump_panel_scroll()

    def _publish_metadata_identity_change(self, previous: object | None) -> None:
        current = self.metadata_identity
        if current != previous:
            panel = self._header_panel_or_none()
            if panel is not None:
                try:
                    panel.scroll_to(y=0, animate=False)
                except Exception:
                    pass
            self._reset_jump_panel_scroll()
            self.post_message(AgentMetadataIdentityChanged(current))
