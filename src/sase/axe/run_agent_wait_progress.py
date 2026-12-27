"""How far a wait has come, for a runner that takes it up again.

A wait can outlive the process that began it: the machine restarts, or the
runner hands the wait to the lean waiter and comes back as a new process. From
then on ``waiting.json`` says what is left to wait for, not the prompt. The
marker also knows what happened since: edits, derived epic beads, pinned turns,
resolved dependencies, and the clock.

The clock is an absolute time from the moment it starts, so the time that the
machine was off counts. A wait of a given length saves it in ``wait_until``,
next to its ``wait_duration``. Behind dependencies it starts when they are
released, and ``dependency_release`` says that they were.
"""

from __future__ import annotations

import math
import os
import time
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

from sase.axe.run_agent_wait_markers import (
    DEPENDENCY_RELEASE_FIELD,
    WAIT_RELEASE_SOURCES,
    read_json_dict,
    update_waiting_marker,
    waiting_payload_has_dependencies,
)
from sase.axe.run_agent_wait_ready import wait_is_withdrawn
from sase.core.time import get_timezone


@dataclass(frozen=True)
class DependencyRelease:
    """The moment at which a wait was done with its dependencies."""

    released_at: float
    source: str | None = None
    """One of ``WAIT_RELEASE_SOURCES``, if it is known."""
    satisfied_at: float | None = None


@dataclass(frozen=True)
class _SavedWait:
    """What ``waiting.json`` says about a wait that has begun and not ended."""

    has_dependencies: bool
    has_beads: bool
    duration: float | None
    wait_until: str | None
    """When the agent may start. Missing until the clock of a duration starts."""
    release: DependencyRelease | None
    withdrawn: bool
    """A hijack or a canceled bead ended the wait. It must never release."""
    queued: bool
    """The wait is over, and the marker is the agent's place in the queue."""


def load_saved_wait(artifacts_dir: str, timestamp: str) -> _SavedWait | None:
    """Return the wait that the turn *timestamp* has on disk.

    ``None`` means that there is nothing to take up: no marker, one that cannot
    be read, one of another turn, or one that waits for nothing.
    """
    marker = read_json_dict(Path(artifacts_dir) / "waiting.json")
    if marker is None:
        return None
    withdrawn = wait_is_withdrawn(marker)
    if not withdrawn and marker.get("timestamp") != timestamp:
        return None
    has_dependencies = waiting_payload_has_dependencies(marker)
    duration = _seconds(marker.get("wait_duration"))
    wait_until = _valid_time(marker.get("wait_until"))
    requested_at = marker.get("slot_requested_at")
    queued = isinstance(requested_at, str) and bool(requested_at)
    if not (withdrawn or queued or has_dependencies) and (
        duration is None and wait_until is None
    ):
        return None
    return _SavedWait(
        has_dependencies=has_dependencies,
        has_beads=bool(marker.get("wait_for_beads")),
        duration=duration,
        wait_until=wait_until,
        release=_saved_release(marker) if has_dependencies else None,
        withdrawn=withdrawn,
        queued=queued,
    )


def has_unfinished_wait(artifacts_dir: str, timestamp: str) -> bool:
    """Return whether a turn still has a wait to take up, whatever its prompt says.

    "Run now" removes the wait from the prompt first. A runner that ends before
    it sees the release leaves both markers behind.
    """
    saved = load_saved_wait(artifacts_dir, timestamp)
    return saved is not None and not saved.queued


def start_saved_clock(artifacts_dir: str, duration: float) -> str:
    """Start the clock of a wait whose marker gives only its length."""
    wait_until = iso_time(time.time() + duration)
    update_waiting_marker(
        artifacts_dir, lambda marker: marker.update(wait_until=wait_until)
    )
    return wait_until


