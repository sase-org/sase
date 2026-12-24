"""Read what a stop left in the turn it went out to.

A stop records itself right before its first signal, under the lock of
:mod:`sase.turns.finish_boundary`. The runner takes that for its own reason to
end, and a later call finds out how far the stop came. It is no stop order: the
canceled bead alone decides whether anybody is stopped.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

#: The ``source`` that the kill marker of a stopped turn names.
STOP_SOURCE = "bead_cancel"

_DELIVERED = frozenset({"killed", "force_killed", "survivors", "permission_denied"})


@dataclass(frozen=True, slots=True)
class StopIntent:
    """One stop that went out to one process."""

    reason: str
    sent_at: float
    delivered: bool
    """A signal reached the process. Without one, nobody was told anything yet."""

    confirmed: bool
    """The turn is proven over, and recorded as stopped."""

    survivor_pids: tuple[int, ...] = ()
    """What the last try could not stop."""


def stop_facts(
    process_identity: str | None,
    canceled_bead_id: str,
    close_event_id: str,
    process_tree: Mapping[int, str] | None = None,
) -> dict[str, Any]:
    """Return what a stop's marker says besides its PID, source and reason."""
    return {
        "process_identity": process_identity,
        "canceled_bead_id": canceled_bead_id,
        "close_event_id": close_event_id,
        "process_tree": {
            str(pid): token for pid, token in (process_tree or {}).items()
        },
    }


def read_stop_intent(
    turn_dir: str | Path, pid: int | None, process_identity: str | None
) -> StopIntent | None:
    """Return the stop that went out to exactly this process, if there is one."""
    from sase.agent._user_kill_intent import bead_cancel_intent

    marker = bead_cancel_intent(turn_dir)
    if (
        marker is None
        or (marker.get("pid") or None) != pid
        or marker.get("process_identity") != process_identity
    ):
        return None
    result = marker.get("result")
    result = result if isinstance(result, Mapping) else {}
    survivors = result.get("survivors")
    sent_at = marker.get("timestamp")
    return StopIntent(
        reason=str(marker.get("reason") or ""),
        sent_at=float(sent_at) if isinstance(sent_at, (int, float)) else 0.0,
        delivered=pid is None or result.get("status") in _DELIVERED,
        confirmed=marker.get("confirmed_at") is not None,
        survivor_pids=tuple(survivors) if isinstance(survivors, list) else (),
    )


__all__ = ["STOP_SOURCE", "StopIntent", "read_stop_intent", "stop_facts"]
