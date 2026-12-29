"""Hold back queued launches whose bead a person cancels while they wait.

The first pass over a plan records how each unit's bead was closed at that
moment. Everything later is judged by that record: the units that still wait,
the dispatch, and the runner, which gets it in its environment. If a runner
read the bead itself at boot, a cancel from the seconds before would look like
one that the launch already knew about.
"""

from __future__ import annotations

import json
from collections.abc import Iterable, Mapping
from pathlib import Path

from sase.agent.bead_cancel import CanceledBead, canceled_launches
from sase.agent.launch_admission_runtime import resolve_unit_project
from sase.core.agent_launch_wire import AgentUnitWire, LaunchPlanWire, LaunchUnitWire
from sase.core.atomic_json import write_json_marker_atomic

_FILENAME = "launch_beads.json"


def record_unit_launch_beads(
    admission_dir: Path,
    plan: LaunchPlanWire,
    launched_for: Mapping[str, Mapping[str, str]] | None = None,
) -> None:
    """Record how each unit's bead was closed when the plan was admitted.

    *launched_for* gives the launch-bead fields of units that work for a bead
    without being assigned to it, such as the run of a standing task. For those
    units it comes before the bead they are assigned to.

    Only the first pass over *plan* writes it. A cancel that is newer than this
    stops the unit, and one that is older was known when the plan was launched.
    """
    path = admission_dir / _FILENAME
    beads = {
        unit.logical_id: unit.payload.bead_id
        for unit in plan.units
        if isinstance(unit.payload, AgentUnitWire) and unit.payload.bead_id
    }
    if not (beads or launched_for) or path.exists():
        return
    from sase.agent.launch_bead import assigned_launch_bead_fields
    from sase.bead.changes.origin import resolve_bead_event_origin

    deliberate = resolve_bead_event_origin() == "human"
    recorded = {}
    for unit in plan.units:
        bead_id = beads.get(unit.logical_id)
        project = resolve_unit_project(unit, plan.selected_project)
        if bead_id and project:
            recorded[unit.logical_id] = assigned_launch_bead_fields(
                bead_id, project, deliberate=deliberate
            )
    recorded.update(
        {
            logical_id: dict(fields)
            for logical_id, fields in (launched_for or {}).items()
        }
    )
    write_json_marker_atomic(path, recorded)


def read_unit_launch_beads(admission_dir: Path) -> dict[str, dict[str, str]]:
    """Return the recorded launch-bead fields of each unit that has a bead.

    A plan without beads has no record and gives an empty result. Raises
    ``OSError`` or ``ValueError`` when there is a record but it is unreadable.
    """
    try:
        text = (admission_dir / _FILENAME).read_text(encoding="utf-8")
    except FileNotFoundError:
        return {}
    recorded = json.loads(text)
    if not isinstance(recorded, dict):
        raise ValueError(f"{admission_dir / _FILENAME} is not an object")
    return {
        logical_id: fields
        for logical_id, fields in recorded.items()
        if isinstance(fields, dict)
    }


def unit_launch_bead_env(
    admission_dir: Path | None, unit: LaunchUnitWire
) -> dict[str, str]:
    """Return the environment that hands *unit*'s recorded bead to its runner."""
    from sase.agent.launch_bead import continued_launch_bead_env

    if admission_dir is None:
        return {}
    try:
        recorded = read_unit_launch_beads(admission_dir)
    except (OSError, ValueError):
        return {}
    return continued_launch_bead_env(recorded.get(unit.logical_id, {}))


def canceled_units(
    admission_dir: Path,
    plan: LaunchPlanWire,
    units: Iterable[LaunchUnitWire],
    bead_stores: Mapping[str, Path] | None = None,
) -> dict[str, CanceledBead]:
    """Return the cancel over each of *units* that must not start any more.

    *bead_stores* names the store to read for a project whose usual checkout
    may lag behind what the caller just wrote.
    """
    try:
        recorded = read_unit_launch_beads(admission_dir)
    except (OSError, ValueError):
        return {}
    launches: dict[str, dict[str, Mapping[str, str]]] = {}
    for unit in units:
        fields = recorded.get(unit.logical_id)
        if not fields:
            continue
        project = resolve_unit_project(unit, plan.selected_project)
        if project:
            launches.setdefault(project, {})[unit.logical_id] = fields
    canceled: dict[str, CanceledBead] = {}
    for project, by_unit in launches.items():
        beads_dir = (bead_stores or {}).get(project)
        canceled.update(canceled_launches(project, by_unit, beads_dir=beads_dir))
    return canceled


__all__ = [
    "canceled_units",
    "read_unit_launch_beads",
    "record_unit_launch_beads",
    "unit_launch_bead_env",
]