def save_dependency_release(
    artifacts_dir: str,
    release: DependencyRelease,
    *,
    duration: float | None,
    wait_until: str | None,
) -> tuple[DependencyRelease, str | None]:
    """Start the time floor behind the dependencies, once.

    Returns the release that counts and the time at which the agent may start,
    if that is still to come. A release that was saved before wins, so taking
    up the wait again never starts the clock again.
    """
    if duration is not None and duration > 0:
        wait_until = iso_time(release.released_at + duration)
    if wait_until is None or epoch_time(wait_until) <= time.time():
        return release, None
    counted, floor = release, wait_until

    def save(marker: dict[str, Any]) -> None:
        nonlocal counted, floor
        if wait_is_withdrawn(marker):
            return
        saved = _saved_release(marker)
        saved_until = _valid_time(marker.get("wait_until"))
        if saved is not None and saved_until is not None:
            counted, floor = saved, saved_until
            return
        marker["wait_until"] = floor
        marker[DEPENDENCY_RELEASE_FIELD] = {
            "released_at": release.released_at,
            "source": release.source,
            "dependencies_satisfied_at": release.satisfied_at,
        }

    update_waiting_marker(artifacts_dir, save)
    return counted, floor


def save_lean_wait_release(
    artifacts_dir: str, timestamp: str, result: Mapping[str, Any]
) -> None:
    """Start the time floor of a wait that the lean waiter just released.

    The runner has its whole bootstrap ahead before it takes up the wait. If the
    machine restarts meanwhile, the result of the lean waiter is gone.
    """
    release = lean_wait_release(result)
    saved = load_saved_wait(artifacts_dir, timestamp)
    if release is None or saved is None or not saved.has_dependencies:
        return
    save_dependency_release(
        artifacts_dir,
        release,
        duration=saved.duration,
        wait_until=saved.wait_until,
    )


def lean_wait_release(result: Mapping[str, Any]) -> DependencyRelease | None:
    """Return the dependency release in a lean waiter's result, if it has one."""
    released_at = _number(result.get("released_at"))
    if result.get("outcome") != "released" or released_at is None:
        return None
    source = result.get("release_source")
    return DependencyRelease(
        released_at,
        source if source in WAIT_RELEASE_SOURCES else None,
        _number(result.get("dependencies_satisfied_at")),
    )


def ready_marker_time(ready_path: str) -> float | None:
    """Return when ``ready.json`` was published, if it is still there."""
    try:
        return os.stat(ready_path).st_mtime
    except OSError:
        return None


def resolved_wait_until(artifacts_dir: str) -> str | None:
    """Return the absolute time that this turn's prompt was found to wait for.

    It stands however often the prompt is read again. The deadline of a wait of
    a given length is not one, because no prompt spells it out.
    """
    for filename in ("agent_meta.json", "waiting.json"):
        record = read_json_dict(Path(artifacts_dir) / filename) or {}
        if record.get("wait_duration") is None:
            wait_until = _valid_time(record.get("wait_until"))
            if wait_until is not None:
                return wait_until
    return None


def iso_time(epoch: float) -> str:
    """Return *epoch* as an ISO 8601 time, in the zone that people read."""
    return datetime.fromtimestamp(epoch, get_timezone()).isoformat()


def epoch_time(value: str) -> float:
    """Return an ISO 8601 time as an epoch. One without a zone is local."""
    parsed = datetime.fromisoformat(value)
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=get_timezone())
    return parsed.timestamp()


def _saved_release(marker: Mapping[str, Any]) -> DependencyRelease | None:
    record = marker.get(DEPENDENCY_RELEASE_FIELD)
    if isinstance(record, dict):
        released_at = _number(record.get("released_at"))
        source = record.get("source")
        if released_at is not None:
            return DependencyRelease(
                released_at,
                source if source in WAIT_RELEASE_SOURCES else None,
                _number(record.get("dependencies_satisfied_at")),
            )
    # Before the record existed, a release showed only in the deadline: no
    # prompt can ask for a duration and an absolute time together.
    duration = _seconds(marker.get("wait_duration"))
    wait_until = _valid_time(marker.get("wait_until"))
    if duration is None or wait_until is None:
        return None
    return DependencyRelease(epoch_time(wait_until) - duration)


def _number(value: object) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    return float(value) if math.isfinite(value) else None


def _seconds(value: object) -> float | None:
    number = _number(value)
    return number if number is not None and number >= 0 else None


def _valid_time(value: object) -> str | None:
    if not isinstance(value, str) or not value:
        return None
    try:
        epoch_time(value)
    except (ValueError, OverflowError, OSError):
        return None
    return value


__all__ = [
    "DependencyRelease",
    "epoch_time",
    "has_unfinished_wait",
    "iso_time",
    "lean_wait_release",
    "load_saved_wait",
    "ready_marker_time",
    "resolved_wait_until",
    "save_dependency_release",
    "save_lean_wait_release",
    "start_saved_clock",
]
