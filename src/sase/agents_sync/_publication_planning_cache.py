"""Transaction-scoped snapshot and roster reuse for targeted hood planning."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path

from sase.agents_sync.publication_roster import HoodRosterSummary, RosterSummaryKey
from sase.agents_sync.v2_models import V2HoodSnapshot

SnapshotKey = tuple[str, str, str]


@dataclass(frozen=True, slots=True)
class CachedSnapshot:
    digest: str
    snapshot: V2HoodSnapshot


# Transaction-scoped reuse of already-validated unselected snapshots. The
# commit-drain transaction enables this around its per-hood publishes so
# several selected hoods share one validation/index load instead of
# re-reading every snapshot file per hood. Cleared on context exit and
# before retry prepares (upstream may have changed). No on-disk schema.
_TARGETED_CACHE_ENABLED = False
_TARGETED_SNAPSHOT_CACHE: dict[str, dict[SnapshotKey, CachedSnapshot]] = {}
_TARGETED_ROSTER_CACHE: dict[str, dict[RosterSummaryKey, HoodRosterSummary]] = {}


@contextmanager
def shared_targeted_planning() -> Iterator[None]:
    """Share validated snapshots across targeted plans in one transaction."""

    global _TARGETED_CACHE_ENABLED
    previous_enabled = _TARGETED_CACHE_ENABLED
    previous_cache = {
        key: dict(value) for key, value in _TARGETED_SNAPSHOT_CACHE.items()
    }
    previous_rosters = {
        key: dict(value) for key, value in _TARGETED_ROSTER_CACHE.items()
    }
    _TARGETED_CACHE_ENABLED = True
    _TARGETED_SNAPSHOT_CACHE.clear()
    _TARGETED_ROSTER_CACHE.clear()
    try:
        yield
    finally:
        _TARGETED_SNAPSHOT_CACHE.clear()
        _TARGETED_SNAPSHOT_CACHE.update(previous_cache)
        _TARGETED_ROSTER_CACHE.clear()
        _TARGETED_ROSTER_CACHE.update(previous_rosters)
        _TARGETED_CACHE_ENABLED = previous_enabled


def invalidate_shared_targeted_planning(repo_root: Path | None = None) -> None:
    """Drop cached snapshots so the next plan reloads from fresh upstream."""

    if repo_root is None:
        _TARGETED_SNAPSHOT_CACHE.clear()
        _TARGETED_ROSTER_CACHE.clear()
        return
    key = str(repo_root.resolve())
    _TARGETED_SNAPSHOT_CACHE.pop(key, None)
    _TARGETED_ROSTER_CACHE.pop(key, None)


def targeted_cache_for(repo_root: Path) -> dict[SnapshotKey, CachedSnapshot] | None:
    if not _TARGETED_CACHE_ENABLED:
        return None
    key = str(repo_root.resolve())
    return _TARGETED_SNAPSHOT_CACHE.setdefault(key, {})


def targeted_roster_cache_for(
    repo_root: Path,
) -> dict[RosterSummaryKey, HoodRosterSummary] | None:
    if not _TARGETED_CACHE_ENABLED:
        return None
    key = str(repo_root.resolve())
    return _TARGETED_ROSTER_CACHE.setdefault(key, {})
