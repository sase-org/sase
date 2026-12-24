"""The saved request to stop one monitor and restart its agent with a bead note.

Two files in the monitor's artifacts directory carry an interrupt from the
person who asked for it to whichever process settles the monitor:

* ``monitor_interrupt.json``: the request. It names the exact monitor and the
  bead note, and it is saved before anything is signalled, so a supervisor that
  dies partway leaves enough for recovery to finish the job. The first request
  wins; a second note on the bead reaches the same follow-up.
* ``monitor_interrupt_stop.json``: what the supervisor found when it checked
  the command's process group after the command itself had exited.

An ordinary ``sase monitor stop`` writes neither file.

Outside :mod:`sase.monitor` because both supervisors need it, and importing that
package loads the whole monitor stack. Neither file holds any note text.
"""

from __future__ import annotations

import json
import os
import signal
import tempfile
import time
from collections.abc import Mapping
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from sase.core.atomic_json import write_json_marker_atomic

#: Where a settled monitor's metadata says what became of its interrupt.
INTERRUPT_META_FIELD = "monitor_interrupt"

_REQUEST_FILENAME = "monitor_interrupt.json"
_STOP_FILENAME = "monitor_interrupt_stop.json"
_SCHEMA_VERSION = 1

#: How long a command may ignore the polite stop before it is killed.
_KILL_GRACE_SECONDS = 5.0
#: How long the kernel may take to clear a group that was just killed.
_REAP_GRACE_SECONDS = 2.0
_POLL_SECONDS = 0.05


@dataclass(frozen=True, slots=True)
class MonitorInterrupt:
    """One saved request to stop a monitor because of a bead note."""

    monitor_id: str
    bead_id: str
    note_event_id: str
    actor: str
    origin: str
    noted_at: str


@dataclass(frozen=True, slots=True)
class _InterruptedGroup:
    """What was left of the command's process group after the stop."""

    empty: bool
    pgid: int | None


def save_interrupt(artifacts_dir: str | Path, interrupt: MonitorInterrupt) -> bool:
    """Save *interrupt* durably; return ``False`` if one was already saved.

    Raises ``OSError`` when the request cannot be saved.
    """
    path = Path(artifacts_dir) / _REQUEST_FILENAME
    fd, temporary = tempfile.mkstemp(
        dir=path.parent, prefix=f".{path.name}.", suffix=".tmp"
    )
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            json.dump(
                {"schema_version": _SCHEMA_VERSION, **asdict(interrupt)},
                stream,
                indent=2,
                sort_keys=True,
            )
            stream.flush()
            os.fsync(stream.fileno())
        try:
            # Linking fails if the name is taken, which replacing would not.
            os.link(temporary, path)
        except FileExistsError:
            return False
        return True
    finally:
        os.unlink(temporary)


def withdraw_interrupt(artifacts_dir: str | Path, interrupt: MonitorInterrupt) -> None:
    """Remove *interrupt* if it is the saved one.

    For a stop that signalled nothing: the monitor keeps running, and a later
    ``sase monitor stop`` must not restart the agent.
    """
    if load_interrupt(artifacts_dir, interrupt.monitor_id) == interrupt:
        (Path(artifacts_dir) / _REQUEST_FILENAME).unlink(missing_ok=True)


def load_interrupt(
    artifacts_dir: str | Path | None, monitor_id: object
) -> MonitorInterrupt | None:
    """Return the request saved for exactly *monitor_id*, if there is one."""
    payload = _load(artifacts_dir, _REQUEST_FILENAME, monitor_id)
    if payload is None:
        return None
    fields = {
        name: payload.get(name)
        for name in (
            "monitor_id",
            "bead_id",
            "note_event_id",
            "actor",
            "origin",
            "noted_at",
        )
    }
    if not all(isinstance(value, str) for value in fields.values()):
        return None
    return MonitorInterrupt(**fields)  # type: ignore[arg-type]


