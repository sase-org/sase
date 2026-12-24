"""Hold back queued launches whose bead a person cancels while they wait."""

from __future__ import annotations

import json
from pathlib import Path

from sase.agent.bead_cancel import CanceledBead, canceled_launch
from sase.agent.launch_admission_runtime import resolve_unit_project
from sase.core.agent_launch_wire import AgentUnitWire, LaunchPlanWire, LaunchUnitWire
from sase.core.atomic_json import write_json_marker_atomic

_FILENAME = "launch_beads.json"


def record_unit_launch_beads(admission_dir: Path, plan: LaunchPlanWire) -> None:
    """Record how each unit's bead was closed when the plan was admitted.

    Only the first pass over *plan* writes it. A cancel that is newer than this
    stops the unit, and one that is older was known when the plan was launched.
    """
    path = admission_dir / _FILENAME
    beads = {
        unit.logical_id: unit.payload.bead_id
        for unit in plan.units
        if isinstance(unit.payload, AgentUnitWire) and unit.payload.bead_id
    }
    if not beads or path.exists():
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
    write_json_marker_atomic(path, recorded)


def canceled_unit(
    admission_dir: Path, plan: LaunchPlanWire, unit: LaunchUnitWire
) -> CanceledBead | None:
    """Return the cancel that *unit* must not be dispatched after."""
    if not isinstance(unit.payload, AgentUnitWire) or not unit.payload.bead_id:
        return None
    try:
        recorded = json.loads((admission_dir / _FILENAME).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    fields = recorded.get(unit.logical_id) if isinstance(recorded, dict) else None
    if not isinstance(fields, dict):
        return None
    return canceled_launch(resolve_unit_project(unit, plan.selected_project), fields)


__all__ = ["canceled_unit", "record_unit_launch_beads"]
