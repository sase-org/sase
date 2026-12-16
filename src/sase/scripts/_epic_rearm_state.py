"""Persisted state for the ``epic_rearm`` scheduler job.

The state file holds:

- the armed cutoff (``armed_at``) and the boot it was armed in;
- ``observed``: waiter artifact dirs that a post-cutoff pass saw alive,
  mapped to the boot they were seen in (decision ``cutoff_basis =
  observed``). These entries must outlive the boot they were seen in, because
  the re-arm that needs them runs after a reboot. They are pruned only when
  their dir stops being a pending waiter;
- ``settled``: epics settled for one boot, with the reason and the candidate
  dirs the settlement covered;
- ``notified``: dedup keys of notices already posted, with their boot;
- ``deferrals``: consecutive deferral counts per (project, epic, boot);
- ``next_project``: where the next pass resumes evaluating after a pass ran
  out of its work budget, so every project gets its turn.

``settled``, ``notified``, and ``deferrals`` entries from other boots are
dropped on every pass. Unreadable, malformed, or foreign-schema state reads
as empty: the next pass re-arms the cutoff and launches nothing.
"""

from __future__ import annotations

import json
import os
import tempfile
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

STATE_FILENAME = "epic_rearm_state.json"
_SCHEMA_VERSION = 1

type EpicBootKey = tuple[str, str, str]
"""``(project, epic_id, boot_id)``."""


class _MalformedState(ValueError):
    """The persisted state does not have the expected shape."""


@dataclass(frozen=True)
class EpicSettlement:
    """Why an epic needs no more work in one boot, and which dirs that covers.

    ``proc_id`` is the re-arm proc when the epic was re-armed.
    """

    reason: str
    dirs: frozenset[str] = frozenset()
    proc_id: str = ""


@dataclass
class EpicRearmState:
    """Everything the job remembers between passes."""

    armed_at: float | None = None
    armed_boot_id: str = ""
    observed: dict[str, str] = field(default_factory=dict)
    settled: dict[EpicBootKey, EpicSettlement] = field(default_factory=dict)
    notified: dict[str, str] = field(default_factory=dict)
    deferrals: dict[EpicBootKey, int] = field(default_factory=dict)
    next_project: str | None = None

    @property
    def armed(self) -> bool:
        return self.armed_at is not None

    def drop_other_boots(self, boot_id: str) -> None:
        """Forget settlements, notices, and deferrals from other boots."""
        self.settled = {
            key: value for key, value in self.settled.items() if key[2] == boot_id
        }
        self.notified = {
            key: boot for key, boot in self.notified.items() if boot == boot_id
        }
        self.deferrals = {
            key: count for key, count in self.deferrals.items() if key[2] == boot_id
        }


def _text(raw: Mapping[str, Any], key: str) -> str:
    value = raw.get(key)
    if not isinstance(value, str) or not value:
        raise _MalformedState(key)
    return value


def _str_map(value: object) -> dict[str, str]:
    if not isinstance(value, Mapping):
        raise _MalformedState("map")
    result: dict[str, str] = {}
    for key, item in value.items():
        if not isinstance(key, str) or not isinstance(item, str):
            raise _MalformedState("map entry")
        result[key] = item
    return result


def _records(value: object) -> list[Mapping[str, Any]]:
    if not isinstance(value, list) or not all(
        isinstance(item, Mapping) for item in value
    ):
        raise _MalformedState("records")
    return value


def _boot_key(raw: Mapping[str, Any]) -> EpicBootKey:
    return (_text(raw, "project"), _text(raw, "epic_id"), _text(raw, "boot_id"))


def _settlement(raw: Mapping[str, Any]) -> EpicSettlement:
    dirs = raw.get("dirs")
    proc_id = raw.get("proc_id", "")
    if (
        not isinstance(dirs, list)
        or not all(isinstance(item, str) for item in dirs)
        or not isinstance(proc_id, str)
    ):
        raise _MalformedState("settlement")
    return EpicSettlement(
        reason=_text(raw, "reason"), dirs=frozenset(dirs), proc_id=proc_id
    )


def _parse(payload: object) -> EpicRearmState:
    if not isinstance(payload, Mapping):
        raise _MalformedState("root")
    if payload.get("schema_version") != _SCHEMA_VERSION:
        raise _MalformedState("schema_version")
    armed_at = payload.get("armed_at")
    if isinstance(armed_at, bool) or not isinstance(armed_at, (int, float)):
        raise _MalformedState("armed_at")
    deferrals: dict[EpicBootKey, int] = {}
    for raw in _records(payload.get("deferrals", [])):
        count = raw.get("count")
        if isinstance(count, bool) or not isinstance(count, int) or count < 0:
            raise _MalformedState("deferral count")
        deferrals[_boot_key(raw)] = count
    next_project = payload.get("next_project")
    if next_project is not None and not isinstance(next_project, str):
        raise _MalformedState("next_project")
    return EpicRearmState(
        armed_at=float(armed_at),
        armed_boot_id=_text(payload, "armed_boot_id"),
        observed=_str_map(payload.get("observed", {})),
        settled={
            _boot_key(raw): _settlement(raw)
            for raw in _records(payload.get("settled", []))
        },
        notified=_str_map(payload.get("notified", {})),
        deferrals=deferrals,
        next_project=next_project or None,
    )


def read_state(path: Path) -> EpicRearmState:
    """Read persisted state; anything unreadable is an unarmed empty state."""
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
        return _parse(payload)
    except (OSError, ValueError):
        return EpicRearmState()


def _payload(state: EpicRearmState) -> dict[str, Any]:
    return {
        "schema_version": _SCHEMA_VERSION,
        "armed_at": state.armed_at,
        "armed_boot_id": state.armed_boot_id,
        "observed": dict(sorted(state.observed.items())),
        "settled": [
            {
                "project": project,
                "epic_id": epic_id,
                "boot_id": boot_id,
                "reason": settlement.reason,
                "dirs": sorted(settlement.dirs),
                "proc_id": settlement.proc_id,
            }
            for (project, epic_id, boot_id), settlement in sorted(state.settled.items())
        ],
        "notified": dict(sorted(state.notified.items())),
        "deferrals": [
            {"project": project, "epic_id": epic_id, "boot_id": boot_id, "count": n}
            for (project, epic_id, boot_id), n in sorted(state.deferrals.items())
        ],
        "next_project": state.next_project,
    }


def write_state(path: Path, state: EpicRearmState) -> None:
    """Atomically persist *state* across job and scheduler restarts."""
    if state.armed_at is None:
        raise ValueError("refusing to persist an unarmed epic_rearm state")
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(
        dir=path.parent, prefix=f".{path.name}.", suffix=".tmp"
    )
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            json.dump(_payload(state), stream, sort_keys=True)
            stream.write("\n")
        os.replace(temporary, path)
    except BaseException:
        try:
            os.unlink(temporary)
        except OSError:
            pass
        raise


__all__ = [
    "STATE_FILENAME",
    "EpicBootKey",
    "EpicRearmState",
    "EpicSettlement",
    "read_state",
    "write_state",
]
