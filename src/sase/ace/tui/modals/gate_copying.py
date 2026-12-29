"""The ``y`` copy key, cue, snippet list, and panel for the shared gate modal."""

from __future__ import annotations

from typing import TYPE_CHECKING

from textual import events
from textual.app import ComposeResult
from textual.binding import Binding
from textual.content import Content
from textual.css.query import NoMatches
from textual.errors import NoWidget
from textual.message import Message
from textual.widget import Widget
from textual.widgets import Static

from .copy_as_types import CopyAsRow
from .copy_panel_mixin import CopyPanelMixin
from .gate_action_runner import gate_keymap_keys
from .gate_copy_items import (
    GATE_COPY_KEY,
    GATE_VALUE_KEY_POOL,
    GateCopySnapshot,
    build_gate_copy_context,
    build_gate_copy_cue,
    gate_copied_texts,
    gate_copy_toast_label,
    join_gate_notes,
)
from .gate_copy_modal import GateCopyModal
from .gate_notes_view import GateNotesView
from .question_copy_items import allocate_copy_keys, snippet_toast_label
from .question_copy_shelf import QuestionCopyShelf

if TYPE_CHECKING:
    from .custom_gate_modal import CustomGateModalData

# ``Enter`` and the reviewer's gate keys are priority bindings. An ordinary
# ``y`` would lose the race to them, so a fast ``y`` ``Enter`` would submit.
GATE_COPY_BINDING = Binding(
    GATE_COPY_KEY, "open_copy_panel", "Copy…", show=False, priority=True
)


class _GateCopyCue(Static, can_focus=False):
    """One clickable line that says how many values the panel would offer."""

    ALLOW_SELECT = False

    class Pressed(Message, namespace="gate_copy_cue"):
        """The reviewer clicked the cue."""

    def on_click(self, event: events.Click) -> None:
        event.stop()
        self.post_message(self.Pressed())


