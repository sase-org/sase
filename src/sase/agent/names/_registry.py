"""Persistent reservation index for permanent agent names.

Registry rebuilds scan artifacts across every project lifecycle state so
archiving or closing a project does not free names that still belong to stored
agent history.
"""

from __future__ import annotations

from collections.abc import Collection, Iterator, Mapping
from contextlib import AbstractContextManager, contextmanager, nullcontext
from contextvars import ContextVar
import os
from pathlib import Path
import time
from typing import TYPE_CHECKING, Any, NamedTuple, NoReturn

from sase.agent.names._registry_facade_batch import bind_registry_batch
from sase.agent.names._registry_facade_mutations import bind_registry_mutations
from sase.agent.names._registry_facade_queries import bind_registry_queries
from sase.agent.names._registry_entries import (
    dotted_namespace_prefixes as _dotted_namespace_prefixes,
    entry_belongs_to_artifact as _entry_belongs_to_artifact,
    entry_has_other_claim_owner as _entry_has_other_claim_owner,
    entry_has_other_owner as _entry_has_other_owner,
    entry_owner_missing as _entry_owner_missing,
    owner_from_artifact_name as _owner_from_artifact_name,
)
from sase.agent.names._registry_mutation_support import RegistryMutationOperations
from sase.agent.names.registry_freshness import (
    agent_name_registry_freshness_token,
    invalidate_agent_name_registry_freshness,
)
from sase.agent.names._registry_scan import (
    collect_artifact_entries as _collect_artifact_entries,
    collect_changed_source_entries as _collect_changed_source_entries,
    collect_dismissed_bundle_entries as _collect_dismissed_bundle_entries,
    collect_inflight_claim_entries as _collect_inflight_claim_entries,
    collect_owner_namespace_entries as _collect_owner_namespace_entries,
    collect_planned_reservation_entries as _collect_planned_reservation_entries,
    later_sources_are_covered as _later_sources_are_covered,
    NameSources,
    NameSourcesIncompleteError,
    scan_name_sources as _scan_name_sources,
    SourceEntries,
)
from sase.agent.names._registry_store import (
    INDEX_FILENAME,
    SCAN_VERSION as _SCAN_VERSION,
    SCHEMA_VERSION,
    carried_stamp as _carried_stamp,
    file_signature as _store_file_signature,
    read_registry as _store_read_registry,
    registry_data as _store_registry_data,
    registry_file_is_stale as _store_registry_file_is_stale,
    registry_path as _store_registry_path,
    remember_source_signature as _remember_source_signature,
    reset_proven_sources as _reset_proven_sources,
    scanned_stamp as _scanned_stamp,
    source_signature_load_session as _store_source_signature_load_session,
    sources_are_current as _sources_are_current,
    write_registry as _store_write_registry,
)
from sase.core.agent_identity_facade import (
    AgentIdentitySnapshot,
    current_owner_agent_name_lookup_candidates,
    present_agent_name,
)

if TYPE_CHECKING:
    from sase.agent.names._registry_batch import RegisteredNameRegistryBatchHooks
    from sase.agent.names._registry_release import NameRelease


class _CachedRegistry(NamedTuple):
    """The registry as one version of its file held it."""

    path: Path
    signature: tuple[int, ...]
    data: dict[str, Any]


# Always replaced as a whole: another thread must never pair one version's
# signature with another version's entries.
_CACHE: _CachedRegistry | None = None
_LOAD_SESSION_ACTIVE: ContextVar[bool] = ContextVar(
    "agent_name_registry_load_session_active",
    default=False,
)

# A cache hit's own file signature is cheap to check; the expensive part is
# proving the artifact/dismissed-bundle sources it was built from have not
# moved (``_registry_file_is_stale``). Memoize a "proved not stale" result
# against the in-process freshness generation plus a short TTL, so a burst of
# loads inside one paint or launch flow pays that proof at most once. Any
# registry mutation bumps the generation (via
# ``invalidate_agent_name_registry_freshness``), which invalidates the memo
# immediately regardless of the TTL.
#
# What the memo trades away is visibility of artifact directories that appear
# or vanish without a registry write -- another process's launch, a manual
# wipe -- for up to one TTL. Reads that only display registry state can absorb
# that; reads that decide whether a name is free cannot, because a stale
# "free" answer hands out a name someone else already owns. Reservation reads
# therefore go through ``_load_registry_for_reservations`` and skip the memo.
_STALE_PROOF_TTL_SECONDS = 2.0
_STALE_PROOF_GENERATION: int | None = None
_STALE_PROOF_MONOTONIC: float | None = None


