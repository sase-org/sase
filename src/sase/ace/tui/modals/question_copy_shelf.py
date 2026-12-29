"""Copy shelf widget for declared snippets on the question and gate panes."""

from __future__ import annotations

from typing import Any

from textual.app import ComposeResult
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.content import Content
from textual.css.query import NoMatches
from textual.events import Click, Resize
from textual.message import Message
from textual.widgets import Static
from textual.widgets._toggle_button import ToggleButton

from sase.core.question_copy_facade import QuestionCopyItem

from .question_pane_cues import (
    KEYCAP_STYLE,
    SHELF_DIRECT_KEYS,
    TEAL,
    build_shelf_progress,
    build_shelf_title,
    shelf_is_stacked,
    shelf_label_column_width,
    shelf_pill_text,
    shelf_pill_width,
    shelf_value_display,
)

_FLASH_S = 0.8


class _QuestionCopyCard(Horizontal, can_focus=False):
    """One keyed snippet row in the Copy shelf."""

    def __init__(
        self,
        index: int,
        key: str,
        item: QuestionCopyItem,
        *,
        copied: bool,
        label_width: int,
        show_label: bool,
        direct: bool = SHELF_DIRECT_KEYS,
        classes: str | None = None,
    ) -> None:
        extra = ["question-copy-card"]
        if copied:
            extra.append("-copied")
        if not item.label:
            extra.append("-unlabeled")
        class_name = " ".join(part for part in (*extra, classes) if part)
        super().__init__(classes=class_name)
        self.item_index = index
        self.item_text = item.text
        self._key = key
        self._item = item
        self._copied = copied
        self._label_width = label_width
        self._show_label = show_label
        self._direct = direct
        self._flash_timer: Any = None

    def compose(self) -> ComposeResult:
        yield Static(self._pill_content(), markup=False, classes="question-copy-pill")
        with Vertical(classes="question-copy-body"):
            if self._show_label:
                label = Static(
                    self._label_content(),
                    markup=False,
                    classes="question-copy-label",
                )
                if self._label_width:
                    label.styles.width = self._label_width
                yield label
            yield Static(
                self._value_content(),
                markup=False,
                classes="question-copy-value",
            )
        yield Static(self._check_content(), markup=False, classes="question-copy-check")

    def on_click(self, event: Click) -> None:
        event.stop()
        self.post_message(QuestionCopyShelf.SnippetClicked(self.item_index))

    def set_copied_state(self, copied: bool) -> None:
        """Toggle copied classes and restyle existing children in place."""
        self._copied = copied
        self.set_class(copied, "-copied")
        if not self.is_mounted:
            return
        self.query_one(".question-copy-pill", Static).update(self._pill_content())
        if self._show_label:
            try:
                self.query_one(".question-copy-label", Static).update(
                    self._label_content()
                )
            except NoMatches:
                pass
        self.query_one(".question-copy-check", Static).update(self._check_content())

    def set_stacked(self, stacked: bool) -> None:
        """Let the label fill the stacked header, or restore the column width."""
        if not self._show_label or not self.is_mounted:
            return
        try:
            label = self.query_one(".question-copy-label", Static)
        except NoMatches:
            return
        label.styles.width = "auto" if stacked else self._label_width

    def flash(self) -> None:
        """Show the success flash for ``_FLASH_S`` seconds."""
        if not self.is_mounted:
            return
        self.add_class("-flash")
        if self._flash_timer is not None:
            try:
                self._flash_timer.stop()
            except Exception:
                pass
        self._flash_timer = self.set_timer(_FLASH_S, self._clear_flash)

    def _clear_flash(self) -> None:
        self._flash_timer = None
        if not self.is_mounted:
            return
        self.remove_class("-flash")

    def _pill_content(self) -> Content:
        inner = shelf_pill_text(self._key, self._direct)
        left = ToggleButton.BUTTON_LEFT
        right = ToggleButton.BUTTON_RIGHT
        if self._copied:
            return Content.styled(
                f"{left}{inner}{right}", "$text-success on $success-muted"
            )
        return Content.assemble(
            (left, TEAL),
            (inner, KEYCAP_STYLE),
            (right, TEAL),
        )

    def _label_content(self) -> Content:
        text = self._item.label or ""
        if not text:
            return Content("")
        if self._copied:
            return Content.styled(text, "$foreground-muted")
        return Content.styled(text, "bold $text")

    def _value_content(self) -> Content:
        shown, note = shelf_value_display(self.item_text)
        if note is None:
            return Content(shown)
        return Content.assemble(shown, "\n", (note, "dim"))

    def _check_content(self) -> Content:
        if self._copied:
            return Content.styled("✓", "$success")
        return Content(" ")


