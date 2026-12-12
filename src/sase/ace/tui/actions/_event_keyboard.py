"""Keyboard and input event handlers for sase's TUI."""

from __future__ import annotations

from typing import TYPE_CHECKING

from textual import events

from ._event_base import EventHandlersBase
from .navigation.jump_hints import normalize_jump_key

if TYPE_CHECKING:
    from textual.widgets import Input, TextArea


def _footprint_note(app: object, mode: str, key: str) -> None:
    """Record a prefix-mode hit without ever changing key handling."""
    record = getattr(app, "_footprint_record_mode_key", None)
    if not callable(record):
        return
    try:
        record(mode, key)
    except Exception:
        pass


class EventKeyboardMixin(EventHandlersBase):
    """Mixin providing key and text-input event handlers."""

    def on_key(self, event: events.Key) -> None:
        """Handle key events, including fold, checkout, copy, and ancestry sub-keys."""
        self._last_input_action = event.key
        self._record_input_event()
        metadata_search_handler = getattr(
            self,
            "_handle_agent_metadata_search_key",
            None,
        )
        if callable(metadata_search_handler) and metadata_search_handler(event):
            event.prevent_default()
            event.stop()
            return
        link_prefix_handler = getattr(self, "_handle_link_prefix_key", None)
        member_jump_handler = getattr(self, "_handle_member_jump_key", None)
        key = normalize_jump_key(event.key, event.character)
        if (
            getattr(self, "_member_jump_pending_digit", None) is not None
            and callable(member_jump_handler)
            and member_jump_handler(key)
        ):
            event.prevent_default()
            event.stop()
            return
        if self._entry_jump_mode_active:
            if self._handle_entry_jump_key(key):  # type: ignore[attr-defined]
                event.prevent_default()
                event.stop()
        elif callable(link_prefix_handler) and link_prefix_handler(event):
            event.prevent_default()
            event.stop()
        elif getattr(self, "_panel_fold_hint_mode_active", False):
            if self._handle_panel_fold_hint_key(key):  # type: ignore[attr-defined]
                event.prevent_default()
                event.stop()
        elif self._fold_mode_active:
            if self._handle_fold_key(event.key):  # type: ignore[attr-defined]
                _footprint_note(self, "fold", event.key)
                event.prevent_default()
                event.stop()
        elif self._checkout_mode_active:
            if self._handle_checkout_key(event.key):  # type: ignore[attr-defined]
                event.prevent_default()
                event.stop()
        elif self._saved_query_mode_active:
            if self._handle_saved_query_key(event.key):  # type: ignore[attr-defined]
                _footprint_note(self, "saved_query", event.key)
                event.prevent_default()
                event.stop()
        elif self._copy_mode_active:
            # No Footprint note: the Copy as palette already recorded the pick.
            if self._handle_copy_key(event.key):  # type: ignore[attr-defined]
                event.prevent_default()
                event.stop()
        elif (
            self._ancestor_mode_active
            or self._child_mode_active
            or self._sibling_mode_active
        ):
            if self._handle_ancestry_key(event.key):  # type: ignore[attr-defined]
                event.prevent_default()
                event.stop()
        elif self._leader_mode_active:
            if self._handle_leader_key(event.key):  # type: ignore[attr-defined]
                _footprint_note(self, "leader", event.key)
                event.prevent_default()
                event.stop()
        elif getattr(self, "_bead_issue_mode_active", False):
            if self._handle_bead_issue_key(event.key):  # type: ignore[attr-defined]
                _footprint_note(self, "bead_issue", event.key)
                event.prevent_default()
                event.stop()
        elif self._bang_mode_active:
            if self._handle_bang_key(event.key):  # type: ignore[attr-defined]
                _footprint_note(self, "bang", event.key)
                event.prevent_default()
                event.stop()
        elif self._custom_mode_active is not None:
            if self._handle_custom_mode_key(event.key):  # type: ignore[attr-defined]
                _footprint_note(self, "custom", event.key)
                event.prevent_default()
                event.stop()
        elif event.key in self._custom_mode_prefixes:
            self._custom_mode_active = self._custom_mode_prefixes[event.key]
            self._update_custom_mode_footer(self._custom_mode_active)  # type: ignore[attr-defined]
            event.prevent_default()
            event.stop()
        elif event.key == "escape":
            exit_panel_focus = getattr(self, "_exit_expanded_panel_focus", None)
            if callable(exit_panel_focus) and exit_panel_focus():
                event.prevent_default()
                event.stop()
        elif callable(member_jump_handler) and member_jump_handler(key):
            event.prevent_default()
            event.stop()

    def on_input_changed(self, _event: Input.Changed) -> None:
        """Record activity when user types in a focused Input widget.

        Textual's ``Input`` widget calls ``event.stop()`` on key events,
        preventing them from bubbling to the App's ``on_key()`` handler.
        The ``Input.Changed`` message still bubbles, so we catch it here
        to keep input-quiescence timing accurate while the user types.
        """
        self._last_input_action = "input_changed"
        self._record_input_event()

    def on_text_area_changed(self, _event: TextArea.Changed) -> None:
        """Record activity when user types in a focused TextArea widget.

        ``VimTextArea``-based editors inherit Textual's ``TextArea.Changed``
        message. Recording that message keeps the same input-quiescence timing
        that plain ``Input`` widgets had before conversion.
        """
        self._last_input_action = "text_area_changed"
        self._record_input_event()

    def on_mouse_down(self, _event: events.MouseDown) -> None:
        """Record mouse presses for input-quiescence timing.

        The event is deliberately not consumed, so clicks keep their
        normal focus and selection behavior.
        """
        self._last_input_action = "mouse_down"
        self._record_input_event()

    def on_mouse_up(self, _event: events.MouseUp) -> None:
        """Record mouse releases for input-quiescence timing."""
        self._last_input_action = "mouse_up"
        self._record_input_event()

    def on_mouse_scroll_up(self, _event: events.MouseScrollUp) -> None:
        """Record scrolls for input-quiescence timing without consuming them."""
        self._last_input_action = "mouse_scroll_up"
        self._record_input_event()

    def on_mouse_scroll_down(self, _event: events.MouseScrollDown) -> None:
        """Record scrolls for input-quiescence timing without consuming them."""
        self._last_input_action = "mouse_scroll_down"
        self._record_input_event()
