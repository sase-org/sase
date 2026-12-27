"""Why the saved restart state could not be used.

None of these is permission to launch anything.
"""

from __future__ import annotations


class RebootStoreError(RuntimeError):
    """The state cannot be read, trusted or saved."""


class RebootStoreBusy(RebootStoreError):
    """Another process kept the lock for too long. Try again later."""


class RebootStateMoved(RebootStoreError):
    """A newer boot, restart or launch took over. Read the state again."""


__all__ = ["RebootStateMoved", "RebootStoreBusy", "RebootStoreError"]
