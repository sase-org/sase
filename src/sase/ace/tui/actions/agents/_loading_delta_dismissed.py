"""Cached dismissed-lookup index for delta-scaled artifact deltas."""

from __future__ import annotations

import threading
from dataclasses import dataclass
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from ...models.agent import Agent


@dataclass(frozen=True)
class _DismissedLookupIndex:
    """Dismissed-lookup index for scalar exact deltas.

    Mirrors the dismissed filter in :func:`compute_apply_loaded_agents`
    (identity match, broad suffix match for non-RUNNING rows, and the
    narrower ``(cl_name, raw_suffix)`` match for non-live RUNNING rows).
    Identity checks run in O(1) against the live dismissed and bundle
    sets, so no per-snapshot copy is ever built; only the suffix sets
    (which need a full scan to derive) are cached, and that cache is
    keyed by cheap content validators so steady-state deltas reuse it
    instead of rescanning 80k identities per tick.

    Incoming rows (at most ``SCALAR_ONLY_MAX_INCOMING``) are checked
    against the index instead of bailing on any nonempty dismissed
    bundle. Recovered-bundle identities are not folded in: any recovery
    at all forces the full pipeline (see ``try_scoped_worker_boundary``),
    because it changes the recovery bookkeeping the scoped
    ``PreparedApplyData`` would otherwise drop.
    """

    dismissed_snapshot: object = None
    dismissed_bundle_snapshot: object = None
    suffixes: frozenset[str] = frozenset()
    cl_suffixes: frozenset[tuple[str, str]] = frozenset()

    def _identity_dismissed(self, identity: object) -> bool:
        if self.dismissed_snapshot:
            try:
                if identity in self.dismissed_snapshot:  # type: ignore[operator]
                    return True
            except TypeError:
                pass
        if self.dismissed_bundle_snapshot:
            try:
                if identity in self.dismissed_bundle_snapshot:  # type: ignore[operator]
                    return True
            except TypeError:
                pass
        return False

    def would_filter(self, agent: Agent) -> bool:
        """Return whether the full pipeline would filter *agent* out."""
        if agent.runner_is_live:
            return False
        if self._identity_dismissed(agent.identity):
            return True
        if (
            agent.status != "RUNNING"
            and agent.raw_suffix is not None
            and agent.raw_suffix in self.suffixes
        ):
            return True
        if (
            agent.status == "RUNNING"
            and agent.raw_suffix is not None
            and (
                (agent.cl_name, agent.raw_suffix) in self.cl_suffixes
                or (agent.cl_name == "unknown" and agent.raw_suffix in self.suffixes)
            )
        ):
            return True
        return False


_DISMISSED_SUFFIX_CACHE_LOCK = threading.Lock()
# Suffix sets derived from the effective dismissed set, keyed by cheap
# O(1) content validators. Dismissed content only changes through the
# dismissed-agents writers (which move the on-disk signatures) or through
# in-memory add/remove flows (which move the length), so steady-state
# deltas reuse one entry instead of rescanning 80k identities per tick.
# A same-length in-memory swap with unchanged file signatures would reuse
# a stale entry for one delta; every dismissed mutation persists to disk,
# so the next delta rebuilds. Bounded: only the most recent states stay.
_DISMISSED_SUFFIX_CACHE: dict[
    tuple, tuple[frozenset[str], frozenset[tuple[str, str]]]
] = {}
_DISMISSED_SUFFIX_CACHE_MAX = 4


def _dismissed_content_key(
    dismissed_snapshot: set | frozenset | None,
    dismissed_bundle_snapshot: object | None,
) -> tuple:
    """Return O(1) validators for the current dismissed content."""
    try:
        dismissed_len = len(dismissed_snapshot) if dismissed_snapshot else 0
    except TypeError:
        dismissed_len = 0
    bundle_id = id(dismissed_bundle_snapshot)
    try:
        bundle_len = (
            len(dismissed_bundle_snapshot)  # type: ignore[arg-type]
            if dismissed_bundle_snapshot
            else 0
        )
    except TypeError:
        bundle_len = 0
    dismissed_sig: object = None
    bundle_sig: object = None
    try:
        from sase.ace.dismissed_agents import (
            dismissed_agents_file_signature,
            dismissed_bundle_index_signature,
        )

        dismissed_sig = dismissed_agents_file_signature()
        bundle_sig = dismissed_bundle_index_signature()
    except Exception:
        pass
    return (bundle_id, bundle_len, dismissed_len, dismissed_sig, bundle_sig)


def _cached_dismissed_suffixes(
    dismissed_snapshot: set | frozenset | None,
    dismissed_bundle_snapshot: object | None,
) -> tuple[frozenset[str], frozenset[tuple[str, str]]]:
    """Return cached (suffixes, cl_suffixes) for the dismissed content."""
    key = _dismissed_content_key(dismissed_snapshot, dismissed_bundle_snapshot)
    with _DISMISSED_SUFFIX_CACHE_LOCK:
        cached = _DISMISSED_SUFFIX_CACHE.get(key)
    if cached is not None:
        return cached
    suffixes: set[str] = set()
    cl_suffixes: set[tuple[str, str]] = set()
    for source in (dismissed_snapshot, dismissed_bundle_snapshot):
        if not source:
            continue
        try:
            identities = list(source)  # type: ignore[call-overload]
        except TypeError:
            continue
        for _, cl_name, raw_suffix in identities:
            if raw_suffix is None:
                continue
            suffixes.add(raw_suffix)
            cl_suffixes.add((cl_name, raw_suffix))
    entry = (frozenset(suffixes), frozenset(cl_suffixes))
    with _DISMISSED_SUFFIX_CACHE_LOCK:
        _DISMISSED_SUFFIX_CACHE[key] = entry
        while len(_DISMISSED_SUFFIX_CACHE) > _DISMISSED_SUFFIX_CACHE_MAX:
            _DISMISSED_SUFFIX_CACHE.pop(next(iter(_DISMISSED_SUFFIX_CACHE)))
    return entry


def dismissed_lookup_for_snapshot(
    snapshot: object,
    dismissed_snapshot: set | frozenset | None,
    dismissed_bundle_snapshot: object | None,
    recovered: set,
) -> _DismissedLookupIndex:
    """Return the dismissed-lookup index for one snapshot.

    Identity checks always run against the live input sets; the suffix
    sets come from the cross-delta cache, so building the index is O(1)
    in steady state no matter how large the dismissed snapshot is. The
    *snapshot* argument keys nothing today — it documents which snapshot
    the check belongs to — and *recovered* must be empty (recoveries take
    the full pipeline before this is called).
    """
    del snapshot, recovered
    suffixes, cl_suffixes = _cached_dismissed_suffixes(
        dismissed_snapshot, dismissed_bundle_snapshot
    )
    return _DismissedLookupIndex(
        dismissed_snapshot=dismissed_snapshot,
        dismissed_bundle_snapshot=dismissed_bundle_snapshot,
        suffixes=suffixes,
        cl_suffixes=cl_suffixes,
    )
