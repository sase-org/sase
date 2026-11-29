"""Fingerprint-stamped TTL cache for off-loop TUI bead-store lookups.

A cached value may be re-armed without a store read only when the current
store token equals the token captured **before** the read that produced that
same value. ``stamp is None`` means the value is unproven, so expiry always
re-reads.
"""

from __future__ import annotations

from collections import OrderedDict
from threading import RLock
from time import monotonic
from typing import Final

FINGERPRINTED_TTL_CACHE_MISS: Final = object()


class FingerprintedTTLCache[K, V]:
    """RLock-guarded LRU TTL cache whose entries carry their own store token."""

    def __init__(
        self,
        *,
        ttl_seconds: float,
        miss_ttl_seconds: float,
        max_entries: int,
    ) -> None:
        self._ttl_seconds = ttl_seconds
        self._miss_ttl_seconds = miss_ttl_seconds
        self._max_entries = max_entries
        self._entries: OrderedDict[K, tuple[float, V, str | None]] = OrderedDict()
        self._lock = RLock()

    def get(self, key: K) -> V | object:
        with self._lock:
            entry = self._entries.get(key)
            if entry is None:
                return FINGERPRINTED_TTL_CACHE_MISS
            _, value, _stamp = entry
            self._entries.move_to_end(key)
            return value

    def should_resolve(self, key: K) -> bool:
        """Return whether *key* has no entry or needs TTL revalidation."""
        now = monotonic()
        with self._lock:
            entry = self._entries.get(key)
            if entry is None:
                return True
            expires_at, _, _stamp = entry
            self._entries.move_to_end(key)
            return expires_at <= now

    def resolution_reason(self, key: K) -> str | None:
        """Return the bounded cache cause for a needed lookup."""
        now = monotonic()
        with self._lock:
            entry = self._entries.get(key)
            if entry is None:
                return "cold"
            self._entries.move_to_end(key)
            return "ttl" if entry[0] <= now else None

    def set(self, key: K, value: V, *, stamp: str | None = None) -> None:
        ttl_seconds = self._miss_ttl_seconds if value is None else self._ttl_seconds
        expires_at = monotonic() + ttl_seconds
        with self._lock:
            self._entries[key] = (expires_at, value, stamp)
            self._entries.move_to_end(key)
            while len(self._entries) > self._max_entries:
                self._entries.popitem(last=False)

    def revalidate(self, key: K, token: str | None) -> bool:
        """Re-arm *key* when *token* matches the stamp from its own read.

        Returns ``True`` only when *token* is proven and equals the entry's
        stamp. Otherwise the cache is unchanged.
        """
        if token is None:
            return False
        now = monotonic()
        with self._lock:
            entry = self._entries.get(key)
            if entry is None:
                return False
            _expires_at, value, stamp = entry
            if stamp != token:
                return False
            ttl_seconds = self._miss_ttl_seconds if value is None else self._ttl_seconds
            self._entries[key] = (now + ttl_seconds, value, stamp)
            self._entries.move_to_end(key)
            return True

    def clear(self) -> None:
        with self._lock:
            self._entries.clear()


def project_store_fingerprint(project_key: str) -> str | None:
    """Return a stat-only store token for *project_key* without reading rows.

    Returns ``"MISSING"`` when the canonical store is absent (a stable known
    state until the store appears), ``None`` when the token cannot be proven
    (fail open to the legacy store read), or the store token otherwise. Must
    only be called off the Textual event loop.
    """
    try:
        from sase.bead.store_locator import canonical_beads_dir_for_project
    except Exception:
        return None
    try:
        beads_dir = canonical_beads_dir_for_project(project_key)
    except Exception:
        return None
    if beads_dir is None:
        return "MISSING"
    try:
        from sase.core.bead_read_facade import store_fingerprint

        fingerprint = store_fingerprint(beads_dir)
    except Exception:
        return None
    if fingerprint is not None:
        return fingerprint.token
    try:
        stat = (beads_dir / "issues.jsonl").stat()
    except OSError:
        return None
    return f"mtime:{stat.st_mtime_ns}:{stat.st_size}"


def stamp_for_trusted_read(token: str | None, *, trusted: bool) -> str | None:
    """Return the stamp to record after a store read.

    A trusted mapping (or non-``None`` progress) may carry *token*, including
    ``None`` so an unprovable probe fails open at the next expiry. A failed or
    empty read is stamped only when the store is stably ``MISSING``.
    """
    if trusted or token == "MISSING":
        return token
    return None
