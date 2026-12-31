"""Resolve the bead assigned to, or followed by, the current SASE turn.

Outside ``sase.bead`` because every ``sase`` command an agent runs needs the
answer when it ends, and importing that package takes over 100 ms.
"""

from __future__ import annotations

import json
import os
from collections.abc import Mapping
from pathlib import Path
from typing import Any, Literal, NamedTuple

#: Beads a turn was launched to work on. A phase bead is the more specific one.
SASE_BEAD_ID_ENV = "SASE_BEAD_ID"
SASE_PHASE_BEAD_ID_ENV = "SASE_PHASE_BEAD_ID"
#: The ``agent_meta.json`` list of beads a turn hears about without owning them.
FOLLOWS_FIELD = "follows"


class TrackedBead(NamedTuple):
    """The bead whose changes a turn has to read, and why."""

    bead_id: str
    role: Literal["owner", "follower"]


def resolve_assigned_bead_id(
    *,
    env: Mapping[str, str] | None = None,
    artifacts_dir: Path | str | None = None,
) -> str | None:
    """Return the current turn's assigned bead from launch env or live metadata.

    Launch environment values take precedence over durable metadata. The
    phase association is more specific than a generic bead association.
    """
    environment = os.environ if env is None else env
    return _launched_for(environment) or _assigned_in(
        _live_meta(environment, artifacts_dir)
    )


def resolve_tracked_bead(
    *,
    env: Mapping[str, str] | None = None,
    artifacts_dir: Path | str | None = None,
) -> TrackedBead | None:
    """Return the bead whose changes the current turn has to read.

    That is its assigned bead, which it owns, or else the first bead it
    follows. Following grants nothing: whatever returns, closes or commits for
    a bead asks :func:`resolve_assigned_bead_id`.
    """
    environment = os.environ if env is None else env
    assigned = _launched_for(environment)
    if assigned is None:
        meta = _live_meta(environment, artifacts_dir)
        assigned = _assigned_in(meta)
        if assigned is None:
            follows = followed_bead_ids(meta.get(FOLLOWS_FIELD))
            return TrackedBead(follows[0], "follower") if follows else None
    return TrackedBead(assigned, "owner")


def followed_bead_ids(value: object) -> list[str]:
    """Return the usable bead IDs in a recorded ``follows`` list."""
    if not isinstance(value, list):
        return []
    return [bead_id for item in value if (bead_id := _clean_id(item))]


def _launched_for(environment: Mapping[str, str]) -> str | None:
    return _clean_id(environment.get(SASE_PHASE_BEAD_ID_ENV)) or _clean_id(
        environment.get(SASE_BEAD_ID_ENV)
    )


def _assigned_in(meta: Mapping[str, Any]) -> str | None:
    return _clean_id(meta.get("phase_bead_id")) or _clean_id(meta.get("bead_id"))


def _live_meta(
    environment: Mapping[str, str], artifacts_dir: Path | str | None
) -> dict[str, Any]:
    """Return the turn's live metadata, or nothing when it cannot be read."""
    directory = artifacts_dir
    if directory is None:
        directory = environment.get("SASE_ARTIFACTS_DIR")
    if not directory:
        return {}

    try:
        raw_meta = json.loads(
            (Path(directory) / "agent_meta.json").read_text(encoding="utf-8")
        )
    except (OSError, UnicodeError, json.JSONDecodeError):
        return {}
    return raw_meta if isinstance(raw_meta, dict) else {}


def _clean_id(value: object) -> str | None:
    return value.strip() if isinstance(value, str) and value.strip() else None


__all__ = [
    "FOLLOWS_FIELD",
    "SASE_BEAD_ID_ENV",
    "SASE_PHASE_BEAD_ID_ENV",
    "TrackedBead",
    "followed_bead_ids",
    "resolve_assigned_bead_id",
    "resolve_tracked_bead",
]
