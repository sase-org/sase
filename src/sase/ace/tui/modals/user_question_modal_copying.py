"""Clipboard and copy-panel behavior for the user-question modal."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from sase.core.question_copy_facade import (
    QuestionCopyDisplay,
    detect_question_copy_candidates,
    display_question_copy_items,
)

from .copy_as_types import CopyAsRow
from .copy_panel_mixin import CopyPanelMixin
from .question_copy_items import (
    QuestionCopySnapshot,
    build_question_copy_context,
    marked_text_for_target,
    snippet_toast_label,
    toast_label_for_target,
)
from .question_copy_modal import QuestionCopyModal
from .question_copy_shelf import QuestionCopyShelf
from .question_pane_cues import (
    build_question_prose_text,
    pane_keys_for_items,
)


class UserQuestionCopyingMixin(CopyPanelMixin):
    """Open the copy panel and dispatch its rows through ordered delivery."""

    COPY_TASK_NAME = "sase-copy-question-panel"

    if TYPE_CHECKING:
        _questions: list[dict[str, Any]]
        _current_idx: int
        _input_mode: str | None

        def _save_current_answer(self) -> None: ...
        def _build_qa_markdown(self, include_copy_items: bool = ...) -> str: ...

    def _question_copied_texts(self) -> set[str]:
        """Return the live copied-text set for this question bundle."""
        return self._copied_texts()

    def _copy_blocked(self) -> bool:
        """Return True when digits/clicks must not copy (input or % copy mode)."""
        return bool(getattr(self, "_input_mode", None)) or super()._copy_blocked()

    def _copied_texts_changed(self, texts: set[str], *, flash: bool) -> None:
        """Repaint the prose chips and shelf, flashing just-copied cards."""
        self._refresh_question_pane_cues()
        if not flash:
            return
        try:
            shelf = self.query_one("#user-question-copy-shelf", QuestionCopyShelf)
            shelf.flash(texts)
        except Exception:
            return

    def _refresh_question_pane_cues(self) -> None:
        """Rebuild the prose chips and the Copy shelf.

        Every widget lookup is guarded so progress callbacks on a dismissed
        modal stay silent no-ops.
        """
        try:
            questions = self._questions
            idx = self._current_idx
        except AttributeError:
            return
        if not 0 <= idx < len(questions):
            return
        question = questions[idx]
        question_text = question.get("question", "") or ""
        try:
            display = display_question_copy_items(question)
        except Exception:
            display = QuestionCopyDisplay(items=(), unavailable=0)
        copied = self._question_copied_texts()
        try:
            from textual.widgets import Static

            prose = build_question_prose_text(
                question_text, display.items, frozenset(copied)
            )
            self.query_one("#user-question-text", Static).update(prose)  # type: ignore[attr-defined]
            keys = pane_keys_for_items(len(display.items))
            keyed_items = tuple(zip(keys, display.items, strict=True))
            shelf = self.query_one("#user-question-copy-shelf", QuestionCopyShelf)  # type: ignore[attr-defined]
            shelf.show_items(keyed_items, copied, display.unavailable)
        except Exception:
            return

    def _highlighted_question_option(self) -> tuple[str | None, str | None, bool]:
        """Return ``(label, description, is_other)`` for the highlighted option."""
        try:
            from textual.widgets import SelectionList

            sel_list = self.query_one("#user-question-options", SelectionList)  # type: ignore[attr-defined]
        except Exception:
            return None, None, False
        try:
            highlighted = sel_list.highlighted
        except Exception:
            highlighted = None
        if highlighted is None:
            return None, None, False
        try:
            option = sel_list.get_option_at_index(highlighted)
        except Exception:
            return None, None, False
        value = getattr(option, "value", None)
        if value == "__other__":
            return None, None, True
        if not isinstance(value, str):
            return None, None, False
        question = self._questions[self._current_idx]
        for opt in question.get("options", []):
            if opt.get("label") == value:
                desc = opt.get("description") or None
                return value, desc, False
        return value, None, False

    def _build_question_copy_snapshot(self) -> QuestionCopySnapshot:
        """Capture everything the copy panel needs for the current question."""
        question = self._questions[self._current_idx]
        display: QuestionCopyDisplay = display_question_copy_items(question)
        question_text = question.get("question", "") or ""
        detected = detect_question_copy_candidates(
            question_text, tuple(item.text for item in display.items)
        )
        label, desc, is_other = self._highlighted_question_option()
        qa_value = self._build_qa_markdown(include_copy_items=True)
        return QuestionCopySnapshot(
            question_index=self._current_idx,
            total_questions=len(self._questions),
            header=question.get("header", "") or "",
            question_text=question_text,
            highlighted_label=label,
            highlighted_description=desc,
            highlighted_is_other=is_other,
            has_options=bool(question.get("options")),
            items=display.items,
            unavailable=display.unavailable,
            copied_texts=frozenset(self._question_copied_texts()),
            qa_value=qa_value,
            detected_items=detected,
        )

    def action_open_copy_panel(self) -> None:
        """Open the copy-from-question panel for the current question."""
        if self._copy_blocked():
            return
        self._save_current_answer()
        snapshot = self._build_question_copy_snapshot()
        context = build_question_copy_context(snapshot)

        self._push_copy_panel(
            QuestionCopyModal(context),
            lambda row: self._dispatch_question_copy_row(row, snapshot),
        )

    def action_copy_snippet(self, index: int) -> None:
        """Copy declared snippet ``index`` (0-based) from a direct digit key."""
        if self._copy_blocked():
            return
        try:
            question = self._questions[self._current_idx]
            display = display_question_copy_items(question)
        except Exception:
            return
        if not 0 <= index < len(display.items):
            return
        item = display.items[index]
        self._deliver_copy(item.text, snippet_toast_label(item), {item.text})

    def on_question_copy_shelf_snippet_clicked(
        self, event: QuestionCopyShelf.SnippetClicked
    ) -> None:
        """Copy the clicked shelf card and return focus to the options list."""
        if self._copy_blocked():
            return
        try:
            question = self._questions[self._current_idx]
            display = display_question_copy_items(question)
        except Exception:
            return
        if not 0 <= event.index < len(display.items):
            return
        item = display.items[event.index]
        self._deliver_copy(item.text, snippet_toast_label(item), {item.text})
        try:
            from textual.widgets import SelectionList

            self.query_one("#user-question-options", SelectionList).focus()  # type: ignore[attr-defined]
        except Exception:
            pass

    def _dispatch_question_copy_row(
        self, row: CopyAsRow, snapshot: QuestionCopySnapshot
    ) -> None:
        """Copy one dismissed panel row through the ordered delivery seam."""
        value = row.value if row.value is not None else row.preview
        label = toast_label_for_target(row.target, snapshot, row)
        if row.target == "all":
            marked = {item.text for item in snapshot.items}
        else:
            marked = marked_text_for_target(row.target)
        self._deliver_copy(value, label, marked)


__all__ = ["UserQuestionCopyingMixin"]
