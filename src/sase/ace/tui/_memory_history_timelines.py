"""Timeline queries for ACE memory history.

One section of :class:`sase.ace.tui.memory_history.AceMemoryHistory`:
the timeline memo plus its rechecks. A memoized answer is current until
a stat shows that the repo's HEAD or the note file changed, so an
unchanged repo starts no git process. Import from
:mod:`sase.ace.tui.memory_history`, not from here.
"""

from __future__ import annotations

import threading
from collections.abc import Callable
from typing import Any

from sase.ace.tui._memory_history_base import TimelineEntry, TimelineKey
from sase.ace.tui._memory_history_tokens import TokenQueries, stat_token
from sase.ace.tui.util.trace import tui_trace

#: Recheck age for the rare repo whose HEAD no stat can watch.
_TIMELINE_STALE_S = 2.0

#: A failed query is retried after this long, doubling per failure in a
#: row. A changed HEAD or note file always retries at once.
_RETRY_BASE_S = 30.0
_RETRY_MAX_S = 3600.0

#: Least-recently-used bound on memoized answers. It must stay above the
#: notes one selected agent can show, or idle refreshes would requery.
_TIMELINE_MEMO_MAX = 128


def _timeline_fingerprint(wire: dict[str, Any]) -> tuple[Any, ...]:
    """Return a cheap change marker for a timeline wire dict."""
    try:
        versions = wire.get("versions", ())
        committed = [
            row
            for row in versions
            if isinstance(row, dict) and int(row.get("ordinal", 0) or 0) > 0
        ]
        newest: dict[str, Any] = {}
        for row in committed:
            try:
                ordinal = int(row.get("ordinal", 0) or 0)
            except (TypeError, ValueError):
                continue
            try:
                best = int(newest.get("ordinal", 0) or 0)
            except (TypeError, ValueError):
                best = 0
            if ordinal >= best:
                newest = row
        return (
            str(wire.get("state", "") or ""),
            str(wire.get("tip", "") or wire.get("head", "") or ""),
            len(committed),
            int(newest.get("ordinal", 0) or 0),
            str(newest.get("commit", "") or ""),
            str(newest.get("blob_oid", "") or ""),
            *(
                str(wire.get(field, "") or "")
                for field in ("worktree_oid", "index_oid", "head_oid")
            ),
        )
    except Exception:
        return ("unavailable",)


def _retry_delay(failures: int) -> float:
    """Return how long the last of *failures* failures in a row stands."""
    return min(_RETRY_BASE_S * 2.0 ** min(failures - 1, 16), _RETRY_MAX_S)


def _wire_or_raise(entry: TimelineEntry) -> dict[str, Any]:
    """Return a memoized answer, or raise its memoized failure."""
    if entry.wire is None:
        error = entry.error or LookupError("memory history unavailable")
        raise error.with_traceback(None)
    return entry.wire


