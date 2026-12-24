"""Bounded caches used by associated-plan resolution."""

from __future__ import annotations

from collections import OrderedDict
from collections.abc import Callable
from pathlib import Path
from threading import RLock
from time import monotonic
from typing import Final, Protocol

from sase.sdd.plan_display import (
    plan_file_metadata_from_content,
    unavailable_plan_metadata,
)
from sase.sdd.plan_validate import PlanValidationResult

from ._agent_associated_plan_types import (
    AgentPlanEnrichment,
    PlanAssociationCacheKey,
    PlanFileSignature,
    PlanFileCacheEntry,
    PlanFileMetadata,
    ResolvedPlanAssociation,
)

_CACHE_MAX_ENTRIES = 256
_ASSOCIATION_TTL_SECONDS = 60.0
_NEGATIVE_TTL_SECONDS = 5.0
_CACHE_MISS: Final = object()

_ReadableCheck = Callable[[Path], bool]


class _PlanValidator(Protocol):
    def __call__(
        self,
        content: str,
        tier: str,
        *,
        mode: str = "authoring",
    ) -> PlanValidationResult: ...


class PlanFileCache:
    """Bounded frontmatter cache invalidated by file mtime and size."""

    def __init__(self, *, max_entries: int = _CACHE_MAX_ENTRIES) -> None:
        self._max_entries = max_entries
        self._entries: OrderedDict[Path, PlanFileCacheEntry] = OrderedDict()
        self._lock = RLock()

    def get(
        self,
        path: Path,
        *,
        is_readable: _ReadableCheck,
        validate: _PlanValidator,
    ) -> PlanFileMetadata:
        normalized = path.expanduser().resolve(strict=False)
        now = monotonic()
        try:
            stat = normalized.stat()
            signature: PlanFileSignature | None = (stat.st_mtime_ns, stat.st_size)
        except OSError:
            signature = None

        with self._lock:
            entry = self._entries.get(normalized)
            if entry is not None:
                self._entries.move_to_end(normalized)
                if signature is not None and entry.signature == signature:
                    return entry.metadata
                if (
                    signature is None
                    and entry.signature is None
                    and entry.expires_at is not None
                    and entry.expires_at > now
                ):
                    return entry.metadata

            metadata = self._load(
                normalized,
                exists=signature is not None,
                is_readable=is_readable,
                validate=validate,
            )
            result = PlanFileCacheEntry(
                signature=signature,
                metadata=metadata,
                expires_at=(now + _NEGATIVE_TTL_SECONDS if signature is None else None),
            )
            self._entries[normalized] = result
            self._entries.move_to_end(normalized)
            while len(self._entries) > self._max_entries:
                self._entries.popitem(last=False)
            return metadata

    @staticmethod
    def _load(
        path: Path,
        *,
        exists: bool,
        is_readable: _ReadableCheck,
        validate: _PlanValidator,
    ) -> PlanFileMetadata:
        if not exists:
            return unavailable_plan_metadata(exists=False, readable=False)

        if not is_readable(path):
            return unavailable_plan_metadata(exists=True, readable=False)

        try:
            content = path.read_text(encoding="utf-8")
        except OSError:
            return unavailable_plan_metadata(exists=True, readable=False)
        except UnicodeDecodeError:
            return unavailable_plan_metadata(exists=True, readable=True)

        return plan_file_metadata_from_content(
            content,
            validate=validate,
        )

    def clear(self) -> None:
        with self._lock:
            self._entries.clear()


