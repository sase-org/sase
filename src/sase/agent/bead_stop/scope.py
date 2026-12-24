"""The canceled beads, every bead below them, and how each one is closed."""

from __future__ import annotations

import time
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any

from sase.agent.bead_cancel import bead_cancel_facts, bead_cancel_verdicts
from sase.agent.bead_stop.report import ElsewhereAgent

if TYPE_CHECKING:
    from sase.bead.model import Issue

#: Listing the whole store takes about this long. Asking for one bead's children
#: takes 40 ms, or 500 ms from a store whose read cache is cold.
_LISTING_SECONDS = 0.8

#: How the core would describe a cancel that a person is about to make. No event
#: has this ID, so no launch can have known of it.
_CANCEL_TO_COME = {
    "event_id": "cancel-to-come",
    "resolution": "canceled",
    "origin": "human",
    "keep_agents": False,
}


class BeadScopeError(Exception):
    """The bead store could not say what is canceled, so nothing may be stopped."""


@dataclass(frozen=True, slots=True)
class BeadScope:
    """The requested beads with everything below them, as the store has them now."""

    project: str
    beads_dir: Path
    beads: Mapping[str, Issue]
    close_facts: Any
    missing: tuple[str, ...] = ()
    """Requested beads that this copy of the store does not have."""

    def canceled_beads(self, *, by_person: bool = False) -> tuple[str, ...]:
        """Return the beads at or below a canceled one.

        *by_person* keeps those where the core rule stops an agent whose launch
        knew of no close, which leaves out cancels that stop nobody.
        """
        return tuple(
            verdict["key"]
            for verdict in self._verdicts()
            if verdict["verdict"] == "stop"
            or (not by_person and verdict["verdict"] != "not_covered")
        )

    def as_if_canceled(self, bead_ids: Iterable[str]) -> BeadScope:
        """Return this scope as it would be if a person canceled *bead_ids* now.

        The core rule then answers for a cancel that has not happened yet. A bead
        that is closed already stays as it is.
        """
        from sase.bead.model import Resolution, Status

        now = datetime.now(UTC).isoformat()
        beads = dict(self.beads)
        for bead_id in bead_ids:
            bead = beads.get(bead_id)
            if bead is not None and bead.status is not Status.CLOSED:
                beads[bead_id] = replace(
                    bead,
                    status=Status.CLOSED,
                    resolution=Resolution.CANCELED,
                    closed_at=now,
                )
        close_facts = [
            fact
            if beads.get(fact["issue_id"]) is self.beads.get(fact["issue_id"])
            else {**fact, "close": dict(_CANCEL_TO_COME)}
            for fact in self.close_facts
        ]
        return replace(self, beads=beads, close_facts=close_facts)

    def open_below_a_cancel(self) -> dict[str, Mapping[str, Any]]:
        """Return the core rule's verdict for each open bead that a person's
        cancel covers. Canceling closes what is open, so these came later."""
        from sase.bead.model import Status

        return {
            verdict["key"]: verdict
            for verdict in self._verdicts()
            if verdict["verdict"] == "stop"
            and self.beads[verdict["key"]].status is not Status.CLOSED
        }

    def at_and_below(self, bead_id: str) -> frozenset[str]:
        """Return *bead_id* and every bead below it."""
        children: dict[str | None, list[str]] = {}
        for bead in self.beads.values():
            children.setdefault(bead.parent_id, []).append(bead.id)
        found = {bead_id}
        parents = [bead_id]
        while parents:
            for child in children.get(parents.pop(), ()):
                if child not in found:
                    found.add(child)
                    parents.append(child)
        return frozenset(found)

    def ancestors(self, bead_id: str) -> tuple[str, ...]:
        """Return every bead above *bead_id*, nearest first."""
        parents = {bead["issue_id"]: bead["parent_id"] for bead in self.close_facts}
        found: list[str] = []
        parent = parents.get(bead_id)
        while parent is not None and parent not in (bead_id, *found):
            found.append(parent)
            parent = parents.get(parent)
        return tuple(found)

    def _verdicts(self) -> list[dict[str, Any]]:
        """Ask the core rule about an agent on each bead that knows no close."""
        return bead_cancel_verdicts(
            self.close_facts,
            [{"key": bead_id, "launch_bead_id": bead_id} for bead_id in self.beads],
        )

    def created_at(self) -> float | None:
        """Return when the oldest of these beads was created, if all say so."""
        return _earliest(bead.created_at for bead in self.beads.values())

    def canceled_at(self) -> float | None:
        """Return when the first of these beads was canceled, if all say so."""
        from sase.bead.model import Resolution

        return _earliest(
            bead.closed_at
            for bead in self.beads.values()
            if bead.resolution is Resolution.CANCELED
        )

    def elsewhere(self) -> tuple[ElsewhereAgent, ...]:
        """Return the agents of canceled beads that other machines own."""
        from sase.bead.changes.session import local_identity
        from sase.core.agent_identity_facade import foreign_agent_owner_root

        identity = local_identity()
        found = []
        for bead_id in self.canceled_beads(by_person=True):
            assignee = self.beads[bead_id].assignee.strip()
            owner = foreign_agent_owner_root(assignee, identity) if assignee else None
            if owner is not None:
                found.append(ElsewhereAgent(assignee, owner, bead_id))
        return tuple(found)


