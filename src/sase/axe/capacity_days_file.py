"""The ``<sase_home>/machine_capacity_days.json`` file of daily totals.

The mobile gateway serves it at ``GET /api/v1/capacity/days``. It holds totals
only and names no run.
"""

from __future__ import annotations

import json
import math
from collections.abc import Iterable
from dataclasses import asdict, dataclass
from datetime import date
from pathlib import Path
from typing import Any

from sase.core.paths import sase_home
from sase.core.runner_slots import write_machine_capacity_file

_SCHEMA_VERSION = 1
#: How many local days the file holds, counting today.
MACHINE_CAPACITY_DAYS_LIMIT = 62
_FILENAME = "machine_capacity_days.json"


@dataclass(frozen=True, slots=True)
class MachineCapacityDay:
    """What one machine measured over one local day."""

    day: str
    finished: bool
    day_seconds: int
    measured_seconds: float
    used_unit_seconds: float
    limit_unit_seconds: float
    queued: int
    queue_wait_seconds: float


@dataclass(frozen=True, slots=True)
class _RecordedDays:
    """The recorded days, oldest first, and the zone that bounds them."""

    timezone: str
    days: tuple[MachineCapacityDay, ...]


def machine_capacity_days_file_path() -> Path:
    """Return the path to ``<sase_home>/machine_capacity_days.json``."""
    return sase_home() / _FILENAME


def read_machine_capacity_days(path: Path) -> _RecordedDays | None:
    """Return the days in *path*, or ``None`` when it holds nothing usable."""
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
        if raw["schema_version"] != _SCHEMA_VERSION:
            return None
        zone = raw["timezone"]
        days = tuple(_parse_day(item) for item in raw["days"])
    except (FileNotFoundError, ValueError, KeyError, TypeError):
        return None
    if not isinstance(zone, str):
        return None
    return _RecordedDays(zone, days)


def write_machine_capacity_days(
    days: Iterable[MachineCapacityDay],
    *,
    timezone: str,
    computed_at: float,
    path: Path,
) -> bool:
    """Atomically replace *path* with *days*; return whether it was written."""
    ordered = sorted(days, key=lambda item: item.day)
    return write_machine_capacity_file(
        {
            "schema_version": _SCHEMA_VERSION,
            "computed_at": computed_at,
            "timezone": timezone,
            "days": [asdict(item) for item in ordered[-MACHINE_CAPACITY_DAYS_LIMIT:]],
        },
        path=path,
    )


def _parse_day(raw: Any) -> MachineCapacityDay:
    date.fromisoformat(raw["day"])
    day = MachineCapacityDay(
        day=raw["day"],
        finished=raw["finished"] is True,
        day_seconds=int(raw["day_seconds"]),
        measured_seconds=float(raw["measured_seconds"]),
        used_unit_seconds=float(raw["used_unit_seconds"]),
        limit_unit_seconds=float(raw["limit_unit_seconds"]),
        queued=int(raw["queued"]),
        queue_wait_seconds=float(raw["queue_wait_seconds"]),
    )
    amounts = (
        day.measured_seconds,
        day.used_unit_seconds,
        day.limit_unit_seconds,
        day.queue_wait_seconds,
    )
    if not all(math.isfinite(amount) for amount in amounts):
        raise ValueError(f"{day.day} holds a number that is not finite")
    return day


__all__ = [
    "MACHINE_CAPACITY_DAYS_LIMIT",
    "MachineCapacityDay",
    "machine_capacity_days_file_path",
    "read_machine_capacity_days",
    "write_machine_capacity_days",
]
