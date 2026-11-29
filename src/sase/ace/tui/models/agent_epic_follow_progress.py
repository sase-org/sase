"""Closed/total phase progress for `%wait(for_epic=)` followed epics.

The `[agents]` lane narrates each followed epic as
`↪ <epic> <glyph> <status> · <closed>/<total> phases · since <HH:MM>`.
Row rendering and lane building never touch bead storage, so the counts
are warmed off the event loop by the bead-confirmation warmup and read
here from a small TTL cache. A cold entry renders no count and never
claims the epic is missing.
"""

from __future__ import annotations

from collections import OrderedDict
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Final

from ._fingerprinted_ttl_cache import (
    FINGERPRINTED_TTL_CACHE_MISS,
    FingerprintedTTLCache,
    project_store_fingerprint,
    stamp_for_trusted_read,
)

EpicProgressCacheKey = tuple[str, str]

_CACHE_TTL_SECONDS: Final = 15.0
_CACHE_MISS_TTL_SECONDS: Final = 60.0
_CACHE_MAX_ENTRIES: Final = 256


@dataclass(frozen=True, slots=True)
class _EpicFollowProgress:
    """Memory-only phase progress for one followed epic."""

    closed: int
    total: int
    resolution: str | None = None


_EPIC_FOLLOW_PROGRESS_CACHE: FingerprintedTTLCache[
    EpicProgressCacheKey, _EpicFollowProgress | None
] = FingerprintedTTLCache(
    ttl_seconds=_CACHE_TTL_SECONDS,
    miss_ttl_seconds=_CACHE_MISS_TTL_SECONDS,
    max_entries=_CACHE_MAX_ENTRIES,
)


def _followed_epic_ids(agent: Any) -> tuple[str, ...]:
    """Return the deduplicated epic IDs of FOLLOWING targets this row waits on.

    Only targets still listed in the row's own `waiting_for` contribute,
    mirroring the follow-segment counts. Pure in-memory coercion over the
    already-loaded agent: never touches the filesystem.
    """
    from sase.ace.tui.models.agent_time import wait_display_agent

    # Imported lazily to keep the TUI startup closure lean.
    from sase.core.wait_epic_follow_view import epic_follow_views

    wait_agent = wait_display_agent(agent)  # type: ignore[arg-type]
    allowed = set(wait_agent.waiting_for)
    epic_ids: list[str] = []
    for view in epic_follow_views(wait_agent):
        if view.state != "following" or view.target not in allowed:
            continue
        for epic_id in view.epic_ids:
            if epic_id not in epic_ids:
                epic_ids.append(epic_id)
    return tuple(epic_ids)


def _follow_progress_project_key(agent: Any, wait_agent: Any) -> str | None:
    """Return the bead-store project key for a waiter's followed epics."""
    project_file = getattr(wait_agent, "project_file", None) or getattr(
        agent, "project_file", None
    )
    if not project_file:
        return None
    project_key = Path(str(project_file)).parent.name
    return project_key or None


def _follow_progress_project_fingerprint(project_key: str) -> str | None:
    """Return a stat-only store token for *project_key* without reading rows."""
    return project_store_fingerprint(project_key)


def cached_epic_follow_progress_snapshot(
    agent: Any,
) -> dict[str, _EpicFollowProgress | None]:
    """Return memory-only phase progress for the followed epics of *agent*.

    Missing or expired entries map to `None`: the lane renders no count
    until the warmup resolves them.
    """
    from sase.ace.tui.models.agent_time import wait_display_agent

    wait_agent = wait_display_agent(agent)  # type: ignore[arg-type]
    project_key = _follow_progress_project_key(agent, wait_agent)
    snapshot: dict[str, _EpicFollowProgress | None] = {}
    if project_key is None:
        return dict.fromkeys(_followed_epic_ids(agent))
    for epic_id in _followed_epic_ids(agent):
        value = _EPIC_FOLLOW_PROGRESS_CACHE.get((project_key, epic_id))
        if value is FINGERPRINTED_TTL_CACHE_MISS:
            snapshot[epic_id] = None
        else:
            snapshot[epic_id] = value  # type: ignore[assignment]
    return snapshot


def should_resolve_epic_follow_progress(agent: Any) -> bool:
    """Return whether any followed epic of *agent* needs progress warmup."""
    from sase.ace.tui.models.agent_time import wait_display_agent

    wait_agent = wait_display_agent(agent)  # type: ignore[arg-type]
    project_key = _follow_progress_project_key(agent, wait_agent)
    if project_key is None:
        return False
    return any(
        _EPIC_FOLLOW_PROGRESS_CACHE.should_resolve((project_key, epic_id))
        for epic_id in _followed_epic_ids(agent)
    )


def epic_follow_progress_resolution_reason(agent: Any) -> str | None:
    """Return ``cold`` or ``ttl`` when a followed-epic entry is stale."""
    from sase.ace.tui.models.agent_time import wait_display_agent

    wait_agent = wait_display_agent(agent)  # type: ignore[arg-type]
    project_key = _follow_progress_project_key(agent, wait_agent)
    if project_key is None:
        return None
    reasons = {
        reason
        for epic_id in _followed_epic_ids(agent)
        if (
            reason := _EPIC_FOLLOW_PROGRESS_CACHE.resolution_reason(
                (project_key, epic_id)
            )
        )
        is not None
    }
    if "cold" in reasons:
        return "cold"
    return "ttl" if "ttl" in reasons else None


