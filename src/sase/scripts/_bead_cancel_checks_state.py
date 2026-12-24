"""What the ``bead_cancel_checks`` job remembers between passes.

The canceled beads are the only stop orders. This file only says which closes
the job has seen, so that it does not have to go through whole stores, and which
cancels it has yet to see through. Losing it is safe: the next pass notes where
each store stands, as the first one did.
"""

from __future__ import annotations

import json
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

STATE_FILENAME = "bead_cancel_checks.json"
_SCHEMA_VERSION = 1

#: How many notices one store remembers. Far more than are ever open at once.
_MAX_REPORTED = 500


@dataclass
class StoreState:
    """One project's bead store."""

    beads_dir: str
    fingerprint: str = ""
    """The store as the job last read it. Empty until its first pass."""

    closed: set[str] = field(default_factory=set)
    judged: set[str] = field(default_factory=set)
    """The unfinished turns below a closed bead that were asked about, by the
    name of their directory. What a later cancel means for one is up to that
    cancel."""

    pending: set[str] = field(default_factory=set)
    """The canceled beads that may still have agents."""

    running_since: dict[str, float] = field(default_factory=dict)
    """When the job first saw each agent that did not stop."""

    reported: list[str] = field(default_factory=list)
    """The problems a person was told about, oldest first."""

    delay: float = 0.0
    look_at: float = 0.0
    """When to look at ``pending`` again if nothing new comes up."""


@dataclass
class CancelChecksState:
    """Every store the job watches."""

    stores: dict[str, StoreState] = field(default_factory=dict)
    located_at: float = 0.0
    """When the stores were last looked up, which takes a moment per project."""


def read_state(path: Path) -> CancelChecksState:
    """Return the saved state, or an empty one if there is none to go by."""
    payload = _read(path)
    try:
        if payload["schema_version"] != _SCHEMA_VERSION:
            return CancelChecksState()
        return CancelChecksState(
            stores={
                str(project): _store(raw) for project, raw in payload["stores"].items()
            },
            located_at=float(payload["located_at"]),
        )
    except (ValueError, KeyError, TypeError, AttributeError):
        return CancelChecksState()


def write_state(path: Path, state: CancelChecksState) -> None:
    """Save *state*, unless the file says the same already."""
    from sase.notification_gates.durability import atomic_write_json

    payload = {
        "schema_version": _SCHEMA_VERSION,
        "located_at": state.located_at,
        "stores": {
            project: {
                **asdict(store),
                "closed": sorted(store.closed),
                "judged": sorted(store.judged),
                "pending": sorted(store.pending),
                "reported": store.reported[-_MAX_REPORTED:],
            }
            for project, store in state.stores.items()
        },
    }
    if _read(path) != payload:
        atomic_write_json(path, payload)


def _read(path: Path) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def _store(raw: dict[str, Any]) -> StoreState:
    return StoreState(
        beads_dir=str(raw["beads_dir"]),
        fingerprint=str(raw["fingerprint"]),
        closed=set(raw["closed"]),
        judged=set(raw["judged"]),
        pending=set(raw["pending"]),
        running_since={
            str(key): float(since) for key, since in raw["running_since"].items()
        },
        reported=list(raw["reported"]),
        delay=float(raw["delay"]),
        look_at=float(raw["look_at"]),
    )


__all__ = [
    "STATE_FILENAME",
    "CancelChecksState",
    "StoreState",
    "read_state",
    "write_state",
]
