"""Keep other agents from starting while a planned restart is under way.

This is an ordinary agent hold on the whole machine. It only saves agents that
would be cut off at once. Nothing relies on it: a hold that is lost lets agents
start, and the restart looks at the machine again before it goes on.

The hold is named after its restart, which is saved first. Whoever finds the
restart after a crash therefore knows this one hold, even if the crash came while
it was being armed, and never touches another.
"""

from __future__ import annotations

import os
import time
from collections.abc import Mapping
from typing import Any

from sase.core.agent_hold_facade import (
    arm_agent_hold,
    peek_active_agent_holds,
    release_agent_hold,
)
from sase.reboot.errors import RebootStateMoved
from sase.reboot.owner import RebootOwner

#: How long the hold lasts if nobody renews it. It also ends once the process
#: that armed it is gone.
_HOLD_SECONDS = 600.0
_DISPLAY = "sase reboot"


class LaunchHold:
    """The hold of one restart, armed by the operation that owns it."""

    def __init__(self, owner: RebootOwner, restart_id: str) -> None:
        self._owner = owner
        self._restart_id = restart_id
        self._since: float | None = None
        self._expires_at = 0.0

    def arm(self) -> None:
        """Hold back every agent that waits, is queued or is launched from now on.

        Raises :class:`~sase.reboot.errors.RebootStateMoved` unless the restart is
        saved and still going ahead.
        """
        self._owner.check()
        state = self._owner.store.read()
        record = state.record if state else None
        if (
            not record
            or record["restart_id"] != self._restart_id
            or record["state"] not in {"preparing", "pausing"}
        ):
            raise RebootStateMoved("the restart is not going ahead any more")
        # Launch times are whole seconds. Begin just before this one, so that an
        # agent cannot slip in between the look at the queue and the hold.
        self._since = float(int(time.time()) - 1)
        self._arm(self._since, notify=True)

    def renew(self) -> bool:
        """Make the hold last longer once half of it is over. Call this often.

        Returns whether it still holds. It does not outlast the longest hold that
        the configuration allows, counted from when it was first armed.
        """
        if self._since is None:
            raise ValueError("the hold was never armed")
        self._owner.check()
        now = time.time()
        if self._expires_at - now <= _HOLD_SECONDS / 2:
            if self._expires_at < self._since + _longest():
                self._arm(self._since, notify=False)
        return now < self._expires_at

    def _arm(self, since: float, *, notify: bool) -> None:
        seconds = min(time.time() - since + _HOLD_SECONDS, _longest())
        record = arm_agent_hold(
            armer={
                "kind": "cli",
                "key": _key(self._restart_id),
                "display": _DISPLAY,
                # A restart belongs to no project, and its hold covers them all.
                "project": "home",
                "pid": os.getpid(),
            },
            scope="host",
            pending=True,
            future=True,
            ttl_seconds=seconds,
            now=since,
            notify=notify,
        ).record
        self._expires_at = float(record["expires_at"])


def release_launch_hold(record: Mapping[str, Any]) -> bool:
    """Release the hold of the restart in *record*, if there is one.

    Anybody who owns the restart, or recovers from it, can do this any number of
    times. Raises if the hold is there and cannot be released.
    """
    key, now = _key(str(record["restart_id"])), time.time()
    holds = peek_active_agent_holds(now=now)
    if not any(hold["armer"]["key"] == key for hold in holds):
        return False
    return release_agent_hold(
        key, now=now, display=_DISPLAY, reason="The restart is over"
    )


def _key(restart_id: str) -> str:
    return f"reboot:{restart_id}"


def _longest() -> float:
    from sase.config.core import get_agent_hold_max_ttl_seconds

    return get_agent_hold_max_ttl_seconds()


__all__ = ["LaunchHold", "release_launch_hold"]