def _registry_path() -> Path:
    """Return the durable agent-name registry path."""
    return _store_registry_path()


def _reservation_batch_hooks() -> RegisteredNameRegistryBatchHooks:
    """Bind private registry internals for the batch transaction helper."""
    from sase.agent.names._registry_batch import RegisteredNameRegistryBatchHooks

    return RegisteredNameRegistryBatchHooks(
        mutation_lock=_registry_mutation_lock,
        mutation_operations=_mutation_operations,
        load_name_registry=load_name_registry,
        registry_path=_registry_path,
        read_registry=_read_registry,
        save_entries_locked=_save_entries_locked,
        registry_file_is_stale=_registry_file_is_stale,
        file_signature=_file_signature,
    )


def _mutation_operations() -> RegistryMutationOperations:
    """Bind mutation dependencies through this compatibility facade."""
    return RegistryMutationOperations(
        lock=_prepared_mutation_lock,
        load=load_name_registry,
        release_lock=_registry_mutation_lock,
        load_stored=lambda: _stored_registry(_registry_path()) or {"entries": {}},
        save_entries=_save_entries,
        owner_from_artifact_name=_owner_from_artifact_name,
        entry_belongs_to_artifact=_entry_belongs_to_artifact,
        entry_has_other_owner=_entry_has_other_owner,
        entry_has_other_claim_owner=_entry_has_other_claim_owner,
        dotted_namespace_prefixes=_dotted_namespace_prefixes,
        equivalent_entry=_equivalent_entry,
        raise_name_collision=_raise_name_collision,
        raise_container_name_collision=_raise_container_name_collision,
        lowest_name_suggestion=lowest_name_suggestion,
    )


def _equivalent_entry(
    entries: Mapping[str, Any],
    durable_name: str,
    identity: AgentIdentitySnapshot,
) -> tuple[str, dict[str, Any] | None]:
    """Return the exact-first stored key and owner for a local identity."""
    for candidate in current_owner_agent_name_lookup_candidates(durable_name, identity):
        entry = entries.get(candidate)
        if isinstance(entry, dict):
            return candidate, entry
    return durable_name, None


def _raise_name_collision(name: str) -> NoReturn:
    from sase.agent.names._common import NameCollisionError

    visible_name = present_agent_name(name)
    suggestion = lowest_name_suggestion(visible_name)
    raise NameCollisionError(
        f"agent name '{visible_name}' is already taken; try '{suggestion}'"
    )


def _raise_container_name_collision(name: str, entry: dict[str, Any]) -> NoReturn:
    from sase.agent.names._common import NameCollisionError

    name = present_agent_name(name)
    if entry.get("container_kind") == "clan":
        raise NameCollisionError(
            f"agent name '{name}' is reserved for clan '{name}'; "
            f"choose a name inside the clan hood, such as '{name}.member'"
        )
    if entry.get("container_kind") == "owner_namespace":
        raise NameCollisionError(
            f"agent name '{name}' is reserved as a foreign owner namespace"
        )
    raise NameCollisionError(
        f"agent name '{name}' is reserved for agent session '{name}'; "
        "attach a member with %i(suffix, session=parent) instead"
    )