def load_interrupted_group(
    artifacts_dir: str | Path | None, monitor_id: object
) -> _InterruptedGroup | None:
    """Return what the supervisor recorded about the group, if it did."""
    payload = _load(artifacts_dir, _STOP_FILENAME, monitor_id)
    if payload is None:
        return None
    pgid = payload.get("pgid")
    return _InterruptedGroup(
        empty=payload.get("group_empty") is True,
        pgid=pgid if isinstance(pgid, int) else None,
    )


def finish_interrupted_command(
    artifacts_dir: str | Path | None, monitor_id: object, *, pgid: int | None
) -> None:
    """Clear and record an interrupted command's process group.

    The supervisor calls this once the command it started has exited, or with
    no *pgid* when it never started one. The command's children may have
    ignored the stop, so what is left is killed after the grace period. Does
    nothing without a saved interrupt, and never raises: a missing record means
    the stop was not confirmed.
    """
    try:
        if load_interrupt(artifacts_dir, monitor_id) is None:
            return
        assert artifacts_dir is not None
        empty = pgid is None or clear_group(pgid)
        write_json_marker_atomic(
            Path(artifacts_dir) / _STOP_FILENAME,
            {
                "schema_version": _SCHEMA_VERSION,
                "monitor_id": monitor_id,
                "group_empty": empty,
                "pgid": pgid,
                "checked_at": datetime.now(UTC).isoformat(),
            },
            mkdir_parents=False,
        )
    except Exception:  # noqa: BLE001 - the monitor still has to settle.
        return


def unconfirmed_stop_error(meta: Mapping[str, Any]) -> str | None:
    """Return why an interrupted monitor's stop could not be confirmed.

    While this returns a reason, something may still be writing to the
    monitor's workspace, so nobody may release it or start an agent there.
    """
    recorded = meta.get(INTERRUPT_META_FIELD)
    error = recorded.get("error") if isinstance(recorded, Mapping) else None
    return error if isinstance(error, str) and error else None


def group_is_empty(pgid: int, *, wait_seconds: float = _REAP_GRACE_SECONDS) -> bool:
    """Return whether *pgid* empties within *wait_seconds*. Signals nothing."""
    deadline = time.monotonic() + wait_seconds
    while True:
        try:
            os.killpg(pgid, 0)
        except ProcessLookupError:
            return True
        except PermissionError:
            # Something is there, and it is not ours to signal.
            pass
        if time.monotonic() >= deadline:
            return False
        time.sleep(_POLL_SECONDS)


def clear_group(pgid: int) -> bool:
    """End everything in *pgid*, politely first; return whether it is empty."""
    if pgid <= 1 or pgid == os.getpgrp():
        return False
    if group_is_empty(pgid, wait_seconds=0):
        return True
    # The stop reached the group through its leader. Send it again, because a
    # child the leader started while it was exiting has not seen one.
    _signal_group(pgid, signal.SIGTERM)
    if group_is_empty(pgid, wait_seconds=_KILL_GRACE_SECONDS):
        return True
    _signal_group(pgid, signal.SIGKILL)
    return group_is_empty(pgid)


def _signal_group(pgid: int, signum: int) -> None:
    try:
        os.killpg(pgid, signum)
    except (ProcessLookupError, PermissionError):
        pass


def _load(
    artifacts_dir: str | Path | None, filename: str, monitor_id: object
) -> Mapping[str, Any] | None:
    if not artifacts_dir or not isinstance(monitor_id, str) or not monitor_id:
        return None
    try:
        payload = json.loads((Path(artifacts_dir) / filename).read_text("utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(payload, dict) or payload.get("monitor_id") != monitor_id:
        return None
    return payload


__all__ = [
    "INTERRUPT_META_FIELD",
    "MonitorInterrupt",
    "clear_group",
    "finish_interrupted_command",
    "group_is_empty",
    "load_interrupt",
    "load_interrupted_group",
    "save_interrupt",
    "unconfirmed_stop_error",
    "withdraw_interrupt",
]
