"""Pin plugin entry-point discovery across a mid-run install swap.

A long-lived runner can outlive a ``sase dev update`` that rebuilds the
uv-tool environment. ``importlib.metadata.entry_points`` then re-reads
directory listings that a swap can hide, so a later VCS or LLM lookup
misses plugins this process already imported. The helper records the
boot-time objects and falls back to them only when live metadata is
missing names from that snapshot.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
import importlib
import importlib.metadata
import logging
from typing import Any

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class _SnapshotEntryPoint:
    """Boot-time entry point whose ``load()`` returns the cached object."""

    group: str
    name: str
    value: str
    module: str
    loaded: object

    def load(self) -> object:
        """Return the object loaded when the snapshot was recorded."""
        return self.loaded


_SNAPSHOTS: dict[str, tuple[_SnapshotEntryPoint, ...]] = {}
_WARNED_GROUPS: set[str] = set()


def record_entry_point_snapshot(group: str) -> int:
    """Load live entry points for *group* and pin them, first-wins.

    Returns the number of entry points successfully loaded into the
    snapshot. A later call never overwrites the boot-time view. Load
    failures are logged at debug level and skipped.
    """
    existing = _SNAPSHOTS.get(group)
    if existing is not None:
        return len(existing)

    recorded: list[_SnapshotEntryPoint] = []
    for ep in _live_entry_points(group):
        try:
            loaded = ep.load()
        except Exception as exc:  # noqa: BLE001 - one bad plugin must not fail boot
            logger.debug("Entry-point snapshot skipped %s:%s: %s", group, ep.name, exc)
            continue
        recorded.append(
            _SnapshotEntryPoint(
                group=group,
                name=ep.name,
                value=ep.value,
                module=ep.module,
                loaded=loaded,
            )
        )
    _SNAPSHOTS[group] = tuple(recorded)
    return len(recorded)


def resilient_entry_points(group: str, *, expect: str | None = None) -> list[Any]:
    """Return live entry points, recovering or falling back after a swap.

    Uses live metadata while it still shows every boot-time plugin (and
    *expect*, when given). Otherwise invalidates caches and rescans once.
    If the rescan is still missing names and a snapshot exists, returns
    the boot-time objects plus any live-only names.
    """
    snapshot = _SNAPSHOTS.get(group)
    live = _live_entry_points(group)
    if _view_is_healthy(live, snapshot, expect):
        return live

    importlib.invalidate_caches()
    live = _live_entry_points(group)
    if _view_is_healthy(live, snapshot, expect):
        return live
    if snapshot is None:
        return live
    return _degraded_view(group, live, snapshot, expect)


def _live_entry_points(group: str) -> list[importlib.metadata.EntryPoint]:
    return list(importlib.metadata.entry_points(group=group))


def _view_is_healthy(
    live: Sequence[Any],
    snapshot: tuple[_SnapshotEntryPoint, ...] | None,
    expect: str | None,
) -> bool:
    live_names = {ep.name for ep in live}
    if snapshot is not None and any(ep.name not in live_names for ep in snapshot):
        return False
    return expect is None or expect in live_names


def _degraded_view(
    group: str,
    live: Sequence[Any],
    snapshot: tuple[_SnapshotEntryPoint, ...],
    expect: str | None,
) -> list[Any]:
    live_names = {ep.name for ep in live}
    _warn_once(group, snapshot, live_names, expect)
    snapshot_names = {ep.name for ep in snapshot}
    extras = [ep for ep in live if ep.name not in snapshot_names]
    return [*snapshot, *extras]


def _warn_once(
    group: str,
    snapshot: tuple[_SnapshotEntryPoint, ...],
    live_names: set[str],
    expect: str | None,
) -> None:
    if group in _WARNED_GROUPS:
        return
    _WARNED_GROUPS.add(group)
    missing = [ep.name for ep in snapshot if ep.name not in live_names]
    if expect is not None and expect not in live_names and expect not in missing:
        missing.append(expect)
    logger.warning(
        "%s plugin metadata is missing %s; using the plugins this process "
        "booted with, probably because an install was swapped under a live "
        "process",
        group,
        ", ".join(missing) if missing else "plugins",
    )