def load_name_registry(*, trust_stale_proof_memo: bool = True) -> dict[str, Any]:
    """Load the name registry, rebuilding once when absent or stale.

    Pass ``trust_stale_proof_memo=False`` to force the full staleness proof
    even when a recent one is memoized; see ``_load_registry_for_reservations``.

    Raises:
        NameSourcesIncompleteError: If the registry has to be rebuilt and some
            agent files cannot be read. The error holds the stored entries.
    """
    path = _registry_path()
    generation = agent_name_registry_freshness_token()
    data = _current_cache(path)
    if data is not None and (
        _LOAD_SESSION_ACTIVE.get()
        or (trust_stale_proof_memo and _stale_proof_memo_valid())
    ):
        return data

    from sase.agent.launch_timing import active_launch_timing_recorder

    timer = active_launch_timing_recorder()
    if data is None:
        with (
            nullcontext()
            if timer is None
            else timer.stage(
                "registry_read", allocation_read=not trust_stale_proof_memo
            )
        ):
            data = _read_and_cache_registry(path)
    stale = data is not None and _registry_file_is_stale(data)
    if stale and _current_cache(path) is None:
        # Another process replaced the file during the proof, and may have
        # rebuilt it from the same sources.
        data = _read_and_cache_registry(path)
        stale = data is not None and _registry_file_is_stale(data)
    if data is None or stale:
        reason = "missing_or_invalid" if data is None else "stale"
        with (
            nullcontext()
            if timer is None
            else timer.stage("registry_rebuild_reason", reason=reason)
        ):
            return _rebuild_for_load(data)

    _record_stale_proof_memo(generation)
    return data


def _rebuild_for_load(stored: dict[str, Any] | None) -> dict[str, Any]:
    """Rebuild a stale registry, attaching what is *stored* to a failure."""
    try:
        return rebuild_name_registry()
    except NameSourcesIncompleteError as exc:
        if stored is not None:
            exc.known_entries = stored["entries"]
        raise


@contextmanager
def name_registry_load_session() -> Iterator[None]:
    """Reuse one validated registry snapshot during a bounded import loop."""

    with _store_source_signature_load_session():
        token = _LOAD_SESSION_ACTIVE.set(True)
        try:
            yield
        finally:
            _LOAD_SESSION_ACTIVE.reset(token)


_REBUILD_LOCK_RETRIES = 3


def rebuild_name_registry(*, release: NameRelease | None = None) -> dict[str, Any]:
    """Rebuild the registry by scanning existing artifacts and dismissed bundles.

    Source parsing happens outside the allocation lock. The lock covers only
    the merge of in-flight reservations, a check for owners that appeared since
    the scan began, and the registry write. A rebuild never discards a live
    claim it cannot disprove. When somebody else wrote the registry meanwhile,
    their result is used if it is current, and this scan if that is. A new
    owner invalidates the attempt, and so does a removed import; a bounded retry rescans, and a last-resort locked
    rebuild preserves correctness under sustained races.

    *release* names the reservations that a finished wipe frees.

    Raises:
        NameSourcesIncompleteError: If some agent files cannot be read. The
            registry file then stays as it is.
    """
    from sase.agent.launch_timing import active_launch_timing_recorder

    timer = active_launch_timing_recorder()
    identity = AgentIdentitySnapshot.current()
    path = _registry_path()
    for _attempt in range(_REBUILD_LOCK_RETRIES):
        try:
            before_sig = _file_signature(path)
        except OSError:
            before_sig = None
        sources = _scan_name_sources()
        entries = _collect_rebuild_source_entries(identity, sources)
        with (
            nullcontext()
            if timer is None
            else timer.stage("registry_rebuild", rebuilds=1, source_scan_unlocked=True)
        ):
            with _registry_mutation_lock():
                committed = _commit_rebuild_locked(
                    entries,
                    path=path,
                    before_sig=before_sig,
                    identity=identity,
                    sources=sources,
                    release=release,
                )
        if committed is not None:
            return committed
    with (
        nullcontext()
        if timer is None
        else timer.stage("registry_rebuild", rebuilds=1, locked_fallback=True)
    ):
        with _registry_mutation_lock():
            return _rebuild_name_registry_locked(release)


def _collect_rebuild_source_entries(
    identity: AgentIdentitySnapshot, sources: NameSources
) -> dict[str, dict[str, Any]]:
    entries = SourceEntries()
    _collect_artifact_entries(entries, identity, sources)
    _collect_dismissed_bundle_entries(entries, identity, sources)
    _collect_owner_namespace_entries(entries, identity)
    return entries


