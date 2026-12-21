"""Re-arm inotify coverage for live and recently finished agent dirs.

Startup watches are shard-bounded and never include pre-existing 14-digit
agent directories. After each agents load, install watches for live rows
(WAITING / QUEUED / QUESTION / plan-review, in-flight, pending gates) and
for terminal rows still inside the post-``stop_time`` grace, then prune
watches for loaded terminal rows past that grace so coverage self-heals
after ACE start, ``os.execvp`` hot-restart, or a missed ``IN_CREATE``.
"""

from __future__ import annotations

import logging
from datetime import datetime, timedelta
from pathlib import Path
from typing import TYPE_CHECKING, Any

from sase.core.time import local_now, to_local

from ..event_refresh._constants import _LIVE_FILE_REFRESH_STATUSES
from ...models.agent_session_members import (
    agent_row_is_in_flight,
    gate_row_is_settled,
)

if TYPE_CHECKING:
    from ...models import Agent

log = logging.getLogger(__name__)

MAX_LIVE_AGENT_WATCHES = 256
# Reviewer decision ``terminal_grace = ten_min``: keep inotify on a finished
# row long enough to catch finalizer, publication, and plan-handoff writes.
TERMINAL_WATCH_GRACE = timedelta(minutes=10)

_live_watch_cap_warning_emitted = False


def poll_agent_status_is_inflight(agent: Any) -> bool:
    """Return whether the in-flight marker poll should include *agent*."""
    try:
        if agent_row_is_in_flight(agent):
            return True
    except AttributeError:
        pass
    if getattr(agent, "stop_time", None) is not None:
        return False
    if getattr(agent, "status", None) == "STARTING":
        return True
    return getattr(agent, "status", None) in _LIVE_FILE_REFRESH_STATUSES


def _row_needs_live_watch(agent: Agent, *, now: datetime | None = None) -> bool:
    """Return whether one row must keep inotify coverage.

    Pending gate rows are still live: after the first load their meta keeps
    changing (gate result fields, claim holder, answer / settling state).
    Terminal rows keep coverage for ``TERMINAL_WATCH_GRACE`` after
    ``stop_time`` so post-turn writers still have a watch.
    """
    try:
        if agent_row_is_in_flight(agent):
            return True
    except AttributeError:
        pass
    if getattr(agent, "status", None) in _LIVE_FILE_REFRESH_STATUSES:
        return True
    if bool(getattr(agent, "is_gate", False)) and not gate_row_is_settled(agent):
        return True
    clock = local_now() if now is None else now
    return _row_within_terminal_watch_grace(agent, now=clock)


def _row_within_terminal_watch_grace(agent: Agent, *, now: datetime) -> bool:
    stop_time = getattr(agent, "stop_time", None)
    if not isinstance(stop_time, datetime):
        return False
    try:
        age = to_local(now) - to_local(stop_time)
    except (OverflowError, TypeError, ValueError):
        return False
    return age <= TERMINAL_WATCH_GRACE


def _live_watch_priority(agent: Agent) -> int:
    """Higher values win the live-watch cap; in-flight rows beat the rest."""
    try:
        if agent_row_is_in_flight(agent):
            return 2
    except AttributeError:
        pass
    if getattr(agent, "status", None) in _LIVE_FILE_REFRESH_STATUSES:
        return 1
    if bool(getattr(agent, "is_gate", False)) and not gate_row_is_settled(agent):
        return 1
    return 0


def rearm_live_agent_watch_coverage(app: Any) -> None:
    """Ensure live artifact dirs are watched and prune loaded terminal dirs.

    Uses the already-loaded roster and ``get_artifacts_dir()`` only; it
    must not add other disk lookups. No-ops when the watcher is absent.
    """
    watcher = getattr(app, "_fs_watcher", None)
    if watcher is None:
        return
    ensure_watches = getattr(watcher, "ensure_watches", None)
    prune_watches = getattr(watcher, "prune_agent_dir_watches", None)
    if not callable(ensure_watches) and not callable(prune_watches):
        return

    now = local_now()
    in_flight_by_dir: dict[str, tuple[tuple[int, str, str], Path]] = {}
    terminal_by_dir: dict[str, Path] = {}
    for agent in getattr(app, "_agents_with_children", None) or ():
        artifact_dir = _agent_watch_dir(agent)
        if artifact_dir is None:
            continue
        key = str(artifact_dir)
        if _row_needs_live_watch(agent, now=now):
            in_flight_by_dir[key] = (_live_watch_sort_key(agent), artifact_dir)
            terminal_by_dir.pop(key, None)
        elif key not in in_flight_by_dir:
            terminal_by_dir[key] = artifact_dir

    ensure_paths = [
        path
        for _, path in sorted(
            in_flight_by_dir.values(),
            key=lambda item: item[0],
            reverse=True,
        )
    ]
    global _live_watch_cap_warning_emitted  # noqa: PLW0603
    if len(ensure_paths) > MAX_LIVE_AGENT_WATCHES:
        if not _live_watch_cap_warning_emitted:
            log.warning(
                "live agent watch cap (%d) reached; in-flight dirs kept first",
                MAX_LIVE_AGENT_WATCHES,
            )
            _live_watch_cap_warning_emitted = True
        ensure_paths = ensure_paths[:MAX_LIVE_AGENT_WATCHES]

    if callable(ensure_watches) and ensure_paths:
        ensure_watches(ensure_paths)
    if callable(prune_watches) and terminal_by_dir:
        prune_watches(terminal_by_dir.values())


def _agent_watch_dir(agent: Agent) -> Path | None:
    get_artifacts_dir = getattr(agent, "get_artifacts_dir", None)
    if not callable(get_artifacts_dir):
        return None
    try:
        artifacts_dir = get_artifacts_dir()
    except Exception:  # noqa: BLE001 - coverage must never fail an agents apply
        return None
    if not isinstance(artifacts_dir, str) or not artifacts_dir:
        return None
    return Path(artifacts_dir)


def _live_watch_sort_key(agent: Agent) -> tuple[int, str, str]:
    start = getattr(agent, "start_time", None)
    start_key = start.strftime("%Y%m%d%H%M%S") if start is not None else ""
    return (
        _live_watch_priority(agent),
        start_key,
        getattr(agent, "raw_suffix", None) or "",
    )