def load_bead_scope(
    project: str,
    bead_ids: Iterable[str],
    beads_dir: Path | None = None,
    *,
    descend: bool = True,
) -> BeadScope:
    """Read *bead_ids* and every bead below them, through parent links.

    Without *descend* it reads only the beads themselves, which is quicker.

    *beads_dir* is the store the caller just wrote, when the project's readable
    checkout may lag behind it. Raises :class:`BeadScopeError` when the store
    cannot be read.
    """
    from sase.bead.store_locator import canonical_beads_dir_for_project
    from sase.core import bead_read_facade as store

    try:
        directory = beads_dir or canonical_beads_dir_for_project(project)
        if directory is None:
            raise BeadScopeError(f"{project} has no bead store here")
        beads: dict[str, Issue] = {}
        missing = []
        for bead_id in dict.fromkeys(bead_ids):
            try:
                bead = store.show(directory, bead_id)
            except KeyError:
                missing.append(bead_id)
            else:
                beads[bead.id] = bead
        if descend:
            _add_descendants(directory, beads)
        close_facts = bead_cancel_facts(directory, list(beads)) if beads else []
    except BeadScopeError:
        raise
    except Exception as exc:  # noqa: BLE001 - any doubt means nothing is stopped.
        raise BeadScopeError(f"the bead store could not be read: {exc}") from exc
    return BeadScope(project, directory, beads, close_facts, tuple(missing))


def _add_descendants(beads_dir: Path, beads: dict[str, Issue]) -> None:
    """Add every bead below *beads*, closed and recently created ones included.

    Asks for one bead's children at a time until that has taken as long as
    listing the whole store, and then lists it once.
    """
    from sase.core import bead_read_facade as store

    started = time.monotonic()
    listed: dict[str | None, list[Issue]] | None = None
    parents = list(beads)
    while parents:
        parent = parents.pop()
        if listed is None and time.monotonic() - started > _LISTING_SECONDS:
            listed = {}
            for bead in store.list_issues(beads_dir):
                listed.setdefault(bead.parent_id, []).append(bead)
        children = (
            store.get_epic_children(beads_dir, parent)
            if listed is None
            else listed.get(parent, [])
        )
        for child in children:
            if child.id not in beads:
                beads[child.id] = child
                parents.append(child.id)


def _earliest(stamps: Iterable[str | None]) -> float | None:
    times = []
    for stamp in stamps:
        try:
            times.append(datetime.fromisoformat(stamp or "").timestamp())
        except ValueError:
            return None
    return min(times, default=None)


__all__ = ["BeadScope", "BeadScopeError", "load_bead_scope"]