def _commit_rebuild_locked(
    scanned: dict[str, dict[str, Any]],
    *,
    path: Path,
    before_sig: tuple[int, ...] | None,
    identity: AgentIdentitySnapshot,
    sources: NameSources,
    release: NameRelease | None,
) -> dict[str, Any] | None:
    try:
        after_sig = _file_signature(path)
    except OSError:
        after_sig = None
    rewritten = after_sig != before_sig
    if rewritten:
        # Another process may have rebuilt from the same sources meanwhile.
        existing = _read_and_cache_registry(path)
        if existing is not None and not _registry_file_is_stale(existing):
            if release is None:
                return existing
            entries = release.free_stored(existing["entries"], identity)
            if entries is None:
                return existing
            data = _store_registry_data(entries, _carried_stamp(existing))
            _write_and_cache_registry_locked(path, data)
            return data
    if not _scan_is_current(sources, scanned, identity):
        return None
    # Several relaunches remove their old agents at the same time. Publishing one
    # that is gone would outdate the registry for all of them.
    from sase.agent.names._registry_owners import without_gone_owners

    remaining = without_gone_owners(scanned, sources, identity)
    if remaining is not None:
        scanned = remaining
    elif rewritten:
        # The other writer may have freed this name and somebody else taken it.
        return None
    return _publish_rebuild_locked(scanned, path, identity, sources, release)


# Scans under the lock before the last one is published as it is.
_LOCKED_SCAN_ATTEMPTS = 3


def _rebuild_name_registry_locked(
    release: NameRelease | None = None,
) -> dict[str, Any]:
    identity = AgentIdentitySnapshot.current()
    for _attempt in range(_LOCKED_SCAN_ATTEMPTS):
        sources = _scan_name_sources()
        entries = _collect_rebuild_source_entries(identity, sources)
        if _scan_is_current(sources, entries, identity):
            break
    # The stamp dates this scan, so a still later owner is noticed all the same.
    return _publish_rebuild_locked(
        entries, _registry_path(), identity, sources, release
    )


def _scan_is_current(
    sources: NameSources,
    entries: dict[str, dict[str, Any]],
    identity: AgentIdentitySnapshot,
) -> bool:
    """Return whether no owner appeared since *sources* were scanned."""
    return _sources_are_current(sources) or _later_sources_are_covered(
        entries, identity, scanned_at_ns=sources.scanned_at_ns
    )


def _publish_rebuild_locked(
    scanned: dict[str, dict[str, Any]],
    path: Path,
    identity: AgentIdentitySnapshot,
    sources: NameSources,
    release: NameRelease | None,
) -> dict[str, Any]:
    existing = _stored_registry(path)
    entries: dict[str, dict[str, Any]] = {}
    _collect_planned_reservation_entries(entries, existing, identity)
    if release is not None:
        release.drop_carried(entries, identity)
    entries.update(scanned)
    _collect_inflight_claim_entries(entries, existing, identity)
    data = _store_registry_data(entries, _scanned_stamp(sources))
    _write_and_cache_registry_locked(path, data)
    _remember_source_signature(sources.signature)
    return data


def reset_name_registry_caches_for_tests() -> None:
    """Clear process-local registry state after tests switch ``SASE_HOME``."""
    global _CACHE
    _CACHE = None
    _clear_stale_proof_memo()
    _reset_proven_sources()
    invalidate_agent_name_registry_freshness()
    from sase.config.core import clear_config_cache

    clear_config_cache()


def _registry_mutation_lock() -> AbstractContextManager[None]:
    from sase.agent.names._resume import agent_name_allocation_lock

    return agent_name_allocation_lock()


@contextmanager
def _prepared_mutation_lock() -> Iterator[None]:
    """Take the name lock with the registry already proven or rebuilt.

    The mutation loads the registry again under the lock. Doing the slow part
    first keeps it from parsing sources while every other launch waits.
    """
    load_name_registry()
    with _registry_mutation_lock():
        yield


def _current_cache(path: Path) -> dict[str, Any] | None:
    """Return the cached entries if they still are what the file holds."""
    cached = _CACHE
    if cached is None or cached.path != path:
        return None
    try:
        return cached.data if _file_signature(path) == cached.signature else None
    except OSError:
        return None


