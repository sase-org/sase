"""Launch Control's pacing card and confirmed hand over."""

from __future__ import annotations

from typing import TYPE_CHECKING, Literal

from rich.text import Text
from textual.app import ComposeResult
from textual.containers import Container, VerticalScroll
from textual.screen import ModalScreen
from textual.widgets import Static
from textual.worker import Worker, WorkerState

from sase.config import ConfigEditOp, EditPlanResult

from .models_panel_edit import AliasEditPreviewModal
from .models_panel_edit_helpers import AliasEditOutcome, plan_user_base_edit
from .models_panel_pacing_state import PacingSnapshot, apply_hand_over, override_label

if TYPE_CHECKING:
    from .models_panel_provider_state import ProviderRoutingSnapshot

    _MixinBase = ModalScreen
else:
    _MixinBase = object

_ENABLED_PATH = "llm_provider.pacing.enabled"
_CardResult = Literal["toggle", "refresh"]


class _PacingEditPreviewModal(AliasEditPreviewModal):
    """Share the effort preview's target layer, diff, write and chezmoi apply."""

    def __init__(self, enabled: bool) -> None:
        super().__init__(
            "usage pacing",
            ConfigEditOp.set_value(enabled),
            path=_ENABLED_PATH,
            target_kind="Launch Setting",
            target_label="usage pacing",
        )

    def _plan_edit(self) -> EditPlanResult:
        return plan_user_base_edit(_ENABLED_PATH, self._op)


class _PacingCard(ModalScreen[_CardResult | None]):
    """Show a fixed set of changes from preview through confirmation."""

    BINDINGS = [
        ("escape,q,n", "cancel", "Cancel"),
        ("t", "toggle_pacing", "Turn pacing on or off"),
        ("O", "hand_over", "Hand over"),
        ("y", "confirm", "Confirm"),
    ]
    DEFAULT_CSS = """
    _PacingCard { align: center middle; }
    _PacingCard > Container {
        width: 74; max-width: 95%; height: auto; max-height: 95%;
        border: double $primary; background: $surface; padding: 1 2;
    }
    _PacingCard VerticalScroll { height: auto; max-height: 70vh; }
    _PacingCard #pacing-hints { margin-top: 1; color: $text-muted; }
    """

    def __init__(self, pacing: PacingSnapshot, *, confirm: bool = False) -> None:
        super().__init__()
        self._pacing = pacing
        self._confirming = confirm
        self._worker: Worker[None] | None = None

    def compose(self) -> ComposeResult:
        with Container():
            with VerticalScroll():
                yield Static(self._body(), id="pacing-body")
            yield Static(self._hints(), id="pacing-hints")

    def _body(self) -> Text:
        pacing = self._pacing
        hand_over = pacing.hand_over
        if self._confirming:
            text = Text.assemble(("Hand over to usage pacing?\n", "bold cyan"))
            text.append("\nClear these temporary choices\n", style="bold white")
            for key, override in hand_over.overrides:
                text.append(
                    f"  {override_label(key)}  →  {override.raw_model}\n",
                    style="#D7AF87",
                )
            for record in hand_over.disables:
                text.append(f"  {record.provider} soft disable\n", style="#D7AF87")
            if hand_over.priority:
                text.append(
                    f"  {hand_over.priority.provider} provider priority\n",
                    style="#D7AF87",
                )
            text.append(
                "\nKeep hard and usage-limit disables, custom aliases and saved settings.",
                style="#B0B0B0",
            )
            return text
        text = Text.assemble(("Usage pacing  ", "bold cyan"))
        text.append(
            "on" if pacing.enabled else "off",
            style="bold green" if pacing.enabled else "dim",
        )
        order = "  ›  ".join(" = ".join(group) for group in pacing.prefer)
        text.append("\n\nPreference    ", style="bold white")
        text.append(order or "@xlarge order", style="#87D7FF")
        text.append("\nReserve       ", style="bold white")
        text.append(f"{pacing.reserve:g}% of each weekly allowance", style="#87D7FF")
        text.append(
            "\n\nSmaller tasks need more allowance to spare. The model is decided when the agent starts.",
            style="#B0B0B0",
        )
        if pacing.notice:
            text.append(f"\n\n{pacing.notice}", style="yellow")
        if hand_over.available:
            text.append("\n\nPacing is on but can't act: ", style="#FFAF5F")
            text.append(", ".join(hand_over.labels()), style="white")
        return text

    def _hints(self) -> str:
        if self._confirming:
            return "y=Clear listed choices   esc=Cancel"
        toggle = "off" if self._pacing.enabled else "on"
        hand_over = "   O=Hand over" if self._pacing.hand_over.available else ""
        return f"t=Turn {toggle}{hand_over}   esc=Back"

    def action_cancel(self) -> None:
        if self._worker is None:
            self.dismiss(None)

    def action_toggle_pacing(self) -> None:
        if not self._confirming:
            self.dismiss("toggle")

    def action_hand_over(self) -> None:
        if self._confirming or not self._pacing.hand_over.available:
            return
        self._confirming = True
        self.query_one("#pacing-body", Static).update(self._body())
        self.query_one("#pacing-hints", Static).update(self._hints())

    def action_confirm(self) -> None:
        if not self._confirming or self._worker is not None:
            return
        expected = self._pacing.hand_over
        self.query_one("#pacing-hints", Static).update("Handing over…")
        self._worker = self.run_worker(
            lambda: apply_hand_over(expected),
            thread=True,
            exit_on_error=False,
        )

    def on_worker_state_changed(self, event: Worker.StateChanged) -> None:
        if event.worker is not self._worker:
            return
        if event.state == WorkerState.ERROR:
            self.notify(
                f"Hand over incomplete. {event.worker.error}", severity="warning"
            )
        elif event.state != WorkerState.SUCCESS:
            return
        # Refresh even after an error. One store may already have changed.
        self.dismiss("refresh")