class GateCopyingMixin(CopyPanelMixin):
    """Open the copy panel over a gate without touching the gate itself."""

    COPY_TASK_NAME = "sase-copy-gate-panel"

    if TYPE_CHECKING:
        _data: CustomGateModalData

    def _init_gate_copying(self, keymaps: object, bundle_key: str | None) -> None:
        self._copy_bundle_key = bundle_key
        self._local_copied_texts = set()
        # A reviewer who bound ``y`` to a gate action keeps it. The cue still
        # opens the panel with a click, so only the key hints go away.
        self._gate_copy_key = (
            None if GATE_COPY_KEY in gate_keymap_keys(keymaps) else GATE_COPY_KEY
        )
        self._gate_preview_text = self._data.preview_text
        self._gate_preview_blocked = self._data.preview_copy_blocked

    def _gate_copy_bindings(self) -> list[Binding]:
        """Return the copy binding, or nothing when the reviewer owns ``y``."""
        return [] if self._gate_copy_key is None else [GATE_COPY_BINDING]

    def _gate_copy_hint(self) -> str:
        """Return the footer hint for the copy key, when it is bound."""
        return "" if self._gate_copy_key is None else f"{self._gate_copy_key} copy  "

    def _gate_copy_cue(self) -> Content | None:
        return build_gate_copy_cue(
            self._gate_copy_key,
            snippets=len(self._data.copy_snippets),
            unavailable=self._data.copy_unavailable,
            found=len(self._data.copy_candidates),
        )

    def _compose_gate_notes(self) -> ComposeResult:
        """Yield the notes with every copyable value marked where it occurs."""
        yield GateNotesView(
            self._data.notes,
            declared=[item.text for item in self._data.copy_snippets],
            found=[item.text for item in self._data.copy_candidates],
            copied=self._copied_texts(),
            id="custom-gate-notes",
            classes=None if self._gate_copy_cue() is None else "-has-copy-cue",
        )

    def _compose_gate_copy_cue(self) -> ComposeResult:
        """Yield the cue under Context, then the list of declared snippets."""
        cue = self._gate_copy_cue()
        if cue is None:
            return
        snippets = self._data.copy_snippets
        yield _GateCopyCue(
            cue,
            id="custom-gate-copy-cue",
            classes="-has-shelf" if snippets else None,
        )
        if snippets:
            # A bare digit answers the gate, so pills print the whole chord.
            yield QuestionCopyShelf(
                direct=False,
                show_keys=self._gate_copy_key is not None,
                id="custom-gate-copy-shelf",
            )

    def _show_gate_copy_shelf(self) -> None:
        """Fill the mounted snippet list, or repaint what it marks as copied."""
        try:
            shelf = self.query_one("#custom-gate-copy-shelf", QuestionCopyShelf)
        except NoMatches:
            return
        snippets = self._data.copy_snippets
        keys = allocate_copy_keys(len(snippets), GATE_VALUE_KEY_POOL)
        # The cue above already counts unavailable entries.
        shelf.show_items(
            tuple(zip(keys, snippets, strict=True)), self._copied_texts(), 0
        )

    def _copied_texts_changed(self, texts: set[str], *, flash: bool) -> None:
        """Repaint the notes and the snippet list from all copied values."""
        try:
            self.query_one(GateNotesView).set_copied(self._copied_texts())
        except NoMatches:
            # Dismissal can detach the notes before a late delivery reports.
            return
        self._show_gate_copy_shelf()
        if flash:
            for shelf in self.query(QuestionCopyShelf):
                shelf.flash(texts)

    def _keep_reviewed_preview(self, content: str) -> None:
        """Make ``p`` copy the complete text the pane shows after an edit."""
        self._gate_preview_text = content
        self._gate_preview_blocked = None

    def get_focusable_widget_at(self, x: int, y: int) -> Widget | None:
        """Leave focus on the current decision when a copy target is pressed.

        The cue and the snippet cards are not focusable, so Textual would
        otherwise focus the scroll area around them and the highlighted
        decision would be lost.
        """
        try:
            widget, _region = self.get_widget_at(x, y)
        except NoWidget:
            return None
        if any(
            isinstance(node, (_GateCopyCue, QuestionCopyShelf))
            for node in widget.ancestors_with_self
        ):
            return None
        return super().get_focusable_widget_at(x, y)

    def on_gate_copy_cue_pressed(self, event: _GateCopyCue.Pressed) -> None:
        event.stop()
        self.action_open_copy_panel()

    def on_question_copy_shelf_snippet_clicked(
        self, event: QuestionCopyShelf.SnippetClicked
    ) -> None:
        """Copy the clicked snippet and leave everything else as it was."""
        event.stop()
        snippets = self._data.copy_snippets
        if self._copy_blocked() or not 0 <= event.index < len(snippets):
            return
        item = snippets[event.index]
        self._deliver_copy(item.text, snippet_toast_label(item), {item.text})

    def action_open_copy_panel(self) -> None:
        """Open the copy-from-gate panel; the gate keeps waiting underneath."""
        if self._copy_blocked():
            return
        snapshot = GateCopySnapshot(
            headline=self._data.gate_title or self._data.title,
            notes_text=join_gate_notes(self._data.notes),
            snippets=self._data.copy_snippets,
            unavailable=self._data.copy_unavailable,
            found=self._data.copy_candidates,
            preview_name=self._data.preview_name,
            preview_text=self._gate_preview_text,
            preview_blocked=self._gate_preview_blocked,
            copied_texts=frozenset(self._copied_texts()),
        )

        def dispatch(row: CopyAsRow) -> None:
            self._deliver_copy(
                row.value if row.value is not None else row.preview,
                gate_copy_toast_label(row, snapshot),
                gate_copied_texts(row, snapshot),
            )

        self._push_copy_panel(
            GateCopyModal(build_gate_copy_context(snapshot)), dispatch
        )


__all__ = ["GATE_COPY_BINDING", "GateCopyingMixin"]