def _load_registry_for_reservations() -> dict[str, Any]:
    """Load the registry for an answer that gates name allocation.

    Name reservation answers must observe an artifact directory that appeared
    or vanished since the last staleness proof, so they pay the full proof
    instead of reusing the memo a display read would accept.
    """
    return load_name_registry(trust_stale_proof_memo=False)


def reserved_spellings_of(names: Collection[str]) -> set[str]:
    """Return the reserved stored spellings of *names*, without a full rebuild.

    This is an allocation-grade answer for a few exact names. It reads the
    registry file as it is now, so a new claim is visible at once. When the file
    does not hold a name, only a source newer than its last scan could, so only
    those are parsed. The file's own time does not count: a reservation rewrites
    it without a scan. ``get_reserved_agent_names`` answers for every name instead, and
    re-parses the whole archive whenever any source moved.

    An answer that needs the full proof (an unreadable or outdated registry, or
    an entry whose owner is gone) still takes it.
    """
    identity = AgentIdentitySnapshot.current()
    spellings_by_name = {
        name: set(current_owner_agent_name_lookup_candidates(name, identity))
        for name in names
    }
    spellings = set().union(*spellings_by_name.values())
    data = _read_registry(_registry_path())
    scanned_at_ns = None if data is None else data.get("scanned_at_ns")
    if (
        data is None
        or data.get("_needs_rebuild") is True
        or data.get("scan_version") != _SCAN_VERSION
        or not isinstance(scanned_at_ns, int)
    ):
        return spellings & get_reserved_agent_names()
    stored = data["entries"]
    reserved = {spelling for spelling in spellings if spelling in stored}
    if any(
        not isinstance(stored[spelling], dict) or _entry_owner_missing(stored[spelling])
        for spelling in reserved
    ):
        return spellings & get_reserved_agent_names()
    if all(reserved & group for group in spellings_by_name.values()):
        return reserved
    changed: dict[str, dict[str, Any]] = {}
    try:
        _collect_changed_source_entries(changed, identity, scanned_at_ns=scanned_at_ns)
    except OSError:
        # The unread file may hold one of the names. The full proof retries it
        # and refuses to answer if it stays unreadable.
        return spellings & get_reserved_agent_names()
    return reserved | (spellings & changed.keys())


def _load_registry_for_display() -> dict[str, Any]:
    """Load the registry for a render that must never gate a launch.

    A rebuild holds the process-wide name-allocation flock for as long as a
    full artifact scan takes, so a render that rebuilds stalls every
    concurrent ``sase run`` behind it. A render only labels names it is
    already showing, where a momentarily stale answer costs a stale label
    rather than a double-allocated name, so staleness alone does not earn a
    rebuild here: the registry file is reused exactly as written. Only a
    missing or unreadable registry falls through to a rebuild, because then
    there is nothing to render at all.
    """
    path = _registry_path()
    cached = _current_cache(path)
    if cached is not None:
        return cached
    data = _read_and_cache_registry(path)
    return rebuild_name_registry() if data is None else data


def _stale_proof_memo_valid() -> bool:
    """Return whether the last full staleness proof is still trustworthy."""
    if _STALE_PROOF_GENERATION is None or _STALE_PROOF_MONOTONIC is None:
        return False
    if _STALE_PROOF_GENERATION != agent_name_registry_freshness_token():
        return False
    return (time.monotonic() - _STALE_PROOF_MONOTONIC) < _STALE_PROOF_TTL_SECONDS


def _record_stale_proof_memo(generation: int) -> None:
    """Remember a proof that began at *generation*."""
    global _STALE_PROOF_GENERATION, _STALE_PROOF_MONOTONIC
    _STALE_PROOF_GENERATION = generation
    _STALE_PROOF_MONOTONIC = time.monotonic()


def _clear_stale_proof_memo() -> None:
    global _STALE_PROOF_GENERATION, _STALE_PROOF_MONOTONIC
    _STALE_PROOF_GENERATION = None
    _STALE_PROOF_MONOTONIC = None


def _set_cache(path: Path, signature: tuple[int, ...], data: dict[str, Any]) -> None:
    global _CACHE
    _CACHE = _CachedRegistry(path, signature, data)


