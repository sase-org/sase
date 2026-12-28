"""Load what the snapshot does not hold about the shown bead, off the event loop."""

from __future__ import annotations

import asyncio
from typing import TYPE_CHECKING

from sase.bead.changes.delivery import BeadDelivery, load_bead_delivery
from sase.bead.model import Issue

from ...util.pump_tasks import spawn_pump_free_task
from .beads_data_sources import project_beads_dir
from .beads_list import BeadRow

if TYPE_CHECKING:
    from sase.axe.standing_detail import StandingDetail

    from .beads_navigation_detail import BeadsNavigationDetailMixin


class BeadDeliveryLoader:
    """Remember what was loaded for each bead, and keep the shown one current.

    An agent's read changes no bead, so nothing else tells the pane to look
    again: every detail update and refresh tick asks once more.
    """

    def __init__(self, pane: BeadsNavigationDetailMixin) -> None:
        self._pane = pane
        self._loaded: dict[tuple[str, str], BeadDelivery] = {}
        self._standing: dict[tuple[str, str], StandingDetail] = {}
        self._running = False
        self._again = False

    def known(self, row: BeadRow) -> BeadDelivery | None:
        """Return what was last loaded for *row*, without any I/O."""
        return self._loaded.get((row.project, row.issue.id))

    def known_standing(self, row: BeadRow) -> StandingDetail | None:
        """Return what was last loaded for the standing task in *row*."""
        return self._standing.get((row.project, row.issue.id))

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
                standing_changed = False
                if row.issue.task_type == "standing":
                    standing = await asyncio.to_thread(
                        _load_standing, row.project, row.issue
                    )
                    standing_changed = standing != self.known_standing(row)
                    if standing is not None:
                        self._standing[(row.project, row.issue.id)] = standing
                # The selection may have moved while the thread was reading.
                current = self._pane.selected_row()
                if (
                    (changed or standing_changed)
                    and current is not None
                    and self._pane.is_mounted
                    and (current.project, current.issue.id)
                    == (row.project, row.issue.id)
                ):
                    if standing_changed:
                        self._pane.show_detail_properties(current)
                    if changed:
                        self._pane.show_detail_body(current)
                if not self._again or not self._pane.artifacts_active:
                    return
        finally:
            self._running = False


def _load(project: str, issue: Issue) -> BeadDelivery:
    beads_dir = project_beads_dir(project)
    return BeadDelivery() if beads_dir is None else load_bead_delivery(beads_dir, issue)


def _load_standing(project: str, issue: Issue) -> StandingDetail | None:
    from sase.axe.standing_detail import load_standing_detail

    beads_dir = project_beads_dir(project)
    if beads_dir is None:
        return None
    try:
        return load_standing_detail(project, beads_dir, issue)
    except (KeyError, OSError, RuntimeError, ValueError):
        # The store changed under the snapshot. The next refresh tries again.
        return None


__all__ = ["BeadDeliveryLoader"]
