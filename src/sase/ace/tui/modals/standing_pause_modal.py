"""Ask why a standing task should stop starting agents."""

from __future__ import annotations

from textual import on
from textual.app import ComposeResult
from textual.containers import Container, Horizontal
from textual.screen import ModalScreen
from textual.widgets import Button, Input, Label, Static

from sase.bead.model import Issue


class StandingPauseModal(ModalScreen[str | None]):
    """Return the reason to pause with, or ``None`` to leave the task alone."""

    BINDINGS = [("escape", "cancel", "Cancel"), ("ctrl+s", "save", "Pause")]

    def __init__(self, issue: Issue) -> None:
        super().__init__()
        self.issue = issue

    def compose(self) -> ComposeResult:
        with Container(classes="bead-modal-container small"):
            yield Label(
                f"Pause standing task · {self.issue.id}", classes="bead-modal-title"
            )
            yield Static(self.issue.title, markup=False)
            yield Label("Reason (required)", classes="bead-modal-label")
            yield Input(id="standing-pause-reason")
            yield Label(
                "No new runs start until you resume it. An open run continues.",
                classes="bead-modal-label",
            )
            with Horizontal(classes="bead-modal-buttons"):
                yield Button(
                    "Pause  Enter", id="standing-pause-save", variant="warning"
                )
                yield Button("Cancel  Esc", id="standing-pause-cancel")

    def on_mount(self) -> None:
        self.query_one("#standing-pause-reason", Input).focus()

    @on(Button.Pressed, "#standing-pause-save")
    @on(Input.Submitted, "#standing-pause-reason")
    def action_save(self) -> None:
        reason = self.query_one("#standing-pause-reason", Input).value.strip()
        if not reason:
            self.notify("Pausing a standing task requires a reason", severity="error")
            return
        self.dismiss(reason)

    @on(Button.Pressed, "#standing-pause-cancel")
    def action_cancel(self) -> None:
        self.dismiss(None)


__all__ = ["StandingPauseModal"]
