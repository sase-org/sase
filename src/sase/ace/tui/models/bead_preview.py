"""Preview loading for prompt bead cards, plus the public bead-card API.

Store routing lives in ``_bead_preview_routing`` and the mention index in
``_bead_preview_mentions``; this module re-exports their public names.

Callers must run the I/O entry points (``load_bead_store_directory``,
``route_bead_mention``, ``resolve_bead_mention_updates``,
``load_bead_preview``) off the UI thread.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Literal

from sase.ace.tui.models._bead_preview_mentions import (
    BEAD_MENTION_INDEX_BOUND,
    BeadMentionEntry,
    BeadMentionIndex,
    BeadMentionRequest,
    BeadMentionResolutionPlan,
    resolve_bead_mention_updates,
)
from sase.ace.tui.models._bead_preview_routing import (
    BeadRoute,
    BeadRouteAmbiguous,
    BeadRouteFound,
    BeadRouteMissing,
    BeadRouteNotBead,
    BeadRouteUnavailable,
    BeadStoreDirectory,
    BeadStoreRef,
    load_bead_store_directory,
    route_bead_mention,
)
from sase.bead.model import Issue, IssueType
from sase.core.bead_read_facade import show, show_issue_detail

if TYPE_CHECKING:
    from sase.axe.standing_detail import StandingDetail

PlanSource = Literal["self", "parent"]


@dataclass(frozen=True)
class BeadPreview:
    """Loaded bead card payload, including inherited plan metadata."""

    issue: Issue
    ancestors: tuple[Issue | None, ...]
    children: tuple[Issue, ...]
    depends_on: tuple[Issue | None, ...]
    blocks: tuple[Issue, ...]
    store: BeadStoreRef
    plan_reference: str | None
    plan_source: PlanSource | None
    plan_path: str | None
    plan_tier: str | None = None
    plan_research: tuple[str, ...] = ()
    #: The bead this one works on. ``None`` also when it no longer exists.
    works_on_issue: Issue | None = None
    #: The state, checks and newest runs of a standing task.
    standing: StandingDetail | None = None


def load_bead_preview(bead_id: str, store: BeadStoreRef) -> BeadPreview:
    """Read one bead's preview payload. Raises ``KeyError`` when missing."""
    detail = show_issue_detail(store.beads_dir, bead_id, include_links=False)
    issue = detail.issue
    plan_reference, plan_source = _resolve_plan_reference(issue, detail.ancestors)
    plan_path = _resolve_plan_path(plan_reference, store)
    plan_tier: str | None = None
    plan_research: tuple[str, ...] = ()
    if plan_path is not None:
        from sase.sdd.plan_tiers import cached_plan_tier

        plan_tier = cached_plan_tier(plan_path)
        if plan_tier == "legend":
            from sase.ace.tui.modals.plan_approval_legend import (
                extract_research_refs_from_content,
            )

            try:
                content = Path(plan_path).read_text(encoding="utf-8")
            except OSError:
                content = ""
            plan_research = extract_research_refs_from_content(content)
    return BeadPreview(
        issue=issue,
        ancestors=detail.ancestors,
        children=detail.children,
        depends_on=detail.depends_on,
        blocks=detail.blocks,
        store=store,
        plan_reference=plan_reference,
        plan_source=plan_source,
        plan_path=plan_path,
        plan_tier=plan_tier,
        plan_research=plan_research,
        works_on_issue=_load_works_on_issue(issue, detail.blocks, store),
        standing=_load_standing(issue, store),
    )


def _load_standing(issue: Issue, store: BeadStoreRef) -> StandingDetail | None:
    if issue.task_type != "standing":
        return None
    from sase.axe.standing_detail import load_standing_detail

    return load_standing_detail(store.project_key, store.beads_dir, issue)


def _load_works_on_issue(
    issue: Issue, blocks: tuple[Issue, ...], store: BeadStoreRef
) -> Issue | None:
    if issue.works_on is None:
        return None
    bead_id = issue.works_on.bead_id
    for blocked in blocks:
        if blocked.id == bead_id:
            return blocked
    try:
        return show(store.beads_dir, bead_id)
    except KeyError:
        return None


def _resolve_plan_reference(
    issue: Issue,
    ancestors: tuple[Issue | None, ...],
) -> tuple[str | None, PlanSource | None]:
    if issue.design:
        return issue.design, "self"
    if issue.issue_type != IssueType.PHASE or not ancestors:
        return None, None
    parent = ancestors[0]
    if parent is None or parent.issue_type != IssueType.PLAN or not parent.design:
        return None, None
    return parent.design, "parent"


def _resolve_plan_path(plan_reference: str | None, store: BeadStoreRef) -> str | None:
    if not plan_reference:
        return None
    from sase.ace.tui.widgets.artifacts.beads_data_sources import resolve_plan_link
    from sase.bead.store_locator import canonical_plans_dir_for_project

    plans_root = canonical_plans_dir_for_project(store.project_key)
    resolved = resolve_plan_link(
        plan_reference,
        workspace_dir=str(store.primary_workspace),
        plans_root=plans_root,
    )
    if not resolved:
        return None
    path = Path(resolved)
    if not path.exists():
        return None
    return str(path)


__all__ = [
    "BEAD_MENTION_INDEX_BOUND",
    "BeadMentionEntry",
    "BeadMentionIndex",
    "BeadMentionRequest",
    "BeadMentionResolutionPlan",
    "BeadPreview",
    "BeadRoute",
    "BeadRouteAmbiguous",
    "BeadRouteFound",
    "BeadRouteMissing",
    "BeadRouteNotBead",
    "BeadRouteUnavailable",
    "BeadStoreDirectory",
    "BeadStoreRef",
    "load_bead_preview",
    "load_bead_store_directory",
    "resolve_bead_mention_updates",
    "route_bead_mention",
]
