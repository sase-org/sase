"""Project-scoped evidence for approved plan links. Never consult another store."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from functools import cached_property

from sase.artifact_links.derive._plan_implements import APPROVED_TASK_DESCRIPTION
from sase.bead.model import IssueType
from sase.sdd.approved_plan_archive import ApprovedPlan
from sase.sdd.artifact_link_store import ArtifactLinkStore


@dataclass(frozen=True)
class _LinkBeads:
    known: frozenset[str]
    tasks: frozenset[str]
    approved: frozenset[tuple[str, str]]
    manual: frozenset[tuple[str, str]]


def read_link_beads(store: ArtifactLinkStore) -> _LinkBeads | None:
    """Load all IDs and task projections together. None means the read failed."""
    from sase.bead.store_locator import open_bead_project_for_beads_dir

    if store.beads_dir is None or (
        store.sdd_store and "beads" in store.sdd_store.unresolved_sidecars
    ):
        return None
    known: set[str] = set()
    tasks: set[str] = set()
    approved: set[tuple[str, str]] = set()
    manual: set[tuple[str, str]] = set()
    try:
        with open_bead_project_for_beads_dir(store.beads_dir) as project:
            issues = project.list_issues()
        for issue in issues:
            known.add(issue.id)
            if issue.issue_type != IssueType.TASK:
                continue
            tasks.add(issue.id)
            for link in issue.links:
                if link.direction != "in" or link.relation != "implements":
                    continue
                key = (link.target_ref, issue.id)
                if link.origin == "manual":
                    manual.add(key)
                elif (
                    link.origin == "derived"
                    and link.description == APPROVED_TASK_DESCRIPTION
                ):
                    approved.add(key)
    except Exception:
        return None
    return _LinkBeads(
        frozenset(known), frozenset(tasks), frozenset(approved), frozenset(manual)
    )


class PlanLinkPass:
    """Reuse the same store read, visibility checks and collision check per pass."""

    def __init__(self, store: ArtifactLinkStore) -> None:
        self.store = store

    @cached_property
    def beads(self) -> _LinkBeads | None:
        return read_link_beads(self.store)

    @cached_property
    def visible(self) -> bool | None:
        from sase.bead.attachments.remote_visibility import resolve_remote_visibility

        sdd = self.store.sdd_store
        if sdd is None:
            return None
        plans = resolve_remote_visibility(
            sdd.remote_url_for_kind("plans"), refresh=True
        )
        beads = resolve_remote_visibility(
            sdd.remote_url_for_kind("beads"), refresh=True
        )
        if plans == "public" or beads == "private":
            return True
        if plans == "private" and beads == "public":
            return False
        return None

    @cached_property
    def manual_events(self) -> set[tuple[str, str]]:
        # A manual event may be durable or queued but not yet on the bead.
        snapshot = self.store.artifact_link_event_snapshot(
            include_pending=True, strict=True
        )
        return {
            (row["source_ref"], row["target_ref"].removeprefix("bead:"))
            for row in snapshot.rows
            if row["relation"] == "implements" and row["origin"] == "manual"
        }

    def candidates(self, plans: Mapping[str, ApprovedPlan]) -> dict[str, ApprovedPlan]:
        """Find approved plans that may need a link without reading link events."""
        sdd = self.store.sdd_store
        if (
            sdd is None
            or not sdd.is_sidecar_storage
            or not sdd.remote_url_for_kind("plans")
            or not sdd.beads_remote_url
            or {"plans", "beads"}.intersection(sdd.unresolved_sidecars)
            or self.beads is None
        ):
            raise RuntimeError("approved plan stores unavailable")
        missing = {
            ref: plan
            for ref, plan in plans.items()
            if plan.sponsor in self.beads.tasks
            and (ref, plan.sponsor) not in self.beads.approved
            and (ref, plan.sponsor) not in self.beads.manual
        }
        if not missing or self.visible is False:
            return {}
        if self.visible is None:
            raise RuntimeError("plan visibility unverified")
        return missing

    def missing(self, plans: Mapping[str, ApprovedPlan]) -> dict[str, ApprovedPlan]:
        """Find the approved links we can add. Raise on inconclusive evidence."""
        candidates = self.candidates(plans)
        if not candidates:
            return {}
        return {
            ref: plan
            for ref, plan in candidates.items()
            if (ref, plan.sponsor) not in self.manual_events
        }