class TimelineQueries(TokenQueries):
    """Timeline queries that ask git only after a stat shows a change."""

    @staticmethod
    def _fingerprint(wire: dict[str, Any]) -> tuple[Any, ...]:
        """Return the timeline change marker sections memoize against."""
        return _timeline_fingerprint(wire)

    def timeline(
        self,
        scope: Any,
        selector: str,
        *,
        include_hidden: bool = False,
        wait_for_change: bool = False,
    ) -> dict[str, Any]:
        """Return one subject's timeline wire dict.

        *selector* is the core selector (panel selectors are translated
        before this call). An unchanged subject answers from the memo
        without git. After a change, the previous answer returns at once
        and a background recheck replaces it, or, with
        *wait_for_change*, this call blocks for the new answer.
        """
        return self._memoized_query(
            "timeline",
            scope,
            str(selector),
            "all" if include_hidden else "visible",
            lambda: self._service.timeline(
                scope, str(selector), include_hidden=bool(include_hidden)
            ),
            wait_for_change=wait_for_change,
        )

    def version_at_commit(
        self, scope: Any, selector: str, commit: str
    ) -> dict[str, Any]:
        """Return the resolve wire for *selector* as of *commit*."""
        return self._memoized_query(
            "version_at_commit",
            scope,
            str(selector),
            f"commit:{commit}",
            lambda: self._service.resolve(scope, str(selector), at_commit=commit),
            wait_for_change=True,
        )

    def _memoized_query(
        self,
        op: str,
        scope: Any,
        selector: str,
        variant: str,
        query: Callable[[], dict[str, Any]],
        *,
        wait_for_change: bool,
    ) -> dict[str, Any]:
        """Answer from the memo while HEAD and the note file stand still."""
        # Checkouts of one project share a scope key but not a worktree,
        # so the checkout is part of the key.
        key: TimelineKey = (
            str(getattr(scope, "scope_key", "") or ""),
            selector,
            variant,
            str(getattr(scope, "repo_root", "") or ""),
        )
        with tui_trace("memory.history.query", op=op) as extra:
            with self._lock:
                entry = self._timeline_memo.get(key)
                if entry is not None:
                    self._timeline_memo.move_to_end(key)
            extra["hit"] = True
            if entry is not None:
                if self._entry_is_current(entry, scope):
                    return _wire_or_raise(entry)
                if entry.wire is not None and not wait_for_change:
                    self._spawn_recheck(key, scope, query)
                    return entry.wire
            extra["hit"] = False
            return self._fetch(key, scope, query)

    def _entry_is_current(self, entry: TimelineEntry, scope: Any) -> bool:
        """Return whether *entry* still stands, using stats only."""
        token = self._timeline_token(scope, entry.path)
        if token != entry.token:
            return False
        age = self._clock() - entry.validated_at
        if entry.failures:
            return age < _retry_delay(entry.failures)
        return token is not None or age <= _TIMELINE_STALE_S

    def _timeline_token(self, scope: Any, path: str) -> tuple[Any, ...] | None:
        """Return the HEAD-plus-note token, or ``None`` when HEAD is unseen."""
        head = self.head_token(scope)
        if head is None:
            return None
        return (head, stat_token(self._worktree_path(scope, path)))

    def _fetch(
        self, key: TimelineKey, scope: Any, query: Callable[[], dict[str, Any]]
    ) -> dict[str, Any]:
        """Run one query through the single-flight and memoize its outcome.

        A failure keeps the previous answer when there is one.
        """
        owner, flight = self._join_flight(("timeline", *key))
        if not owner:
            flight.event.wait()
            if flight.error is not None:
                raise flight.error
            return flight.result
        try:
            entry = self._run_query(key, scope, query)
            with self._lock:
                self._timeline_memo[key] = entry
                self._timeline_memo.move_to_end(key)
                while len(self._timeline_memo) > _TIMELINE_MEMO_MAX:
                    self._timeline_memo.popitem(last=False)
            wire = _wire_or_raise(entry)
        except Exception as exc:
            flight.error = exc
            self._settle_flight(("timeline", *key), flight)
            raise
        self._settle_flight(("timeline", *key), flight, result=wire)
        return wire

    def _run_query(
        self, key: TimelineKey, scope: Any, query: Callable[[], dict[str, Any]]
    ) -> TimelineEntry:
        """Query git and return the entry to memoize, failure included."""
        selector = key[1]
        with self._lock:
            previous = self._timeline_memo.get(key)
        # Stat before asking git: a change that lands during the query then
        # leaves an old token behind, and the next call rechecks. Only the
        # answer names the note's file, so stat every place it can be.
        head = self.head_token(scope)
        candidates = [previous.path] if previous is not None else []
        candidates.append(selector)
        candidates.extend(
            f"{root}/{selector}" for root in getattr(scope, "memory_roots", ()) or ()
        )
        stats = {
            path: stat_token(self._worktree_path(scope, path)) for path in candidates
        }
        error: Exception | None = None
        wire = previous.wire if previous is not None else None
        path = candidates[0]
        try:
            wire = dict(query())
            path = str(wire.get("path", "") or "") or path
        except Exception as exc:
            error = exc
        if path not in stats:
            stats[path] = stat_token(self._worktree_path(scope, path))
        failures = 0
        if error is not None:
            failures = 1 + (previous.failures if previous is not None else 0)
        return TimelineEntry(
            wire=wire,
            path=path,
            token=None if head is None else (head, stats[path]),
            validated_at=self._clock(),
            error=error,
            failures=failures,
        )

    def _spawn_recheck(
        self, key: TimelineKey, scope: Any, query: Callable[[], dict[str, Any]]
    ) -> None:
        """Refresh a changed memo entry off-thread without blocking."""
        with self._lock:
            if key in self._revalidating or ("timeline", *key) in self._flights:
                return
            self._revalidating.add(key)

        def _recheck() -> None:
            try:
                self._fetch(key, scope, query)
            except Exception:
                pass
            finally:
                with self._lock:
                    self._revalidating.discard(key)

        threading.Thread(
            target=_recheck,
            name="ace-memory-history-revalidate",
            daemon=True,
        ).start()
