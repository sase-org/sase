"""Find the beads that were created below a canceled bead after the cancel.

An epic that is being created is never interrupted, so it can appear below a
bead that is canceled already. Canceling closed only what was there by then.
"""

from __future__ import annotations

from collections.abc import Iterator, Sequence

from sase.agent.bead_stop.report import BeadAgent, LateBead
from sase.agent.bead_stop.targets import TargetScan
from sase.agent.bead_stop.turn_facts import CREATING_AN_EPIC
from sase.core.created_epics import created_epic_ids_from_meta

#: Why the core rule leaves an agent alone that a person wants to carry on.
_WANTED_BY_A_PERSON = frozenset({"launched_after_cancel", "hijacked"})


def find_late_beads(
    scan: TargetScan, agents: Sequence[BeadAgent], *, complete: bool
) -> tuple[LateBead, ...]:
    """Return the topmost open beads that the cancel covers.

    *agents* describes everything in *scan*. The core rule decides, asked as if
    an agent had been launched for the bead, so none has to exist. Left out are:

    - a bead that a person carried on with after the cancel. An agent that knew
      of the cancel created it, or works on something in it;
    - a bead with an agent on another machine. That machine closes it.
    """
    scope = scan.scope
    if scope is None:
        return ()
    covered = scope.open_below_a_cancel()
    spared = {agent.bead_id for agent in scan.elsewhere} | set(_carried_on(scan))
    creating = any(agent.state == "epic_launch" and agent.remaining for agent in agents)
    busy = {agent.launch_bead_id for agent in agents if agent.remaining}
    late = []
    for bead_id, verdict in covered.items():
        if any(ancestor in covered for ancestor in scope.ancestors(bead_id)):
            continue
        tree = scope.at_and_below(bead_id)
        if tree & spared:
            continue
        waits_for = None
        if not complete:
            waits_for = "not everything about its agents could be read"
        elif creating:
            waits_for = CREATING_AN_EPIC
        elif tree & busy:
            waits_for = "its agents are not done yet"
        late.append(
            LateBead(
                bead_id=bead_id,
                canceled_bead_id=verdict["canceled_bead_id"],
                close_event_id=verdict["close_event_id"],
                waits_for=waits_for,
            )
        )
    return tuple(late)


def _carried_on(scan: TargetScan) -> Iterator[str]:
    """Yield the beads that agents a person wants to keep work on or created."""
    for launch in scan.launches:
        if launch.verdict.reason in _WANTED_BY_A_PERSON and launch.verdict.bead_id:
            yield launch.verdict.bead_id
    for target in scan.targets:
        if target.verdict.reason in _WANTED_BY_A_PERSON:
            if target.verdict.bead_id:
                yield target.verdict.bead_id
            yield from created_epic_ids_from_meta(target.turn.meta)


__all__ = ["find_late_beads"]
