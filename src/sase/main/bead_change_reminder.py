"""Remind an agent of bead changes at the end of each ``sase`` command.

This runs after every command, so it must cost almost nothing while there is
nothing to say: it reads two small files with the standard library, and loads
``sase.bead`` and the Rust extension only once a change is waiting. The files
and the rule for comparing them are described in sase-core's
``bead/change_ledger`` module.

The reminder goes to stderr after everything the command printed. It never
touches stdout or the exit code.
"""

from __future__ import annotations

import atexit
import json
import os
import sys
from pathlib import Path
from typing import TYPE_CHECKING, Any

from sase.assigned_bead import TrackedBead, resolve_tracked_bead
from sase.env_contracts import SASE_AGENT_TURN_SESSION_ENV
from sase.footprint.paths import sase_home

if TYPE_CHECKING:
    from sase.bead.changes.reminder import BeadChangeReminder

#: PID of the outermost ``sase`` command an agent's turn is running. The ``sase``
#: processes below it inherit it and leave talking to the agent to that command.
SASE_AGENT_TURN_COMMAND_PID_ENV = "SASE_AGENT_TURN_COMMAND_PID"
#: Set where another process owns the output, or where a helper that cannot act
#: on the notice is running.
_QUIET_ENV_VARS = ("SASE_MONITOR_ID", "SASE_TOOL_RUN_ID", "SASE_NATIVE_HELPER")
_PLAIN_PATH_BYTES = frozenset(b"abcdefghijklmnopqrstuvwxyz0123456789._-")


def claim_bead_change_reminder() -> bool:
    """Return whether this command is the one that reminds the agent.

    That is the outermost ``sase`` process of an agent's turn. A person, a job
    and a monitored command have no turn session, so they never are.
    """
    if not os.environ.get(SASE_AGENT_TURN_SESSION_ENV) or any(
        os.environ.get(name) for name in _QUIET_ENV_VARS
    ):
        return False
    pid = str(os.getpid())
    # A command that replaces itself with ``exec`` keeps its PID and its claim.
    return os.environ.setdefault(SASE_AGENT_TURN_COMMAND_PID_ENV, pid) == pid


def remind_of_bead_changes(outcome: int | BaseException) -> None:
    """Print the reminder this session is due, once the command has finished.

    Call it only after :func:`claim_bead_change_reminder` returned true.
    """
    try:
        session_id = os.environ[SASE_AGENT_TURN_SESSION_ENV]
        tracked = resolve_tracked_bead()
        if tracked is None or not _has_unread_changes(session_id, tracked):
            return
        from sase.bead.changes.reminder import pending_change_reminder

        reminder = pending_change_reminder(
            session_id, tracked.bead_id, role=tracked.role
        )
        if reminder is None:
            return
        if _interpreter_reports(outcome):
            atexit.register(_deliver, reminder)
        else:
            _deliver(reminder)
    except Exception as exc:  # noqa: BLE001 - the command itself is done.
        import logging

        logging.getLogger(__name__).warning(
            "Could not check the agent's bead for changes: %s", exc
        )


def _has_unread_changes(session_id: str, tracked: TrackedBead) -> bool:
    signal_path, record_path = _ledger_paths(session_id, tracked.bead_id)
    signal = _load(signal_path)
    if signal is None:
        return False
    record = _load(record_path)
    if record is None or record["baseline"] is None:
        return False
    seen = {*record["baseline"]["event_ids"], *record["read"], *record["written"]}
    return any(
        event["event_id"] not in seen
        # A follower only has to read what people change.
        and (tracked.role == "owner" or event["origin"] in {"human", "bridge"})
        for event in signal["events"]
    )


def _ledger_paths(session_id: str, bead_id: str) -> tuple[Path, Path]:
    """Return where core keeps the bead's signal and the session's record."""
    root = sase_home() / "bead_changes"
    bead = _path_component(bead_id)
    session = _path_component(session_id)
    return (
        root / "signals" / f"{bead}.json",
        root / "sessions" / bead / f"{session}.json",
    )


def _path_component(value: str) -> str:
    return "".join(
        chr(byte) if byte in _PLAIN_PATH_BYTES else f"%{byte:02X}"
        for byte in value.encode()
    )


def _load(path: Path) -> dict[str, Any] | None:
    """Return a ledger file, or ``None`` when it is missing or damaged."""
    try:
        loaded = json.loads(path.read_bytes())
    except (FileNotFoundError, ValueError):
        return None
    return loaded if isinstance(loaded, dict) else None


def _interpreter_reports(outcome: int | BaseException) -> bool:
    """Return whether Python prints *outcome* itself after ``main`` returns."""
    if isinstance(outcome, SystemExit):
        return outcome.code is not None and not isinstance(outcome.code, int)
    return isinstance(outcome, BaseException)


def _deliver(reminder: BeadChangeReminder) -> None:
    if _write_last(f"{reminder.text}\n"):
        reminder.mark_shown()


def _write_last(text: str) -> bool:
    """Write *text* to stderr after all other output; return whether it got out."""
    stream = sys.stderr
    if stream is None:
        return False
    try:
        if sys.stdout is not None:
            sys.stdout.flush()
    except (OSError, ValueError):
        # Python reports the unwritten output itself when it exits.
        pass
    try:
        stream.flush()
        try:
            descriptor = stream.fileno()
        except (AttributeError, OSError, ValueError):
            stream.write(text)
            stream.flush()
            return True
        # Text left in a buffer that cannot be flushed would change the exit
        # code, so write past it.
        data = text.encode(stream.encoding or "utf-8", "backslashreplace")
        while data:
            data = data[os.write(descriptor, data) :]
    except (OSError, ValueError):
        return False
    return True


__all__ = ["claim_bead_change_reminder", "remind_of_bead_changes"]
