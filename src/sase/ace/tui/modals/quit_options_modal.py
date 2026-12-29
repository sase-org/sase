"""Quit / restart options modal."""

from __future__ import annotations

from typing import Literal

from rich.markup import escape
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Container, Vertical
from textual.screen import ModalScreen
from textual.widgets import Label, Static

from sase.reboot.preview_models import reboot_host

type QuitOption = Literal[
    "quit_stop_axe", "restart_tui", "restart_tui_and_axe", "reboot"
]


class QuitOptionsModal(ModalScreen[QuitOption | None]):
    """Single-key chooser for leaving the current sase's TUI session."""

    BINDINGS = [
        Binding("1", "choose_quit_stop_axe", "Quit & Stop scheduler", show=False),
        Binding("s", "choose_quit_stop_axe", "Quit & Stop scheduler", show=False),
        Binding("2", "choose_restart_tui", "Restart TUI", show=False),
        Binding("r", "choose_restart_tui", "Restart TUI", show=False),
        Binding(
            "3",
            "choose_restart_tui_and_axe",
            "Restart TUI & service host",
            show=False,
        ),
        Binding(
            "a",
            "choose_restart_tui_and_axe",
            "Restart TUI & service host",
            show=False,
        ),
        Binding("4,b", "choose_reboot", "Preview reboot", show=False),
        Binding("escape", "cancel", "Cancel", show=False),
        Binding("q", "cancel", "Cancel", show=False),
    ]

    def __init__(self, *, tui_task_count: int = 0) -> None:
        super().__init__()
        self._tui_task_count = max(0, tui_task_count)

    def compose(self) -> ComposeResult:
        with Container(
            id="quit-options-container",
            classes="duration-choice-container",
        ):
            with Vertical(
                id="quit-options-body",
                classes="duration-choice-body",
            ):
                yield Label(
                    "Quit sase's TUI",
                    id="quit-options-title",
                    classes="duration-choice-title",
                )
                yield Static(
                    self._render_choice(
                        "1",
                        "s",
                        f"Quit & Stop {self._stop_target}",
                        f"Stop the {self._stop_target} and exit.",
                    ),
                    classes=(
                        "quit-options-row duration-choice-row "
                        "duration-choice-tone-primary"
                    ),
                )
                yield Static(
                    self._render_choice(
                        "2",
                        "r",
                        "Restart TUI",
                        "Reopen the TUI. The service host keeps running.",
                    ),
                    classes=(
                        "quit-options-row duration-choice-row "
                        "duration-choice-tone-primary"
                    ),
                )
                yield Static(
                    self._render_choice(
                        "3",
                        "a",
                        "Restart TUI & service host",
                        "Reopen the TUI and restart the service host.",
                    ),
                    classes=(
                        "quit-options-row duration-choice-row "
                        "duration-choice-tone-accent"
                    ),
                )
                yield Static(
                    self._render_choice(
                        "4",
                        "b",
                        f"Reboot {escape(reboot_host())}…",
                        "Shows what happens to each agent first.",
                    ),
                    classes="quit-options-row duration-choice-row duration-choice-tone-accent",
                )
                if self._tui_task_count > 0:
                    yield Static(
                        self._warning_text(),
                        classes=(
                            "quit-options-warning duration-choice-row "
                            "duration-choice-tone-accent"
                        ),
                    )
                yield Static(
                    "",
                    classes="quit-options-spacer duration-choice-spacer",
                )
                yield Static(
                    "  [dim]Press a number or letter to choose · esc cancel[/]",
                    classes="quit-options-row duration-choice-row",
                )

    @property
    def _stop_target(self) -> str:
        return "Scheduler"

    @staticmethod
    def _render_choice(
        key: str,
        alternate_key: str,
        title: str,
        subtitle: str,
    ) -> str:
        return (
            f"  [bold]{key}[/]/[bold]{alternate_key}[/] "
            f" [bold]{title}[/]\n      [dim]{subtitle}[/]"
        )

    def _warning_text(self) -> str:
        noun = "TUI task" if self._tui_task_count == 1 else "TUI tasks"
        return f"  {self._tui_task_count} {noun} will be interrupted."

    def action_choose_quit_stop_axe(self) -> None:
        """Quit and stop the scheduler."""
        self.dismiss("quit_stop_axe")

    def action_choose_restart_tui(self) -> None:
        """Restart the TUI without touching the service host."""
        self.dismiss("restart_tui")

    def action_choose_restart_tui_and_axe(self) -> None:
        """Restart the TUI and restart the service host on startup."""
        self.dismiss("restart_tui_and_axe")

    def action_choose_reboot(self) -> None:
        """Preview the machine reboot."""
        self.dismiss("reboot")

    def action_cancel(self) -> None:
        """Close without taking action."""
        self.dismiss(None)


__all__ = ["QuitOption", "QuitOptionsModal"]
