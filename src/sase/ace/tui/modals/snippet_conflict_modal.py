"""Stale-digest conflict recovery that keeps the user's snippet draft."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

from rich.syntax import Syntax
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Container, VerticalScroll
from textual.screen import ModalScreen
from textual.widgets import Static

from .snippet_scope_ux import SCOPE_GLOBAL, scope_label

SnippetConflictChoice = Literal["reload", "retry"]


@dataclass(frozen=True, slots=True)
class SnippetConflictState:
    """Facts needed to review a stale-digest snippet write."""

    path: str
    trigger: str
    draft_body: str
    draft_scope: str = SCOPE_GLOBAL
    disk_body: str | None = None
    disk_digest: str = ""
    unified_diff: str = ""
    caret: tuple[int, int] | None = None


class SnippetConflictModal(ModalScreen[SnippetConflictChoice | None]):
    """Offer Reload or Review diff without dropping the user's draft."""

    BINDINGS = [
        Binding("escape", "cancel", "Cancel", show=False, priority=True),
        Binding("r", "reload", "Reload", show=False),
        Binding("d", "review", "Review diff", show=False),
        Binding("enter", "retry", "Retry", show=False),
        Binding("ctrl+d", "scroll_down", "Scroll down", show=False),
        Binding("ctrl+u", "scroll_up", "Scroll up", show=False),
    ]

    def __init__(self, state: SnippetConflictState) -> None:
        super().__init__()
        self._state = state
        self._reviewing = False

    def compose(self) -> ComposeResult:
        with Container(id="snippet-conflict-container"):
            yield Static(self._title_text(), id="snippet-conflict-title")
            yield Static(self._message_text(), id="snippet-conflict-message")
            with VerticalScroll(id="snippet-conflict-diff-scroll"):
                yield Static("", id="snippet-conflict-diff", markup=False)
            yield Static(self._hints_text(), id="snippet-conflict-hints")

    def on_mount(self) -> None:
        self._refresh()

    def action_cancel(self) -> None:
        if self._reviewing:
            self._reviewing = False
            self._refresh()
            return
        self.dismiss(None)

    def action_reload(self) -> None:
        self.dismiss("reload")

    def action_review(self) -> None:
        self._reviewing = True
        self._refresh()

    def action_retry(self) -> None:
        if not self._reviewing:
            return
        self.dismiss("retry")

    def action_scroll_down(self) -> None:
        scroll = self.query_one("#snippet-conflict-diff-scroll", VerticalScroll)
        scroll.scroll_relative(
            y=max(1, scroll.scrollable_content_region.height // 2),
            animate=False,
        )

    def action_scroll_up(self) -> None:
        scroll = self.query_one("#snippet-conflict-diff-scroll", VerticalScroll)
        scroll.scroll_relative(
            y=-max(1, scroll.scrollable_content_region.height // 2),
            animate=False,
        )

    def _refresh(self) -> None:
        self.query_one("#snippet-conflict-title", Static).update(self._title_text())
        self.query_one("#snippet-conflict-message", Static).update(self._message_text())
        diff = self.query_one("#snippet-conflict-diff", Static)
        scroll = self.query_one("#snippet-conflict-diff-scroll", VerticalScroll)
        if self._reviewing:
            scroll.display = True
            payload = self._state.unified_diff or "(no changes)\n"
            diff.update(Syntax(payload, "diff", theme="ansi_dark", word_wrap=False))
        else:
            scroll.display = False
            diff.update("")
        self.query_one("#snippet-conflict-hints", Static).update(self._hints_text())

    def _title_text(self) -> str:
        if self._reviewing:
            return f"Review conflict ⇥ {self._state.trigger}"
        return "Snippet config changed"

    def _message_text(self) -> str:
        path = self._state.path or "the snippet config"
        scope = scope_label(self._state.draft_scope)
        if self._reviewing:
            return (
                f"Draft ⇥ {self._state.trigger} ({scope}) is kept. "
                f"Diff is disk versus your draft at {path}."
            )
        return (
            f"{path} changed on disk. Your draft body, caret, and Scope "
            f"({scope}) are kept."
        )

    def _hints_text(self) -> str:
        if self._reviewing:
            return "r reload  ·  enter retry with fresh digest  ·  esc back  ·  ^d/^u scroll"
        return "r reload  ·  d review diff  ·  esc keep draft"


__all__ = [
    "SnippetConflictChoice",
    "SnippetConflictModal",
    "SnippetConflictState",
]