def _read_epic_follow_progress(
    project_key: str,
    epic_ids: Iterable[str],
) -> dict[str, _EpicFollowProgress | None]:
    """Read closed/total phase progress for *epic_ids* from the bead store.

    Must only be called off the Textual event loop. Epics that cannot be
    resolved map to `None` and never fail the warmup.
    """
    from sase.bead.model import Status
    from sase.bead.store_locator import (
        canonical_beads_dir_for_project,
        open_bead_project_for_beads_dir,
    )

    wanted = list(dict.fromkeys(epic_ids))
    try:
        beads_dir = canonical_beads_dir_for_project(project_key)
        if beads_dir is None:
            return dict.fromkeys(wanted)
        with open_bead_project_for_beads_dir(beads_dir) as bead_project:
            resolved: dict[str, _EpicFollowProgress | None] = {}
            for epic_id in wanted:
                try:
                    children = bead_project.get_epic_children(epic_id)
                except Exception:
                    resolved[epic_id] = None
                    continue
                closed = sum(1 for child in children if child.status is Status.CLOSED)
                resolved[epic_id] = _EpicFollowProgress(
                    closed=closed,
                    total=len(children),
                )
            for epic_id, progress in resolved.items():
                if progress is None:
                    continue
                try:
                    issue = bead_project.show(epic_id)
                except Exception:
                    continue
                if issue.status is Status.CLOSED and issue.resolution is not None:
                    resolved[epic_id] = _EpicFollowProgress(
                        closed=progress.closed,
                        total=progress.total,
                        resolution=issue.resolution.value,
                    )
            return resolved
    except Exception:
        return dict.fromkeys(wanted)


def warm_epic_follow_progress(
    agents: Iterable[Any],
    *,
    telemetry: dict[str, int] | None = None,
) -> set[Any]:
    """Resolve stale followed-epic progress in project batches.

    Returns identities whose cache-visible projection changed. Store
    lookups happen here, so callers must run this off the Textual event
    loop.
    """
    from sase.ace.tui.models.agent_time import wait_display_agent

    agent_list = list(agents)
    if telemetry is not None:
        telemetry["follow_progress_candidates_examined"] = len(agent_list)
    before: dict[Any, tuple[tuple[str, str], ...]] = {}
    for agent in agent_list:
        identity = getattr(agent, "identity", None)
        if identity is None:
            continue
        before[identity] = tuple(
            sorted(
                (epic_id, repr(progress))
                for epic_id, progress in cached_epic_follow_progress_snapshot(
                    agent
                ).items()
            )
        )
    project_epics: dict[str, OrderedDict[str, None]] = {}
    for agent in agent_list:
        wait_agent = wait_display_agent(agent)  # type: ignore[arg-type]
        project_key = _follow_progress_project_key(agent, wait_agent)
        if project_key is None:
            continue
        for epic_id in _followed_epic_ids(agent):
            key = (project_key, epic_id)
            if not _EPIC_FOLLOW_PROGRESS_CACHE.should_resolve(key):
                continue
            project_epics.setdefault(project_key, OrderedDict()).setdefault(
                epic_id,
                None,
            )
    for project_key, epics_by_id in project_epics.items():
        epic_ids = list(epics_by_id)
        if telemetry is not None:
            telemetry["follow_progress_fingerprint_probes"] = (
                telemetry.get("follow_progress_fingerprint_probes", 0) + 1
            )
        current_fingerprint = _follow_progress_project_fingerprint(project_key)
        read_ids = [
            epic_id
            for epic_id in epic_ids
            if not _EPIC_FOLLOW_PROGRESS_CACHE.revalidate(
                (project_key, epic_id), current_fingerprint
            )
        ]
        if not read_ids:
            continue
        if telemetry is not None:
            telemetry["follow_progress_heavy_resolutions"] = (
                telemetry.get("follow_progress_heavy_resolutions", 0) + 1
            )
            telemetry["follow_progress_heavy_items"] = telemetry.get(
                "follow_progress_heavy_items", 0
            ) + len(read_ids)
        resolved = _read_epic_follow_progress(project_key, read_ids)
        for epic_id in read_ids:
            progress = resolved.get(epic_id)
            _EPIC_FOLLOW_PROGRESS_CACHE.set(
                (project_key, epic_id),
                progress,
                stamp=stamp_for_trusted_read(
                    current_fingerprint, trusted=progress is not None
                ),
            )
    changed: set[Any] = set()
    for agent in agent_list:
        identity = getattr(agent, "identity", None)
        if identity is None:
            continue
        previous = before.get(identity)
        if previous is None:
            continue
        current = tuple(
            sorted(
                (epic_id, repr(progress))
                for epic_id, progress in cached_epic_follow_progress_snapshot(
                    agent
                ).items()
            )
        )
        if current != previous:
            changed.add(identity)
    if telemetry is not None:
        telemetry["follow_progress_changed_outcomes"] = len(changed)
        telemetry["follow_progress_unchanged_outcomes"] = max(
            0, len(agent_list) - len(changed)
        )
    return changed


__all__ = [
    "EpicProgressCacheKey",
    "cached_epic_follow_progress_snapshot",
    "should_resolve_epic_follow_progress",
    "warm_epic_follow_progress",
]
