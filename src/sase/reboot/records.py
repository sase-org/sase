"""What one turn left on disk.

A loss of power can leave a file empty or cut short. That is not the same as a
file that was never written, so everything here keeps the two apart.
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from sase.core.process_identity import identity_boot_id

#: Gates and monitors carry on after a restart through their own machinery.
_OTHER_OWNERS = frozenset({"gate", "monitor"})


class UnreadableRecord(Exception):
    """A record is there, and nobody can say what is in it."""


@dataclass(frozen=True, slots=True)
class TurnRecords:
    """One turn, as its own directory describes it."""

    directory: str
    meta: Mapping[str, Any] | None
    """Its metadata, which is empty if it wrote none and ``None`` if that
    cannot be read."""
    pid: int | None = None
    process_identity: str = ""
    ended: bool | None = False
    """Whether it has a result or recorded its exit. ``None`` is unknown."""

    @property
    def boot_id(self) -> str | None:
        """The boot that its process belonged to, if the turn says so."""
        return identity_boot_id(self.process_identity)

    @property
    def has_other_owner(self) -> bool:
        """Whether this is a gate or a monitor and not an agent's turn."""
        from sase.plan_chain import agent_session_role_value, turn_kind_value

        role, kind = agent_session_role_value(self.meta), turn_kind_value(self.meta)
        return str(role) in _OTHER_OWNERS or str(kind) in _OTHER_OWNERS

    def text(self, *fields: str) -> str | None:
        """Return the first of *fields* that its metadata fills in."""
        return first_text(self.meta or {}, *fields)

    def is_same_process(self, other: TurnRecords) -> bool:
        """Whether one process ran both turns. A PID alone would not tell."""
        return self.boot_id is not None and (
            (self.pid, self.process_identity) == (other.pid, other.process_identity)
        )


def read_turn_records(directory: str | Path) -> TurnRecords:
    """Read the turn in *directory*. Trouble is part of the answer."""
    path = Path(directory)
    try:
        meta = read_record(path / "agent_meta.json")
    except UnreadableRecord:
        return TurnRecords(str(path), None, ended=_has_result(path) or None)
    owner: Mapping[str, Any] = meta
    if meta.get("pid") is None:
        # Turns without a workspace used to keep their process here.
        try:
            owner = {**meta, **read_record(path / "running.json")}
        except UnreadableRecord:
            pass
    pid = owner.get("pid")
    return TurnRecords(
        str(path),
        meta,
        pid=pid if isinstance(pid, int) and not isinstance(pid, bool) else None,
        process_identity=first_text(owner, "process_identity") or "",
        ended=True if meta.get("stopped_at") else _has_result(path),
    )


def read_record(path: Path) -> dict[str, Any]:
    """Return the object in *path*, which is empty if there is no such file."""
    try:
        loaded = json.loads(path.read_text(encoding="utf-8"))
    except (FileNotFoundError, NotADirectoryError):
        return {}
    except (OSError, ValueError) as error:
        raise UnreadableRecord(f"{path} cannot be read: {error}") from error
    if not isinstance(loaded, dict):
        raise UnreadableRecord(f"{path} is not an object")
    return loaded


def first_text(source: Mapping[str, Any], *fields: str) -> str | None:
    """Return the first of *fields* that has text in it."""
    for name in fields:
        value = source.get(name)
        if isinstance(value, str) and value.strip():
            return value.strip()
    return None


def _has_result(directory: Path) -> bool | None:
    try:
        (directory / "done.json").stat()
    except (FileNotFoundError, NotADirectoryError):
        return False
    except OSError:
        return None
    return True


__all__ = [
    "TurnRecords",
    "UnreadableRecord",
    "first_text",
    "read_record",
    "read_turn_records",
]
