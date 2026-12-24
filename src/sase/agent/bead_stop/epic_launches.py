"""Find the epics that a background process is creating right now.

An epic launch normally runs as a monitor of its planner, and is found like any
other turn. When the planner's session is gone it runs as a plain process, which
has no turn. Its command names the plan and the planner.
"""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any


@dataclass(frozen=True, slots=True)
class EpicSponsor:
    """One bead that an epic is created for, as the core cancel rule asks."""

    facts: dict[str, Any]

    def for_core(self) -> dict[str, Any]:
        """Return the agent facts that the core cancel rule judges."""
        return self.facts


@dataclass(frozen=True, slots=True)
class EpicLaunchFacts:
    """One epic launch without a turn of its own."""

    key: str
    name: str
    project: str
    sponsors: tuple[EpicSponsor, ...]
    """The planner's bead, and the bead the epic goes below. A cancel of either
    covers the epic."""


@dataclass(frozen=True, slots=True)
class _EpicLaunchScan:
    launches: tuple[EpicLaunchFacts, ...]
    gaps: tuple[str, ...]


def read_epic_launches(project: str) -> _EpicLaunchScan:
    """Return the epics that background processes create for *project*."""
    from sase.bead.epic_launch import active_epic_launches

    launches = []
    gaps = []
    for launch in active_epic_launches():
        proc = launch.proc
        if proc.project != project:
            continue
        key = f"proc:{proc.proc_id}"
        try:
            facts = list(_sponsor_facts(project, launch.planner_dir, launch.plan_file))
        except Exception as exc:  # noqa: BLE001 - it may be for a canceled bead.
            gaps.append(f"the epic launch {proc.label} could not be read: {exc}")
            continue
        sponsors = tuple(
            EpicSponsor({"key": f"{key}:{number}", **bead})
            for number, bead in enumerate(facts)
        )
        launches.append(EpicLaunchFacts(key, proc.label, project, sponsors))
    return _EpicLaunchScan(tuple(launches), tuple(gaps))


def _sponsor_facts(
    project: str, planner_dir: str | None, plan_file: Path
) -> Iterator[dict[str, Any]]:
    """Yield the beads behind one launch.

    The planner itself is usually over by now, so only its bead is passed on. A
    planner that was launched in spite of a cancel passes that on too, just as
    :func:`~sase.agent.bead_cancel.canceled_sponsor` does.
    """
    from sase.agent.bead_stop.turn_facts import ProjectMarkers, read_turn
    from sase.sdd.frontmatter import parse_frontmatter

    planner = read_turn(planner_dir, ProjectMarkers(project)) if planner_dir else None
    facts = {} if planner is None else planner.bead_facts()
    if facts:
        yield facts
    try:
        content = plan_file.read_text(encoding="utf-8")
    except FileNotFoundError:
        return
    parent = parse_frontmatter(content)[0].get("parent_bead")
    if isinstance(parent, str) and parent.strip():
        yield {
            "launch_bead_id": parent.strip(),
            "launch_bead_close_event": facts.get("launch_bead_close_event"),
        }


__all__ = ["EpicLaunchFacts", "EpicSponsor", "read_epic_launches"]