class ModelsPanelPacingMixin(_MixinBase):
    """Route pacing actions through the panel's existing workers and host."""

    if TYPE_CHECKING:
        _provider_snapshot: ProviderRoutingSnapshot
        _provider_snapshot_worker: Worker[ProviderRoutingSnapshot] | None
        _pacing_requested: bool
        _pending_edit_target_label: str
        _pending_edit_is_model_setting: bool
        _pending_edit_raw_model: str
        _pending_edit_keep: str

        def _highlighted_row_id(self) -> str | None: ...
        def _refresh_rows(self, *, keep: str | None = None) -> None: ...
        def _on_alias_edited(self, outcome: AliasEditOutcome | None) -> None: ...
        def _write_busy(self) -> bool: ...
        def _mark_changed(
            self,
            *,
            provider_routing_changed: bool = False,
            agents_refresh: str | None = None,
        ) -> None: ...

    def action_pacing(self) -> None:
        # The first paint uses a placeholder. A fast ",m P" must not offer
        # to turn pacing on when the real setting is already enabled.
        if self._provider_snapshot_worker is not None:
            self._pacing_requested = True
            return
        self._open_pacing(confirm=False)

    def action_hand_over(self) -> None:
        self._open_pacing(confirm=True)

    def _open_pacing(self, *, confirm: bool) -> None:
        if self._write_busy():
            return
        pacing = self._provider_snapshot.pacing
        if confirm and not pacing.hand_over.available:
            return

        def selected(result: _CardResult | None) -> None:
            if result == "refresh":
                self._mark_changed(provider_routing_changed=True)
                self._refresh_rows()
            elif result == "toggle":
                self._pending_edit_target_label = "usage pacing"
                self._pending_edit_is_model_setting = True
                self._pending_edit_raw_model = "off" if pacing.enabled else "on"
                self._pending_edit_keep = self._highlighted_row_id() or ""
                self.app.push_screen(
                    _PacingEditPreviewModal(not pacing.enabled),
                    callback=self._on_alias_edited,
                )

        self.app.push_screen(_PacingCard(pacing, confirm=confirm), callback=selected)
