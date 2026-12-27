"""Tell each queued clan member which tribe its launch declared.

A typed plan starts its units one by one, so a member that joins its clan never
shares a launch with the one that declares it. The plan knows both. The first
pass records the declared tribes, and every member's start gets its own.
"""

from __future__ import annotations

import json
from pathlib import Path

from sase.core.agent_launch_wire import AgentUnitWire, LaunchPlanWire, LaunchUnitWire
from sase.core.atomic_json import write_json_marker_atomic

_FILENAME = "launch_clan_tribes.json"


def record_declared_clan_tribes(admission_dir: Path, plan: LaunchPlanWire) -> None:
    """Record the tribe of every clan that *plan* declares."""
    tribes = {
        unit.payload.clan: unit.payload.clan_tribe
        for unit in plan.units
        if isinstance(unit.payload, AgentUnitWire)
        and unit.payload.clan_declared
        and unit.payload.clan
        and unit.payload.clan_tribe
    }
    path = admission_dir / _FILENAME
    if tribes and not path.exists():
        write_json_marker_atomic(path, tribes)


def unit_clan_tribe_env(
    admission_dir: Path | None, unit: LaunchUnitWire
) -> dict[str, str]:
    """Return the environment that hands a joining *unit* its clan's tribe."""
    if admission_dir is None or not isinstance(unit.payload, AgentUnitWire):
        return {}
    clan = unit.payload.clan
    if not clan or unit.payload.clan_declared:
        return {}
    try:
        tribes = json.loads((admission_dir / _FILENAME).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    from sase.agent.clan_membership import clan_tribe_handoff_env, clan_tribe_name

    tribe = tribes.get(clan) if isinstance(tribes, dict) else None
    return clan_tribe_handoff_env(clan, clan_tribe_name(tribe))


__all__ = ["record_declared_clan_tribes", "unit_clan_tribe_env"]
