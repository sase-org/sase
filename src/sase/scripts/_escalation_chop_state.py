"""Restart-safe fairness cursor for the escalation chop."""

from __future__ import annotations

import json
import os
import tempfile
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from pathlib import Path

STATE_FILENAME = "escalation_chop_cursor.json"
_SCHEMA_VERSION = 1


@dataclass
class EscalationChopCursor:
    """Remember the next project and last inspected bead in each project."""

    next_project: str | None = None
    candidate_after: dict[str, str] = field(default_factory=dict)
    incident_after: str | None = None


def read_cursor(path: Path) -> EscalationChopCursor:
    """Read persisted cursor state; malformed state safely starts at the top."""
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return EscalationChopCursor()
    if (
        not isinstance(payload, dict)
        or payload.get("schema_version") != _SCHEMA_VERSION
    ):
        return EscalationChopCursor()
    next_project = payload.get("next_project")
    raw_incident_after = payload.get("incident_after")
    raw_candidates = payload.get("candidate_after")
    candidates = (
        {
            key: value
            for key, value in raw_candidates.items()
            if isinstance(key, str) and isinstance(value, str) and value
        }
        if isinstance(raw_candidates, dict)
        else {}
    )
    return EscalationChopCursor(
        next_project=next_project if isinstance(next_project, str) else None,
        candidate_after=candidates,
        incident_after=raw_incident_after
        if isinstance(raw_incident_after, str) and raw_incident_after
        else None,
    )


def write_cursor(path: Path, cursor: EscalationChopCursor) -> None:
    """Atomically persist the fairness cursor."""
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "schema_version": _SCHEMA_VERSION,
        "next_project": cursor.next_project,
        "candidate_after": dict(sorted(cursor.candidate_after.items())),
        "incident_after": cursor.incident_after,
    }
    fd, temp_name = tempfile.mkstemp(prefix=f".{path.name}.", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            json.dump(payload, stream, indent=2, sort_keys=True)
            stream.write("\n")
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temp_name, path)
    finally:
        try:
            os.unlink(temp_name)
        except FileNotFoundError:
            pass


def rotate_after[T](
    items: Sequence[T],
    after: str | None,
    *,
    item_key: Callable[[T], str],
) -> list[T]:
    """Rotate a sorted candidate list to start after the previous candidate."""
    ordered = list(items)
    if not ordered or after is None:
        return ordered
    for index, item in enumerate(ordered):
        if item_key(item) == after:
            return ordered[index + 1 :] + ordered[: index + 1]
    for index, item in enumerate(ordered):
        if item_key(item) > after:
            return ordered[index:] + ordered[:index]
    return ordered


def rotate_to[T](
    items: Sequence[T],
    start: str | None,
    *,
    item_key: Callable[[T], str],
) -> list[T]:
    """Rotate a sorted project list to start at the persisted project key."""
    ordered = list(items)
    if not ordered or start is None:
        return ordered
    for index, item in enumerate(ordered):
        if item_key(item) >= start:
            return ordered[index:] + ordered[:index]
    return ordered


__all__ = [
    "STATE_FILENAME",
    "EscalationChopCursor",
    "read_cursor",
    "rotate_after",
    "rotate_to",
    "write_cursor",
]
