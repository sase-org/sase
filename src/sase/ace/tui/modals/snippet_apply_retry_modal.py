"""One-key retry after a targeted chezmoi apply failure."""

from __future__ import annotations

from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Container
from textual.screen import ModalScreen
from textual.widgets import Static

APPLY_FAILED_LABEL = "Source saved · apply failed"


class SnippetApplyRetryModal(ModalScreen[bool]):
    """Tell the user source saved and offer ``r`` to retry chezmoi apply."""

    BINDINGS = [
        Binding("escape", "cancel", "Dismiss", show=False, priority=True),
        Binding("r", "retry", "Retry apply", show=False),
        Binding("enter", "retry", "Retry apply", show=False),
    ]

    def __init__(
        self,
        *,
        trigger: str,
        apply_target: str,
        error: str,
    ) -> None:
        super().__init__()
        self._trigger = trigger
        self._apply_target = apply_target
        self._error = error

    def compose(self) -> ComposeResult:
        with Container(id="snippet-apply-retry-container"):
            yield Static(APPLY_FAILED_LABEL, id="snippet-apply-retry-title")
            yield Static(self._message_text(), id="snippet-apply-retry-message")
            yield Static(
                "r retry apply  ·  esc dismiss",
                id="snippet-apply-retry-hints",
            )

    def action_retry(self) -> None:
        self.dismiss(True)

    def action_cancel(self) -> None:
        self.dismiss(False)

    def _message_text(self) -> str:
        detail = self._error.strip() or "targeted chezmoi apply failed"
        return (
            f"⇥ {self._trigger} is on disk. Apply {self._apply_target} failed: {detail}"
        )


__all__ = ["APPLY_FAILED_LABEL", "SnippetApplyRetryModal"]
