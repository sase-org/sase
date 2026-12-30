"""Approved plan summaries for task bead reads and the bead pager."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
import re
import shlex

from sase.bead._cli_detail_sections_prose import prose_lines
from sase.bead.cli_dep_render import ANSI_BOLD_BLUE
from sase.bead.cli_detail_links import BeadLinkView
from sase.bead.cli_detail_resolution import IssueDetail
from sase.bead.cli_detail_style import DetailPalette, DetailStyle
from sase.bead.model import BeadTier, Issue, IssueType
from sase.bead_status_presentation import bead_status_presentation
from sase.core.time import parse_local
from sase.sdd.plan_research import PlanResearchEntry, plan_research_entries
from sase.sdd.plan_refs import parse_plan_reference
from sase.sdd.plan_tiers import (
    is_multi_phase_tier,
    normalize_plan_tier,
    parse_plan_frontmatter,
)

_APPROVAL_REASON = "approved plan for this task"


@dataclass(frozen=True)
class ApprovedPlan:
    ref: str
    title: str | None = None
    goal: str | None = None
    tier: str | None = None
    approved_at: datetime | None = None
    epic: Issue | None = None
    research: tuple[PlanResearchEntry, ...] = ()

    def to_wire(self) -> dict[str, str | None]:
        return {
            "ref": self.ref,
            "title": self.title,
            "goal": self.goal,
            "tier": self.tier,
            "approved_at": self.approved_at.isoformat() if self.approved_at else None,
            "epic_id": self.epic.id if self.epic else None,
        }


def approved_plans_for_detail(
    detail: IssueDetail, plan_roots: tuple[Path, ...]
) -> list[ApprovedPlan]:
    """Only the task's own stored rows attest approval, never the merged graph."""
    if not detail.include_links or detail.issue.issue_type is not IssueType.TASK:
        return []
    refs = {
        link.target_ref
        for link in detail.issue.links
        if link.relation == "implements"
        and link.direction == "in"
        and link.origin == "derived"
        and link.description == _APPROVAL_REASON
        and link.target_ref.startswith("plan:")
        and link.target_ref.isprintable()
    }
    if not refs:
        return []
    # resolve_plan_roots puts the project archive first. Later roots can
    # contain unapproved machine-local proposals with exactly the same path.
    archive = plan_roots[0] if plan_roots else None
    plans = [_load_plan(ref, detail, archive) for ref in sorted(refs)]
    # Keep reference order for tied times and for the undated tail.
    plans.sort(key=lambda p: (p.approved_at is not None, p.approved_at), reverse=True)
    return plans


def _text(value: object) -> str | None:
    if not isinstance(value, str):
        return None
    return value.strip() or None


def _load_plan(ref: str, detail: IssueDetail, archive: Path | None) -> ApprovedPlan:
    from sase.workspace_provider._snapshot_git import run_git_bytes

    unavailable = ApprovedPlan(ref)
    if archive is None:
        return unavailable
    try:
        path = parse_plan_reference(ref).path
        if not re.fullmatch(r"[0-9]{6}/[^/]+\.md", path):
            return unavailable
        # Pin Git to this clone, even if a missing sidecar is nested inside
        # another repository. The snapshot reader disables lazy fetches.
        blob = run_git_bytes(
            archive, "--git-dir=.git", "cat-file", "blob", f"HEAD:{path}"
        )
        if blob.returncode:
            return unavailable
        fields, error = parse_plan_frontmatter(blob.stdout.decode("utf-8"))
        tier = normalize_plan_tier(fields.get("tier"))
        if error or not tier:
            return unavailable
        multi = is_multi_phase_tier(tier)
        sponsor = _text(fields.get("parent_bead" if multi else "bead"))
        if sponsor != detail.issue.id:
            return unavailable

        epic_id = _text(fields.get("bead_id")) if multi else None
        epic = next(
            (
                child.issue
                for child in detail.child_epics
                if child.issue_id == epic_id
                and child.issue is not None
                and child.issue.tier is BeadTier.EPIC
            ),
            None,
        )
        stamp = fields.get("create_time")
        return ApprovedPlan(
            ref=ref,
            title=_text(fields.get("title")),
            goal=_text(fields.get("goal")),
            tier=tier,
            approved_at=parse_local(stamp)
            if isinstance(stamp, (str, datetime))
            else None,
            epic=epic,
            research=plan_research_entries(fields),
        )
    except Exception:
        # Optional enrichment must never break a read or log private plan data.
        return unavailable


def remaining_links(
    views: tuple[BeadLinkView, ...], plans: list[ApprovedPlan]
) -> tuple[BeadLinkView, ...]:
    """Suppress only the matching approval rows in the text neighborhood."""
    if not plans:
        return views
    refs = {plan.ref for plan in plans}
    return tuple(
        view
        for view in views
        if not (
            view.counterpart_ref in refs
            and view.direction == "incoming"
            and view.relation == "implements"
            and view.origin == "derived"
            and view.reason == _APPROVAL_REASON
        )
    )


def render_approved_plan_lines(
    plans: list[ApprovedPlan],
    *,
    palette: DetailPalette,
    style: DetailStyle,
    wrap: int | None,
    audited: bool,
    project_label: str | None,
    workspace: Path | None,
) -> list[str]:
    if not plans:
        return []
    command = artifact_read_command(project_label, workspace) if audited else []
    lines = ["", palette.section(f"APPROVED PLANS ({len(plans)})")]
    for plan in plans:
        lines.append(f"  ✓ {palette.title(plan.title or plan.ref)}")
        if plan.tier is None:
            lines.append(
                f"    {palette.placeholder('Approved copy unavailable here.')}"
            )
        else:
            facts = palette.tier(plan.tier)
            if plan.epic:
                status = plan.epic.status
                facts += " " + palette.accent(plan.epic.id, ANSI_BOLD_BLUE)
                facts += " " + palette.accent(
                    f"[{status.value.upper()}]",
                    bead_status_presentation(status).cli_style,
                )
            if plan.approved_at:
                facts += f" {palette.separator('·')} approved {plan.approved_at:%Y-%m-%d %H:%M}"
            lines.append(f"    {facts}")
            if plan.goal:
                lines.extend(
                    prose_lines(plan.goal, style=style, wrap=wrap, indent="    ")
                )
        if audited:
            prefix = "After sync →" if plan.tier is None else "→"
            read = shlex.join([*command, plan.ref]) + ' "<why>"'
            lines.append(f"    {palette.separator(prefix)} {palette.path(read)}")
        elif plan.title:
            lines.append(f"    {palette.path(plan.ref)}")
    return lines


def artifact_read_command(
    project_label: str | None, workspace: Path | None
) -> list[str]:
    """Return the start of the command that reads one of a bead's artifacts."""
    command = ["sase", "artifact", "read"]
    if project_label and not _local_workspace(workspace):
        command.extend(["-p", project_label])
    return command


def _local_workspace(workspace: Path | None) -> bool:
    """A project explicitly pinned with -P can still be the caller's own."""
    from sase.bead.cli_location import resolve_workspace_anchor

    try:
        if workspace is None:
            return False
        primary = workspace.resolve()
        return primary == Path.cwd() or primary == resolve_workspace_anchor()
    except Exception:
        return False
