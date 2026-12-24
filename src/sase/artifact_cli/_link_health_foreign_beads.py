"""Check links to another project's beads against the store that owns them."""

from __future__ import annotations

from collections.abc import Iterable

from sase.bead.cross_project import (
    BeadStoreSnapshot,
    bead_id_prefix,
    enabled_project_store_snapshots,
    stored_issue_prefix,
)
from sase.sdd.artifact_link_store import ArtifactLinkStore


class ForeignBeads:
    """Tell other projects' beads from local ones, and find the missing ones.

    Only enabled projects with a readable store on this machine can prove a
    bead missing. Anything else is unknown here, which is not the same as
    dangling.
    """

    def __init__(self, store: ArtifactLinkStore) -> None:
        self._store = store
        self._local_prefix = (
            None if store.beads_dir is None else stored_issue_prefix(store.beads_dir)
        )
        self._snapshots: tuple[BeadStoreSnapshot, ...] | None = None

    def owns(self, bead_id: str) -> bool:
        """Return whether *bead_id* belongs to a project other than this one."""

        prefix = bead_id_prefix(bead_id)
        # Shorthand and malformed IDs can only be meant for the local store.
        if prefix is None or prefix == self._local_prefix:
            return False
        claimants = [
            snapshot
            for snapshot in self._project_snapshots()
            if snapshot.claims_prefix(prefix)
        ]
        if any(self._is_local(snapshot) for snapshot in claimants):
            return False
        # With no local prefix to compare, only another project's claim shows
        # that an ID is not this store's own.
        return bool(claimants) or self._local_prefix is not None

    def missing(self, bead_ids: Iterable[str]) -> set[str]:
        """Return the IDs whose owning store was read and does not hold them."""

        from sase.bead.store_locator import bead_statuses_for_project

        by_prefix: dict[str | None, set[str]] = {}
        for bead_id in bead_ids:
            by_prefix.setdefault(bead_id_prefix(bead_id), set()).add(bead_id)
        checked: set[str] = set()
        settled: set[str] = set()
        for snapshot in self._project_snapshots():
            wanted = {
                bead_id
                for prefix, ids in by_prefix.items()
                if prefix is not None and snapshot.claims_prefix(prefix)
                for bead_id in ids
            }
            if not wanted:
                continue
            checked |= wanted
            # A directory without a recorded prefix is not a bead store yet,
            # though reading one reports no beads instead of failing.
            statuses = (
                None
                if snapshot.issue_prefix is None
                else bead_statuses_for_project(
                    snapshot.origin.project_key, sorted(wanted)
                )
            )
            settled |= wanted if statuses is None else set(statuses)
        return checked - settled

    def _is_local(self, snapshot: BeadStoreSnapshot) -> bool:
        return snapshot.origin.project_key == self._store.project_key

    def _project_snapshots(self) -> tuple[BeadStoreSnapshot, ...]:
        if self._snapshots is None:
            try:
                self._snapshots = enabled_project_store_snapshots()
            except Exception:  # noqa: BLE001 - an unreadable registry proves nothing.
                self._snapshots = ()
        return self._snapshots


__all__ = ["ForeignBeads"]
