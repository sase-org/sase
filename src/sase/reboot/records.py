"""What one turn left on disk.

A loss of power can leave a file empty or cut short. That is not the same as a
file that was never written, so everything here keeps the two apart.
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

from sase.core.process_identity import identity_boot_id

#: What a monitor says while its command runs, and once a restart cut it off.
_OPEN_COMMAND_STATES = frozenset({"running", "lost"})
#: A lost command that got no further than this can still be handed over.
_OPEN_FOLLOWUP_OUTCOMES = frozenset({None, "not-launchable"})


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
    def process_key(self) -> tuple[int, str] | None:
        """Only verified PID and boot/start evidence can join two turns."""
        if self.pid is None or self.boot_id is None:
            return None
        return self.pid, self.process_identity

    @property
    def is_remote(self) -> bool | None:
        """Whether this is a copy of another machine's turn."""
        if self.meta is None:
            return None
        return bool(
            self.meta.get("imported_source_owner") or self.text("source_machine")
        )

    @property
    def is_command(self) -> bool:
        """Whether this is a monitor whose command ran."""
        return self._is_a("monitor") and self.text("monitor_state") in (
            _OPEN_COMMAND_STATES
        )

    @property
    def is_settling_command(self) -> bool:
        """Whether this is a monitor whose command ended and is still settling."""
        from sase.monitor_state import monitor_state_is_terminal

        state = self.text("monitor_state")
        return (
            self._is_a("monitor")
            and state != "lost"
            and monitor_state_is_terminal(state)
            and self.ended is False
            and not (self.meta or {}).get("stopped_at")
        )

    @property
    def is_gate(self) -> bool:
        """Whether this is an approval or a question, in any state."""
        return self._is_a("gate")

    @property
    def is_question(self) -> bool:
        """A pending gate needs no running process to survive a restart."""
        return self.is_gate and self.text("gate_state") == "pending"

    @property
    def has_other_owner(self) -> bool:
        """Whether this is neither an agent's turn nor a watched command.

        Gates carry on after a restart through their own machinery, and so do
        monitors whose command never started.
        """
        return self.is_gate or (self._is_a("monitor") and not self.is_command)

    def _is_a(self, kind: str) -> bool:
        from sase.plan_chain import agent_session_role_value, turn_kind_value

        return kind in (
            str(agent_session_role_value(self.meta)),
            str(turn_kind_value(self.meta)),
        )

    def text(self, *fields: str) -> str | None:
        """Return the first of *fields* that its metadata fills in."""
        return first_text(self.meta or {}, *fields)

    def is_same_process(self, other: TurnRecords) -> bool:
        """Whether one process ran both turns. A PID alone would not tell."""
        key = self.process_key
        return key is not None and key == other.process_key


def read_turn_records(directory: str | Path) -> TurnRecords:
    """Read the turn in *directory*. Trouble is part of the answer."""
    path = Path(directory)
    try:
        meta = read_record(path / "agent_meta.json")
    except UnreadableRecord:
        return TurnRecords(str(path), None, ended=_has_result(path) or None)
    owner: Mapping[str, Any] = meta
    if meta.get("pid") is None or not meta.get("process_identity"):
        # Turns without a workspace used to keep their process here.
        try:
            running = read_record(path / "running.json")
            if meta.get("pid") is None or running.get("pid") == meta["pid"]:
                owner = {**meta, **running}
        except UnreadableRecord:
            pass
    pid = owner.get("pid")
    records = TurnRecords(
        str(path),
        meta,
        pid=pid if isinstance(pid, int) and not isinstance(pid, bool) else None,
        process_identity=first_text(owner, "process_identity") or "",
        ended=True if meta.get("stopped_at") else _has_result(path),
    )
    if not records.is_command:
        if records.is_settling_command:
            return replace(
                records,
                process_identity=first_text(meta, "monitor_supervisor_identity") or "",
            )
        return records
    # The process that watches a command is not the one that started it. A
    # monitor that is settled as lost still owes its follow-up agent.
    return replace(
        records,
        process_identity=first_text(meta, "monitor_supervisor_identity") or "",
        ended=records.ended and not _can_be_handed_over(meta),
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


def _can_be_handed_over(meta: Mapping[str, Any]) -> bool:
    from sase.monitor.restart_loss import was_lost_to_restart

    return (
        was_lost_to_restart(meta)
        and first_text(meta, "monitor_followup_outcome") in _OPEN_FOLLOWUP_OUTCOMES
    )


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