def _read_and_cache_registry(path: Path) -> dict[str, Any] | None:
    # The version comes first. If a writer replaces the file during the read,
    # the cached entries already count as outdated.
    try:
        signature = _file_signature(path)
    except OSError:
        return None
    data = _read_registry(path)
    if data is not None:
        _set_cache(path, signature, data)
    return data


def _write_and_cache_registry_locked(path: Path, data: dict[str, Any]) -> None:
    _write_registry(path, data)
    _set_cache(path, _file_signature(path), data)
    invalidate_agent_name_registry_freshness()


def _read_registry(path: Path) -> dict[str, Any] | None:
    return _store_read_registry(path)


def _write_registry(path: Path, data: dict[str, Any]) -> None:
    _store_write_registry(path, data, replace_file=os.replace)


def _save_entries(entries: dict[str, Any]) -> None:
    from sase.agent.launch_timing import active_launch_timing_recorder

    timer = active_launch_timing_recorder()
    if timer is None:
        with _registry_mutation_lock():
            _save_entries_locked(entries)
        return

    with timer.stage("reservation_operation", entry_count=len(entries)):
        with _registry_mutation_lock():
            _save_entries_locked(entries)


def _save_entries_locked(
    entries: dict[str, Any], stored: Mapping[str, Any] | None = None
) -> None:
    """Write a change to the *stored* registry, which defaults to the latest."""
    path = _registry_path()
    if stored is None:
        stored = _stored_registry(path)
    data = _store_registry_data(entries, _carried_stamp(stored or {}))
    _write_and_cache_registry_locked(path, data)


def _stored_registry(path: Path) -> dict[str, Any] | None:
    """Return the registry file's content without checking its sources."""
    cached = _current_cache(path)
    return _read_registry(path) if cached is None else cached


def _registry_file_is_stale(data: dict[str, Any]) -> bool:
    return _store_registry_file_is_stale(data)


def _file_signature(path: Path) -> tuple[int, ...]:
    return _store_file_signature(path)


_queries = bind_registry_queries(
    reservation_loader=_load_registry_for_reservations,
    display_loader=_load_registry_for_display,
)
lookup_registered_name = _queries.lookup_registered_name
is_name_reserved = _queries.is_name_reserved
get_reserved_agent_names = _queries.get_reserved_agent_names
get_reserved_clan_names = _queries.get_reserved_clan_names
get_reserved_agent_session_names = _queries.get_reserved_agent_session_names
get_blocked_local_namespace_roots = _queries.get_blocked_local_namespace_roots
get_reserved_agent_session_names_for_display = (
    _queries.get_reserved_agent_session_names_for_display
)
get_reserved_agent_name_map = _queries.get_reserved_agent_name_map
lowest_name_suggestion = _queries.lowest_name_suggestion

_mutations = bind_registry_mutations(_mutation_operations)
claim_registered_name = _mutations.claim_registered_name
reserve_registered_name = _mutations.reserve_registered_name
reserve_registered_clan_name = _mutations.reserve_registered_clan_name
claim_registered_clan_name = _mutations.claim_registered_clan_name
convert_registered_agent_to_agent_session = (
    _mutations.convert_registered_agent_to_agent_session
)
release_planned_registered_clan_name = _mutations.release_planned_registered_clan_name
reserve_registered_template_name = _mutations.reserve_registered_template_name
reserve_registered_template_names = _mutations.reserve_registered_template_names
release_planned_registered_name = _mutations.release_planned_registered_name

_batches = bind_registry_batch(_reservation_batch_hooks)
reserve_registered_names = _batches.reserve_registered_names
claim_registered_names = _batches.claim_registered_names
mutate_registered_name_reservations = _batches.mutate_registered_name_reservations
plan_registered_name_reservations = _batches.plan_registered_name_reservations
registered_name_reservation_snapshot = _batches.registered_name_reservation_snapshot
planned_registered_name_belongs_to_artifact = (
    _batches.planned_registered_name_belongs_to_artifact
)
claim_exact_planned_registered_name = _batches.claim_exact_planned_registered_name
