"""Hijack-successor queries for the wait-dependency artifact index."""

from __future__ import annotations

from ._hijack_follow import (
    follow_hijack_successor_chain,
    hijack_follow_is_parked,
)
from ._types import ArtifactCandidate, WaitCandidate


class WaitDependencyHijackQueries:
    """Follow or park name waits whose target was hijacked."""

    named: dict[str, WaitCandidate]
    artifacts_by_dir: dict[str, ArtifactCandidate]

    def _follow_hijack_successor(self, name: str) -> str | None:
        """Follow a resolved hijack successor chain for a name wait.

        Returns the final wait target, or ``None`` when the chain parks
        (pending/expired hijack), misses (no successor member), or cycles,
        matching pipe-wait handling of absent follow-ups.
        """
        final, parked, reason = follow_hijack_successor_chain(
            name, self._resolved_hijack_successor_for_name
        )
        if parked:
            return None
        if reason == "missing":
            return None
        return final

    def _hijack_parked_for_name(self, name: str) -> bool:
        """Return whether *name* is a parked hijack predecessor.

        Pending and expired hijacks stay parked whether or not a successor
        name was recorded. Only a ``resolved`` recovery follows its
        successor.
        """
        named = self.named.get(name)
        if named is not None:
            if named.hijack_successor or named.hijack_recovery_state is not None:
                if hijack_follow_is_parked(named.hijack_recovery_state):
                    return True
                if named.hijack_recovery_state in {"pending", "expired"}:
                    return True
                return False
        newest: ArtifactCandidate | None = None
        for candidate in self.artifacts_by_dir.values():
            if candidate.name != name:
                continue
            if candidate.hijack_successor is None and (
                candidate.hijack_recovery_state is None
            ):
                continue
            if newest is None or candidate.timestamp > newest.timestamp:
                newest = candidate
        if newest is None:
            return False
        if hijack_follow_is_parked(newest.hijack_recovery_state):
            return True
        return newest.hijack_recovery_state in {"pending", "expired"}

    def _resolved_hijack_successor_for_name(self, name: str) -> str | None:
        """Return the resolved recovery successor for *name*, if followed."""
        named = self.named.get(name)
        if named is not None:
            if named.hijack_recovery_state == "resolved" and named.hijack_successor:
                return named.hijack_successor
            if named.hijack_successor and hijack_follow_is_parked(
                named.hijack_recovery_state
            ):
                return None
            return None
        newest: ArtifactCandidate | None = None
        for candidate in self.artifacts_by_dir.values():
            if candidate.name != name:
                continue
            if newest is None or candidate.timestamp > newest.timestamp:
                newest = candidate
        if newest is None:
            return None
        if newest.hijack_recovery_state == "resolved":
            if newest.hijack_successor:
                return newest.hijack_successor
            return None
        if newest.hijack_successor and hijack_follow_is_parked(
            newest.hijack_recovery_state
        ):
            return None
        return None
