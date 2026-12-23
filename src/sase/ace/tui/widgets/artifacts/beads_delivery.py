"""Load how far a bead's changes got, off the event loop, for the shown bead."""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING

from sase.bead.changes.delivery import BeadDelivery, load_bead_delivery
from sase.bead.model import Issue

from ...util.pump_tasks import spawn_pump_free_task
from .beads_data_sources import project_beads_dir
from .beads_list import BeadRow

if TYPE_CHECKING:
    from .beads_navigation_detail import BeadsNavigationDetailMixin


class BeadDeliveryLoader:
    """Remember what was loaded for each bead, and keep the shown one current.

    An agent's read changes no bead, so nothing else tells the pane to look
    again: every detail update and refresh tick asks once more.
    """

    def __init__(self, pane: BeadsNavigationDetailMixin) -> None:
        self._pane = pane
        self._loaded: dict[tuple[str, str], BeadDelivery] = {}
        self._running = False
        self._again = False

    def known(self, row: BeadRow) -> BeadDelivery | None:
        """Return what was last loaded for *row*, without any I/O."""
        return self._loaded.get((row.project, row.issue.id))

    def refresh(self) -> None:
        """Look at the selected bead again; at most one load runs at a time."""
        if not self._pane.artifacts_active or self._pane.selected_row() is None:
            return
        if self._running:
            self._again = True
            return
        self._running = True
        task = spawn_pump_free_task(
            self._pane,
            self._load(),
            name="sase-artifacts-beads-delivery",
            registry_attr="_beads_delivery_tasks",
        )
        if task is None:
            self._running = False

    async def _load(self) -> None:
        try:
            while (row := self._pane.selected_row()) is not None:
                self._again = False
                delivery = await asyncio.to_thread(_load, row.project, row.issue)
                changed = delivery != (self.known(row) or BeadDelivery())
                self._loaded[(row.project, row.issue.id)] = delivery
                # The selection may have moved while the thread was reading.
                current = self._pane.selected_row()
                if (
                    changed
                    and current is not None
                    and self._pane.is_mounted
                    and (current.project, current.issue.id)
                    == (row.project, row.issue.id)
                ):
                    self._pane.show_detail_body(current)
                if not self._again or not self._pane.artifacts_active:
                    return
        finally:
            self._running = False


def _load(project: str, issue: Issue) -> BeadDelivery:
    beads_dir = project_beads_dir(project)
    return BeadDelivery() if beads_dir is None else load_bead_delivery(beads_dir, issue)


__all__ = ["BeadDeliveryLoader"]
