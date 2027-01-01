"""One-line editors for the custom approval modal's wait, capacity, and weight."""

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from textual.app import App, ComposeResult
from textual.containers import Container
from textual.screen import ModalScreen
from textual.widgets import Static

from sase.macro.queue_directive import (
    QueueCapacity,
    QueueCapacityMultiplier,
    validate_queue_weight,
)
from sase.wait_spec import WaitSpecError

from ..widgets.single_line_vim_text_area import SingleLineVimTextArea
from ._approve_options_format import canonical_capacity, canonical_wait_spec
from .approval_weight import display_weight


@dataclass(frozen=True)
class _WaitSpecInputResult:
    """Result from the wait-spec editor."""

    wait_spec: str | None


class _WaitSpecInput(SingleLineVimTextArea):
    """Single-line vim editor for approval wait specs."""


class _WaitSpecInputModal(ModalScreen[_WaitSpecInputResult | None]):
    """Modal for entering an optional approval wait spec."""

    BINDINGS = [
        ("escape", "cancel", "Cancel"),
    ]

    def __init__(self, initial: str | None = None) -> None:
        super().__init__()
        self.add_class("approval-wait-input-modal")
        self._initial = canonical_wait_spec(initial) or ""

    def compose(self) -> ComposeResult:
        with Container(id="approve-wait-container"):
            yield Static("[bold cyan]Wait For[/bold cyan]", id="approve-wait-title")
            yield Static(
                "Comma-separated agent names, turn=<agent>, bead=<id>, "
                "and hood=<name> entries.",
                id="approve-wait-hint",
            )
            yield _WaitSpecInput(
                self._initial,
                placeholder="agent.name, turn=other.agent, "
                "bead=sase-64.3, hood=sase-11l",
                id="approve-wait-input",
            )
            yield Static("", id="approve-wait-error")
            yield Static(
                "[green]enter[/green]=Confirm  "
                "[dim]blank clears[/dim]  "
                "[dim]esc esc[/dim]=Cancel",
                id="approve-wait-footer",
            )

    def on_mount(self) -> None:
        input_widget = self.query_one("#approve-wait-input", _WaitSpecInput)
        input_widget.focus()
        if self._initial:
            input_widget.cursor_location = input_widget.document.end
        input_widget._update_vim_mode_display()

    def on_single_line_vim_text_area_submitted(
        self, event: SingleLineVimTextArea.Submitted
    ) -> None:
        event.stop()
        text = event.value.strip()
        if not text:
            self.dismiss(_WaitSpecInputResult(None))
            return
        try:
            self.dismiss(_WaitSpecInputResult(canonical_wait_spec(text)))
        except WaitSpecError as exc:
            self.query_one("#approve-wait-error", Static).update(str(exc))
            self.notify(str(exc), severity="error")

    def action_cancel(self) -> None:
        self.dismiss(None)


@dataclass(frozen=True)
class _CapacityInputResult:
    """Result from the approval capacity editor."""

    capacity: QueueCapacity | None


@dataclass(frozen=True)
class _WeightInputResult:
    weight: float | None


class _QueueInputModal[T](ModalScreen[T | None]):
    """One-line editor shared by the two approval queue settings."""

    BINDINGS = [("escape", "cancel", "Cancel")]
    field: str
    hint: str

    def __init__(self, initial: float | QueueCapacityMultiplier | None = None) -> None:
        super().__init__()
        self.add_class("approval-capacity-input-modal")
        if isinstance(initial, QueueCapacityMultiplier):
            self._initial = str(initial)
        else:
            self._initial = "" if initial is None else display_weight(initial)

    def compose(self) -> ComposeResult:
        prefix = f"approve-{self.field}"
        with Container(id=f"{prefix}-container"):
            yield Static(
                f"[bold cyan]{self.field.title()}[/bold cyan]", id=f"{prefix}-title"
            )
            yield Static(self.hint, id=f"{prefix}-hint")
            yield SingleLineVimTextArea(
                self._initial, placeholder="Default", id=f"{prefix}-input"
            )
            yield Static("", id=f"{prefix}-error")
            yield Static(
                "[green]enter[/green]=Confirm  "
                "[dim]blank clears[/dim]  "
                "[dim]esc esc[/dim]=Cancel",
                id=f"{prefix}-footer",
            )

    def on_mount(self) -> None:
        input_widget = self.query_one(SingleLineVimTextArea)
        input_widget.focus()
        if self._initial:
            input_widget.cursor_location = input_widget.document.end
        input_widget._update_vim_mode_display()

    def _parse(self, text: str) -> T:
        raise NotImplementedError

    def on_single_line_vim_text_area_submitted(
        self, event: SingleLineVimTextArea.Submitted
    ) -> None:
        event.stop()
        try:
            self.dismiss(self._parse(event.value.strip()))
        except ValueError as exc:
            self.query_one(f"#approve-{self.field}-error", Static).update(str(exc))
            self.notify(str(exc), severity="error")

    def action_cancel(self) -> None:
        self.dismiss(None)


class _CapacityInputModal(_QueueInputModal[_CapacityInputResult]):
    field = "capacity"
    hint = (
        "Units, such as 3, or a multiple of this machine's limit, such as 0.6x. "
        "A budget of 1 runs weights of 1 or more alone. Blank keeps queue defaults."
    )

    def _parse(self, text: str) -> _CapacityInputResult:
        return _CapacityInputResult(canonical_capacity(text or None))


class _WeightInputModal(_QueueInputModal[_WeightInputResult]):
    field = "weight"
    hint = (
        "Units this launch holds while it runs. A planner weighs 1. "
        "Blank uses the default; 0 adds no load."
    )

    def _parse(self, text: str) -> _WeightInputResult:
        return _WeightInputResult(validate_queue_weight(text) if text else None)


def open_wait_spec_editor(
    app: App[Any],
    initial: str | None,
    on_submit: Callable[[str | None], None],
) -> None:
    """Edit a wait spec; cancelling leaves *on_submit* uncalled."""

    def on_dismiss(result: _WaitSpecInputResult | None) -> None:
        if result is not None:
            on_submit(result.wait_spec)

    app.push_screen(_WaitSpecInputModal(initial), on_dismiss)


def open_capacity_editor(
    app: App[Any],
    initial: QueueCapacity | None,
    on_submit: Callable[[QueueCapacity | None], None],
) -> None:
    """Edit a queue capacity; cancelling leaves *on_submit* uncalled."""

    def on_dismiss(result: _CapacityInputResult | None) -> None:
        if result is not None:
            on_submit(result.capacity)

    app.push_screen(_CapacityInputModal(initial), on_dismiss)


def open_weight_editor(
    app: App[Any],
    initial: float | None,
    on_submit: Callable[[float | None], None],
) -> None:
    """Edit a queue weight; cancelling leaves *on_submit* uncalled."""

    def on_dismiss(result: _WeightInputResult | None) -> None:
        if result is not None:
            on_submit(result.weight)

    app.push_screen(_WeightInputModal(initial), on_dismiss)
