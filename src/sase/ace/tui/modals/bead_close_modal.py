"""Close-with-reason modal for beads."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable
from dataclasses import dataclass
from typing import TYPE_CHECKING

from textual import on
from textual.app import ComposeResult
from textual.containers import Container, Horizontal
from textual.screen import ModalScreen
from textual.widgets import Button, Checkbox, Input, Label, Select, Static, TextArea

from sase.bead.model import Issue, IssueType, Resolution

from ._box_checkbox import BoxCheckbox

if TYPE_CHECKING:
    from sase.agent.bead_stop.report import BeadAgentsReport

_LOOKING = "Looking for the agents this would stop…"

_logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class BeadCloseResult:
    resolution: str
    reason: str
    note: str | None
    force: bool
    keep_agents: bool = False


class BeadCloseModal(ModalScreen[BeadCloseResult | None]):
    """Collect the full close contract and preview blocking descendants."""

    BINDINGS = [("escape", "cancel", "Cancel"), ("ctrl+s", "save", "Close")]

    def __init__(
        self,
        issue: Issue,
        *,
        unclosed_descendants: tuple[str, ...] = (),
        find_agents: Callable[[], BeadAgentsReport] | None = None,
    ) -> None:
        """Ask how to close *issue*.

        *find_agents* returns whom canceling it would stop. It blocks, so it runs
        in a thread, and only once canceling is chosen.
        """
        super().__init__()
        self.issue = issue
        self.unclosed_descendants = unclosed_descendants
        self.find_agents = find_agents
        self._agents: BeadAgentsReport | None = None
        self._looking = False
        self._looked = False

    def compose(self) -> ComposeResult:
        descendants = self.unclosed_descendants
        with Container(id="bead-close-container", classes="bead-modal-container"):
            yield Label(f"Close bead · {self.issue.id}", classes="bead-modal-title")
            if descendants:
                yield Static(
                    "Unclosed descendants (normal close will be rejected):\n"
                    + "\n".join(f"• {bead_id}" for bead_id in descendants),
                    id="bead-close-descendants",
                    classes="bead-modal-warning",
                )
            if self.issue.issue_type is IssueType.PLAN:
                yield Static(
                    "Warning: this epic may have active phase or land agents.",
                    id="bead-close-warning",
                    classes="bead-modal-warning",
                )
            elif self.issue.issue_type is IssueType.PHASE and (
                self.issue.assignee or self.issue.status.value == "in_progress"
            ):
                yield Static(
                    "Warning: an agent may currently be working this phase.",
                    id="bead-close-warning",
                    classes="bead-modal-warning",
                )
            yield Label("Resolution", classes="bead-modal-label")
            yield Select(
                [(resolution.value, resolution.value) for resolution in Resolution],
                value=Resolution.DONE.value,
                allow_blank=False,
                id="bead-close-resolution",
            )
            yield BoxCheckbox("Keep its agents running", id="bead-close-keep-agents")
            yield Static(id="bead-close-agents", markup=False)
            yield Label("Reason (required)", classes="bead-modal-label")
            yield Input(id="bead-close-reason")
            yield Label("Optional note", classes="bead-modal-label")
            yield TextArea("", id="bead-close-note")
            yield BoxCheckbox(
                "Force-close all unclosed descendants",
                id="bead-close-force",
                disabled=not bool(descendants),
            )
            with Horizontal(classes="bead-modal-buttons"):
                yield Button("Close  Ctrl+S", id="bead-close-save", variant="error")
                yield Button("Cancel  Esc", id="bead-close-cancel")

    def on_mount(self) -> None:
        self._show_agents()
        self.query_one("#bead-close-reason", Input).focus()

    @on(Checkbox.Changed, "#bead-close-force")
    def _on_force_changed(self, event: Checkbox.Changed) -> None:
        if event.value:
            resolution = self.query_one("#bead-close-resolution", Select)
            if resolution.value == Resolution.DONE.value:
                resolution.value = Resolution.CANCELED.value

    @on(Select.Changed, "#bead-close-resolution")
    def _on_resolution_changed(self, event: Select.Changed) -> None:
        force = self.query_one("#bead-close-force", Checkbox)
        if force.value and event.value == Resolution.DONE.value:
            self.query_one(
                "#bead-close-resolution", Select
            ).value = Resolution.CANCELED.value
        if self._stops_agents and not self._looking and not self._looked:
            self._looking = True
            self.run_worker(self._look_for_agents(), exit_on_error=False)
        self._show_agents()

    @property
    def _stops_agents(self) -> bool:
        """Whether closing as chosen now stops the bead's agents."""
        resolution = self.query_one("#bead-close-resolution", Select).value
        return self.find_agents is not None and resolution == Resolution.CANCELED.value

    async def _look_for_agents(self) -> None:
        assert self.find_agents is not None
        try:
            self._agents = await asyncio.to_thread(self.find_agents)
        except Exception:  # noqa: BLE001 - closing never needs the answer.
            _logger.exception("Could not look for the agents of %s", self.issue.id)
        self._looking, self._looked = False, True
        self._show_agents()

    @on(Checkbox.Changed, "#bead-close-keep-agents")
    def _show_agents(self) -> None:
        """Offer to keep the agents, and say what happens to them otherwise."""
        from sase.bead.cancel_agents import cancel_preview

        keep = self.query_one("#bead-close-keep-agents", Checkbox)
        line = self.query_one("#bead-close-agents", Static)
        # With the setting off a cancel stops nobody, so there is no choice.
        off = self._agents is not None and self._agents.disabled
        shown = self._stops_agents and not off
        keep.display = line.display = shown
        for warning in self.query("#bead-close-warning"):
            # The line says more than that there may be an agent.
            warning.display = not shown
        line.update(
            cancel_preview(self._agents, keep_agents=keep.value)
            if self._looked
            else _LOOKING
        )

    @on(Button.Pressed)
    def _on_button_pressed(self, event: Button.Pressed) -> None:
        if event.button.id == "bead-close-save":
            self.action_save()
        else:
            self.action_cancel()

    def action_save(self) -> None:
        reason = self.query_one("#bead-close-reason", Input).value.strip()
        if not reason:
            self.notify("Closing a bead requires a reason", severity="error")
            return
        force = self.query_one("#bead-close-force", Checkbox).value
        resolution = str(self.query_one("#bead-close-resolution", Select).value)
        if force and resolution == Resolution.DONE.value:
            self.notify(
                "A forced close requires a non-done resolution", severity="error"
            )
            return
        note = self.query_one("#bead-close-note", TextArea).text.strip() or None
        keep_agents = (
            self._stops_agents
            and self.query_one("#bead-close-keep-agents", Checkbox).value
        )
        self.dismiss(BeadCloseResult(resolution, reason, note, force, keep_agents))

    def action_cancel(self) -> None:
        self.dismiss(None)


__all__ = ["BeadCloseModal", "BeadCloseResult"]
