"""Let one call at a time stop the agents of a bead.

A call holds the beads it was asked about for itself, and shares every bead
above them. So a call for a bead and one for anything below it exclude each
other, which also keeps two calls from stopping the same turn. Calls for two
beads side by side do not.
"""

from __future__ import annotations

import fcntl
import hashlib
import threading
import time
from collections.abc import Iterable
from pathlib import Path
from typing import TextIO

from sase.agent.bead_stop.scope import BeadScope

_POLL_SECONDS = 0.05


class BeadLocks:
    """Locks that are given back once everybody who shares them is done.

    A call can return while one of its threads still stops somebody. Nobody
    else may begin with that turn until the thread is done.
    """

    def __init__(self, files: list[TextIO]) -> None:
        self._files = files
        self._holders = 1
        self._mutex = threading.Lock()

    def share(self) -> None:
        """Add a holder, who has to call :meth:`release` too."""
        with self._mutex:
            self._holders += 1

    def release(self) -> None:
        with self._mutex:
            self._holders -= 1
            if self._holders == 0:
                _close(self._files)


def lock_beads(
    scope: BeadScope, bead_ids: Iterable[str], *, timeout: float
) -> BeadLocks | None:
    """Lock *bead_ids*, or return ``None`` if another call still has one.

    Every caller takes its locks in the same order, so none can block another
    for good.
    """
    wanted = {bead_id for bead_id in bead_ids if bead_id in scope.beads}
    above = {bead_id: set(scope.ancestors(bead_id)) for bead_id in wanted}
    # The lock on a requested bead covers what was requested below it.
    own = {bead_id for bead_id in wanted if not wanted & above[bead_id]}
    shared = {ancestor for bead_id in own for ancestor in above[bead_id]}
    until = time.monotonic() + timeout
    files: list[TextIO] = []
    try:
        for bead_id in sorted(own | shared):
            path = _lock_path(scope.project, bead_id)
            path.parent.mkdir(parents=True, exist_ok=True)
            file = path.open("a", encoding="utf-8")
            files.append(file)
            mode = fcntl.LOCK_EX if bead_id in own else fcntl.LOCK_SH
            if not _flock(file, mode, until):
                _close(files)
                return None
    except BaseException:
        _close(files)
        raise
    return BeadLocks(files)


def _flock(file: TextIO, mode: int, until: float) -> bool:
    while True:
        try:
            fcntl.flock(file.fileno(), mode | fcntl.LOCK_NB)
            return True
        except BlockingIOError:
            if time.monotonic() >= until:
                return False
            time.sleep(_POLL_SECONDS)


def _close(files: list[TextIO]) -> None:
    """Give the locks back. Closing a file is what unlocks it."""
    while files:
        files.pop().close()


def _lock_path(project: str, bead_id: str) -> Path:
    from sase.core.paths import sase_subdir

    identity = hashlib.sha256(f"{project}\0{bead_id}".encode()).hexdigest()
    return sase_subdir("locks") / "bead-stops" / f"{identity}.lock"


__all__ = ["BeadLocks", "lock_beads"]