class QuestionCopyShelf(VerticalScroll, can_focus=False):
    """Scrollable shelf of every declared snippet for the current form.

    With *direct* keys a card's digit copies it at once, as on a question.
    Otherwise pills print the whole ``y`` chord. *show_keys* hides the pills
    when no key reaches a card and only a click copies it.
    """

    class SnippetClicked(Message):
        """A mouse click asked to copy one shelf card."""

        def __init__(self, index: int) -> None:
            super().__init__()
            self.index = index

    DEFAULT_CSS = """
    QuestionCopyShelf {
        height: auto;
        width: 100%;
        scrollbar-gutter: stable;
    }

    .question-copy-card {
        width: 100%;
        height: auto;
        min-height: 1;
        layout: horizontal;
    }

    .question-copy-card:hover {
        background: $boost;
    }

    .question-copy-card.-flash {
        background: $success 25%;
    }

    .question-copy-card.-flash:hover {
        background: $success 25%;
    }

    .question-copy-card > .question-copy-body {
        width: 1fr;
        height: auto;
        layout: horizontal;
    }

    QuestionCopyShelf.-stacked .question-copy-card > .question-copy-body {
        layout: vertical;
    }

    QuestionCopyShelf.-pill-3 .question-copy-pill {
        width: 3;
        height: auto;
    }

    QuestionCopyShelf.-pill-4 .question-copy-pill {
        width: 4;
        height: auto;
    }

    QuestionCopyShelf.-no-pills .question-copy-pill {
        display: none;
    }

    .question-copy-label {
        height: auto;
        text-wrap: wrap;
        padding-right: 1;
    }

    .question-copy-value {
        width: 1fr;
        height: auto;
        padding: 0 1;
        text-wrap: wrap;
    }

    QuestionCopyShelf.-stacked .question-copy-value {
        width: 100%;
        padding-left: 4;
    }

    QuestionCopyShelf.-stacked .question-copy-card.-unlabeled .question-copy-value {
        padding-left: 1;
    }

    .question-copy-card.-zebra-a .question-copy-value {
        background: $foreground 5%;
    }

    .question-copy-card.-zebra-b .question-copy-value {
        background: $foreground 9%;
    }

    .question-copy-check {
        width: 2;
        height: auto;
        content-align: right middle;
    }

    .question-copy-unavailable {
        height: auto;
        padding: 0 1;
        color: $warning;
    }
    """

    def __init__(
        self,
        *,
        direct: bool = SHELF_DIRECT_KEYS,
        show_keys: bool = True,
        **kwargs: Any,
    ) -> None:
        super().__init__(**kwargs)
        self.display = False
        self._direct = direct
        self._show_keys = show_keys
        self.set_class(not show_keys, "-no-pills")
        self._signature: tuple[tuple[str, str, str | None], ...] | None = None
        self._keyed_items: tuple[tuple[str, QuestionCopyItem], ...] = ()
        self._copied: frozenset[str] = frozenset()
        self._unavailable = 0

    def on_resize(self, event: Resize) -> None:
        del event
        self._refresh_chrome()
        self._refresh_layout()

    def show_items(
        self,
        keyed_items: tuple[tuple[str, QuestionCopyItem], ...],
        copied: frozenset[str] | set[str],
        unavailable: int,
    ) -> None:
        """Rebuild or restyle the shelf for the current question."""
        copied_set = frozenset(copied)
        if not keyed_items and unavailable <= 0:
            self._signature = None
            self._keyed_items = ()
            self._copied = copied_set
            self._unavailable = 0
            self.display = False
            return
        self.display = True
        signature = tuple((key, item.text, item.label) for key, item in keyed_items)
        same = signature == self._signature and unavailable == self._unavailable
        self._keyed_items = keyed_items
        self._copied = copied_set
        self._unavailable = unavailable
        self._signature = signature
        if same:
            if keyed_items:
                self.set_copied(copied_set)
            else:
                self._refresh_chrome()
            self._refresh_layout()
            return
        self._rebuild_cards()
        self._refresh_chrome()
        self._refresh_layout()

    def set_copied(self, copied: frozenset[str] | set[str]) -> None:
        """Update copied state on existing cards without remounting."""
        self._copied = frozenset(copied)
        for card in self.query(_QuestionCopyCard):
            card.set_copied_state(card.item_text in self._copied)
        self._refresh_chrome()

    def flash(self, texts: frozenset[str] | set[str]) -> None:
        """Flash every mounted card whose text was just copied."""
        wanted = set(texts)
        for card in self.query(_QuestionCopyCard):
            if card.item_text in wanted:
                card.flash()

    def _content_width(self) -> int:
        return max(0, self.size.width - 2)

    def _refresh_chrome(self) -> None:
        if not self.display:
            return
        self.border_title = build_shelf_title(
            self._content_width(), direct=self._direct
        )
        copied_count = sum(
            1 for _, item in self._keyed_items if item.text in self._copied
        )
        self.border_subtitle = build_shelf_progress(
            len(self._keyed_items), copied_count, self._unavailable
        )

    def _refresh_layout(self) -> None:
        if not self.display:
            return
        keys = tuple(key for key, _ in self._keyed_items)
        pill_width = (
            shelf_pill_width(keys, direct=self._direct) if self._show_keys else 0
        )
        label_width = shelf_label_column_width(
            tuple(item.label for _, item in self._keyed_items)
        )
        stacked = shelf_is_stacked(self._content_width(), label_width, pill_width)
        self.set_class(stacked, "-stacked")
        self.set_class(pill_width == 4, "-pill-4")
        self.set_class(pill_width == 3, "-pill-3")
        for card in self.query(_QuestionCopyCard):
            card.set_stacked(stacked)

    def _rebuild_cards(self) -> None:
        self.remove_children()
        if not self._keyed_items:
            n = self._unavailable
            noun = "snippet" if n == 1 else "snippets"
            self.mount(
                Static(
                    Content.styled(
                        f"⚠ {n} {noun} unavailable — malformed copy metadata",
                        "$warning",
                    ),
                    markup=False,
                    classes="question-copy-unavailable",
                )
            )
            return
        labels = tuple(item.label for _, item in self._keyed_items)
        label_width = shelf_label_column_width(labels)
        show_label = label_width > 0
        self.set_class(not show_label, "-no-labels")
        cards = [
            _QuestionCopyCard(
                index,
                key,
                item,
                copied=item.text in self._copied,
                label_width=label_width,
                show_label=show_label,
                direct=self._direct,
                classes="-zebra-a" if index % 2 == 0 else "-zebra-b",
            )
            for index, (key, item) in enumerate(self._keyed_items)
        ]
        self.mount(*cards)


__all__ = ["QuestionCopyShelf"]
