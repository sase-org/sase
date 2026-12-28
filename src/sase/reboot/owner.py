"""Who may run a planned restart of this machine, or call it off.

One operation at a time owns that, from before its first change to its last. The
lock says so, not a PID or how long a step takes: the kernel frees it when the
owner dies, and only then. It is not the lock of
:class:`~sase.reboot.store.RebootStore`, which protects single changes and is
never held for long.
"""

from __future__ import annotations

import fcntl
import os
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

from sase.reboot.errors import RebootStoreBusy, RebootStoreError
from sase.reboot.store import RebootStore

_held: set[int] = set()
"""The lock descriptors of this process."""


class RebootOwned(RebootStoreBusy):
    """Another operation runs the restart, or is calling it off."""


class RebootOwner:
    """Proof that the caller owns the restart. Only :func:`own_reboot` makes one."""

    def __init__(self, store: RebootStore, fd: int) -> None:
        self.store = store
        self._fd = fd
        self._pid = os.getpid()

    def check(self) -> None:
        """Raise :class:`RebootOwned` once this is no proof any more."""
        if self._fd not in _held or self._pid != os.getpid():
            raise RebootOwned("this process does not own the restart any more")


@contextmanager
def own_reboot(store: RebootStore) -> Iterator[RebootOwner]:
    """Own this machine's restart for the block, or raise :class:`RebootOwned`.

    This never waits. What the caller read before may have changed by now, so
    read the boot, the restart and its state again in the block.
    """
    path = _lock_path(store)
    try:
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        # Python opens it so that no program started from here inherits it.
        fd = os.open(path, os.O_RDWR | os.O_CREAT, 0o600)
    except OSError as error:
        raise RebootStoreError(f"cannot open {path}: {error}") from error
    _held.add(fd)
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as error:
            raise RebootOwned("another operation owns the restart") from error
        except OSError as error:
            raise RebootStoreError(f"cannot lock {path}: {error}") from error
        yield RebootOwner(store, fd)
    finally:
        # A forked child gave up its copy already, and must not unlock ours.
        if fd in _held:
            _held.discard(fd)
            os.close(fd)


def _lock_path(store: RebootStore) -> Path:
    return store.path.with_suffix(".owner.lock")


def _forget_in_child() -> None:
    """A fork shares the lock and would keep it when its parent is gone."""
    for fd in _held:
        os.close(fd)
    _held.clear()


os.register_at_fork(after_in_child=_forget_in_child)


__all__ = ["RebootOwned", "RebootOwner", "own_reboot"]
