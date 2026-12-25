"""The host-wide lock that lets one approved-launch admission pass run at a time.

Two jobs in different routines run the pass, and each routine has a state folder
of its own. So the lock lies beside the launch journal, not in either folder.

A TaskTriage from before this lock existed admits launches under its own lock
only, and such a process can outlive an update by minutes. It holds that lock
alone, while today's TaskTriage shares it. A pass that shares it too can run
beside today's TaskTriage, and never beside an older one.
"""

from __future__ import annotations

import fcntl
from collections.abc import Iterator
from contextlib import ExitStack, contextmanager
from pathlib import Path

from sase.axe.state import jack_state_dir
from sase.bead.approved_launch import approved_launch_journal_path

_LOCK_FILENAME = "approved_launch.lock"
_OLDER_TRIAGE_LOCK_FILENAME = "bead_task_triage.lock"


@contextmanager
def admission_lock() -> Iterator[str | None]:
    """Hold the lock without ever waiting for it.

    Yields ``None`` when this caller holds it, else who has it instead.
    """
    path = approved_launch_journal_path().with_name(_LOCK_FILENAME)
    with ExitStack() as locks:
        if not locks.enter_context(_flock(path, fcntl.LOCK_EX | fcntl.LOCK_NB)):
            yield "another admission pass is running"
            return
        # A user can move TaskTriage to another routine, so look in all of them.
        for older in sorted(jack_state_dir().glob(f"*/{_OLDER_TRIAGE_LOCK_FILENAME}")):
            if not locks.enter_context(_flock(older, fcntl.LOCK_SH | fcntl.LOCK_NB)):
                yield "a TaskTriage from before an update is still running"
                return
        yield None


@contextmanager
def exclude_older_triage(state_dir: Path) -> Iterator[None]:
    """Wait for an older TaskTriage of this routine, and let no other one start."""
    with _flock(state_dir / _OLDER_TRIAGE_LOCK_FILENAME, fcntl.LOCK_SH):
        yield


@contextmanager
def _flock(path: Path, mode: int) -> Iterator[bool]:
    """Yield whether *path* could be locked. Closing the file unlocks it."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as stream:
        try:
            fcntl.flock(stream.fileno(), mode)
            held = True
        except BlockingIOError:
            held = False
        yield held


__all__ = ["admission_lock", "exclude_older_triage"]
