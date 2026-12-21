"""Self-heal: turn drift witnesses into bounded exact deltas.

Capacity reports and project refresh pulses both observe change the watcher
and token gates would otherwise drop: capacity drift only emits telemetry,
and pulse-only token drift is an explicit skip. Both feed the existing
exact-delta queue instead of starting new refresh paths, so quiet ticks keep
their O(1) stat-only shape and the scheduler-ownership invariant
("outstanding work always has a runner") still holds.
"""

from __future__ import annotations

import logging
import time
from pathlib import Path
from typing import Any

log = logging.getLogger(__name__)

# Capacity drift enqueue bounds: one fast-path-sized batch per interval so a
# flapping estimate/report pair cannot keep the delta queue hot. The interval
# matches the drift telemetry throttle; the batch matches the scalar-only
# fast-path incoming cap so a drift batch also applies while composing.
CAPACITY_DRIFT_DELTA_MAX_DIRS = 16
CAPACITY_DRIFT_DELTA_MIN_INTERVAL_SECONDS = 60.0

# Pulse bridge bounds: one rotating-batch-sized slice of a pulsed project's
# in-memory candidates per tick, mirroring the terminal-poll batch bound.
PULSE_BRIDGE_MAX_DIRS = 32


def enqueue_capacity_drift_delta(
    app: Any,
    differing_dirs: tuple[str, ...],
) -> int:
    """Enqueue capacity-drift dirs as a rate-limited exact delta.

    Returns the number of dirs enqueued. No-op when there is nothing to
    enqueue, the shared queue entry point is absent (partial fakes), or the
    minimum interval has not elapsed since the last drift enqueue.
    """
    if not differing_dirs:
        return 0
    enqueue = getattr(app, "_enqueue_agent_artifact_delta_dirs", None)
    if not callable(enqueue):
        return 0
    now = time.monotonic()
    last = float(getattr(app, "_capacity_drift_delta_mono", 0.0) or 0.0)
    if last and now - last < CAPACITY_DRIFT_DELTA_MIN_INTERVAL_SECONDS:
        return 0
    app._capacity_drift_delta_mono = now
    bounded = [Path(item) for item in differing_dirs[:CAPACITY_DRIFT_DELTA_MAX_DIRS]]
    try:
        enqueue(bounded)
    except Exception:
        log.debug("capacity drift delta enqueue failed", exc_info=True)
        return 0
    mark_dirty = getattr(app, "_mark_agents_dirty", None)
    if callable(mark_dirty):
        try:
            mark_dirty()
        except Exception:
            log.debug("capacity drift dirty mark failed", exc_info=True)
    return len(bounded)


def bridge_project_pulse_to_delta(app: Any, current_tokens: Any) -> None:
    """Enqueue a bounded exact delta for pulse-only project drift.

    A project refresh pulse carries no exact row, and the Agents token rule
    treats pulse-only drift as a skip while the watcher looks active. When
    that is all the token shows, this bridge resolves the pulsed project to
    its in-memory candidates (live rows plus terminal rows inside the watch
    grace) and enqueues them as an exact delta. Content, artifacts, or
    membership drift still takes the normal broad path.
    """
    try:
        from ._surface_tokens import agents_pulse_bridge_projects

        current = current_tokens.agents if current_tokens is not None else None
        last_token = app._last_surface_token("agents")
        projects = agents_pulse_bridge_projects(current, last_token)
        if not projects:
            return
        candidates = _pulse_bridge_candidate_dirs(app, projects)
        if not candidates:
            return
        enqueue = getattr(app, "_enqueue_agent_artifact_delta_dirs", None)
        if not callable(enqueue):
            return
        enqueue(candidates)
        mark_dirty = getattr(app, "_mark_agents_dirty", None)
        if callable(mark_dirty):
            mark_dirty()
    except Exception:
        log.debug("project pulse bridge failed", exc_info=True)


def _pulse_bridge_candidate_dirs(
    app: Any,
    projects: tuple[str, ...],
) -> list[Path]:
    """Return bounded in-memory candidate dirs for the pulsed projects."""
    from sase.core.paths import sase_projects_dir

    wanted = set(projects)
    try:
        projects_root = sase_projects_dir().expanduser().resolve()
    except Exception:
        return []
    try:
        from ..agents._live_watch_coverage import _row_needs_live_watch

        from sase.core.time import local_now

        now = local_now()
    except Exception:
        return []
    roster = (
        getattr(app, "_agents_with_children", None) or getattr(app, "_agents", ()) or ()
    )
    candidates: list[Path] = []
    seen: set[str] = set()
    for agent in roster:
        if len(candidates) >= PULSE_BRIDGE_MAX_DIRS:
            break
        try:
            if not _row_needs_live_watch(agent, now=now):
                continue
        except Exception:
            continue
        get_dir = getattr(agent, "get_artifacts_dir", None)
        if not callable(get_dir):
            continue
        try:
            artifacts_dir = get_dir()
        except Exception:
            continue
        if not isinstance(artifacts_dir, str) or not artifacts_dir:
            continue
        try:
            relative = (
                Path(artifacts_dir).expanduser().resolve().relative_to(projects_root)
            )
        except (OSError, ValueError):
            continue
        if not relative.parts or relative.parts[0] not in wanted:
            continue
        key = str(Path(artifacts_dir).expanduser())
        if key in seen:
            continue
        seen.add(key)
        candidates.append(Path(artifacts_dir))
    return candidates