class PlanAssociationCache:
    """Short-lived cache for direct and bead-derived plan resolution."""

    def __init__(self, *, max_entries: int = _CACHE_MAX_ENTRIES) -> None:
        self._max_entries = max_entries
        self._entries: OrderedDict[
            PlanAssociationCacheKey, tuple[float, ResolvedPlanAssociation]
        ] = OrderedDict()
        self._lock = RLock()

    def get(self, key: PlanAssociationCacheKey) -> ResolvedPlanAssociation | object:
        now = monotonic()
        with self._lock:
            entry = self._entries.get(key)
            if entry is None:
                return _CACHE_MISS
            expires_at, association = entry
            if expires_at <= now:
                del self._entries[key]
                return _CACHE_MISS
            self._entries.move_to_end(key)
            return association

    def set(
        self,
        key: PlanAssociationCacheKey,
        association: ResolvedPlanAssociation,
    ) -> None:
        ttl = (
            _NEGATIVE_TTL_SECONDS
            if (
                association.path is None
                and association.bead_summary is None
                and association.notes is None
            )
            else _ASSOCIATION_TTL_SECONDS
        )
        with self._lock:
            self._entries[key] = (monotonic() + ttl, association)
            self._entries.move_to_end(key)
            while len(self._entries) > self._max_entries:
                self._entries.popitem(last=False)

    def forget_bead(self, project: str, bead_id: str) -> None:
        """Drop what was read from one bead of *project*, whatever asked for it."""
        with self._lock:
            for key in list(self._entries):
                source, value, key_project, *_workspace = key
                if (value, key_project) == (bead_id, project) and source.startswith(
                    "bead"
                ):
                    del self._entries[key]

    def clear(self) -> None:
        with self._lock:
            self._entries.clear()


_PLAN_FILE_CACHE = PlanFileCache()
_PLAN_ASSOCIATION_CACHE = PlanAssociationCache()

# Bounded in-memory peek of the last resolved enrichment per plan-cache key.
# Warmed whenever `resolve_agent_plan_enrichment` returns so the immediate
# (pre-debounce) paint can serve the PLAN lane with zero `Path.stat`/`open`
# calls. Keyed by `associated_plan_cache_key`, which already folds the
# session plan-target selection into the key.
_PEEK_MAX_ENTRIES = 256
# Each entry carries the agent's project, because a bead ID alone names no store.
_plan_enrichment_peek: OrderedDict[
    tuple[object, ...], tuple[str | None, AgentPlanEnrichment]
] = OrderedDict()
_plan_enrichment_peek_lock = RLock()


def peek_cached_agent_plan_enrichment(agent: object) -> AgentPlanEnrichment | None:
    """Return the last resolved enrichment for ``agent`` without any I/O.

    The lookup itself performs zero ``Path.stat``/``open`` calls: it only
    hashes the agent's in-memory plan fields into the peek key. Returns
    ``None`` on a cold miss so the caller renders ``PLAN · resolving…``.
    """
    from .agent_associated_plan import associated_plan_cache_key

    try:
        key = associated_plan_cache_key(agent)  # type: ignore[arg-type]
    except Exception:
        return None
    with _plan_enrichment_peek_lock:
        entry = _plan_enrichment_peek.get(key)
        if entry is None:
            return None
        _plan_enrichment_peek.move_to_end(key)
        return entry[1]


def store_agent_plan_enrichment_peek(
    agent: object,
    enrichment: AgentPlanEnrichment,
) -> None:
    """Warm the zero-I/O peek cache with a freshly resolved enrichment."""
    from ._agent_associated_plan_paths import agent_project_name
    from .agent_associated_plan import associated_plan_cache_key

    key = associated_plan_cache_key(agent)  # type: ignore[arg-type]
    project = agent_project_name(agent)  # type: ignore[arg-type]
    with _plan_enrichment_peek_lock:
        _plan_enrichment_peek[key] = (project, enrichment)
        _plan_enrichment_peek.move_to_end(key)
        while len(_plan_enrichment_peek) > _PEEK_MAX_ENTRIES:
            _plan_enrichment_peek.popitem(last=False)


def forget_bead_plan_enrichment(project: str, bead_id: str) -> None:
    """Drop every cached association and peek that shows one bead of *project*."""
    _PLAN_ASSOCIATION_CACHE.forget_bead(project, bead_id)
    with _plan_enrichment_peek_lock:
        for key, (entry_project, enrichment) in list(_plan_enrichment_peek.items()):
            bead = enrichment.phase_bead
            if bead is not None and (entry_project, bead.id) == (project, bead_id):
                del _plan_enrichment_peek[key]


def clear_agent_plan_enrichment_peek_cache() -> None:
    """Drop all zero-I/O peek entries (test isolation)."""
    with _plan_enrichment_peek_lock:
        _plan_enrichment_peek.clear()
