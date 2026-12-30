"""The RESEARCH section: the reports behind a bead, and what it took from each."""

from __future__ import annotations

from dataclasses import dataclass, replace
from functools import cached_property
from pathlib import Path
import re
import shlex

from sase.artifact_ref_models import ArtifactRefContext
from sase.bead._cli_detail_sections_prose import prose_lines
from sase.bead.cli_detail_approved_plans import ApprovedPlan, artifact_read_command
from sase.bead.cli_detail_links import BeadLinkView
from sase.bead.cli_detail_resolution import IssueDetail
from sase.bead.cli_detail_style import DetailPalette, DetailStyle
from sase.bead.model import IssueType
from sase.sdd.plan_research import PlanResearchEntry, plan_research_entries
from sase.sdd.plan_tiers import normalize_plan_tier, parse_plan_frontmatter

_HEADING_RE = re.compile(r" {0,3}#{1,6}[ \t]+(.*?)(?:[ \t]+#+)?[ \t]*")
_FENCE_RE = re.compile(r" {0,3}(`{3,}|~{3,})")
_TITLE_SCAN_CHARS = 64 * 1024


@dataclass(frozen=True)
class _Report:
    """One report behind a bead. ``plan`` is ``None`` for the bead's own link."""

    ref: str
    why: str | None = None
    title: str | None = None
    plan: str | None = None

    def to_wire(self) -> dict[str, str | None]:
        return {
            "ref": self.ref,
            "why": self.why,
            "title": self.title,
            "plan": self.plan,
        }


@dataclass(frozen=True)
class _Research:
    reports: tuple[_Report, ...] = ()
    legend: bool = False
    """Whether the bead's own plan is a legend, which must name research."""


def research_for_detail(
    detail: IssueDetail,
    approved_plans: list[ApprovedPlan],
    *,
    plan_roots: tuple[Path, ...],
    workspace: Path | None,
    reference_context: ArtifactRefContext | None = None,
) -> _Research:
    """Collect each report once, using local data only. Never raises.

    Plans come before the bead's own links because a person approved them, and
    newer approved plans before older ones. The first source that gives a
    reason supplies it.
    """
    plan_ref, tier, entries = _linked_plan(detail, plan_roots, workspace)
    named = [(plan_ref, entry) for entry in entries]
    named += [(plan.ref, entry) for plan in approved_plans for entry in plan.research]
    named += [
        (None, PlanResearchEntry(view.counterpart_ref, view.reason))
        for view in detail.artifact_links
        if detail.include_links and _is_research_link(view)
    ]
    reports: dict[str, _Report] = {}
    for source, entry in named:
        ref, why = _canonical(entry.ref), _printable(entry.why)
        if ref.isprintable() and (ref not in reports or (why and not reports[ref].why)):
            reports[ref] = _Report(ref, why, plan=source)
    titles = _ReportTitles(workspace, reference_context)
    return _Research(
        tuple(
            replace(report, title=titles.title(report.ref))
            for report in reports.values()
        ),
        legend=tier == "legend",
    )


def links_without_research(
    views: tuple[BeadLinkView, ...], research: _Research
) -> tuple[BeadLinkView, ...]:
    """Leave out the links that RESEARCH already shows."""
    shown = {report.ref for report in research.reports}
    return tuple(
        view
        for view in views
        if not (_is_research_link(view) and _canonical(view.counterpart_ref) in shown)
    )


def render_research_lines(
    research: _Research,
    *,
    palette: DetailPalette,
    style: DetailStyle,
    wrap: int | None,
    audited: bool,
    project_label: str | None,
    workspace: Path | None,
) -> list[str]:
    if not research.reports:
        if not research.legend:
            return []
        return [
            "",
            palette.section("RESEARCH"),
            f"  {palette.placeholder('(none recorded)')}",
        ]
    command = artifact_read_command(project_label, workspace) if audited else []
    lines = ["", palette.section(f"RESEARCH ({len(research.reports)})")]
    for report in research.reports:
        lines.append(f"  ∴ {palette.title(report.title or report.ref)}")
        if report.why:
            lines.extend(prose_lines(report.why, style=style, wrap=wrap, indent="    "))
        if report.plan:
            lines.append(f"    {palette.separator('from')} {palette.path(report.plan)}")
        # A legend can also name a file in the repository, which has no kind.
        if audited and ":" in report.ref:
            read = shlex.join([*command, report.ref]) + ' "<why>"'
            lines.append(f"    {palette.separator('→')} {palette.path(read)}")
        elif report.title:
            lines.append(f"    {palette.path(report.ref)}")
    return lines


def _is_research_link(view: BeadLinkView) -> bool:
    return (
        view.direction == "outgoing"
        and view.relation == "derives-from"
        and view.counterpart_ref.startswith("research:")
    )


def _linked_plan(
    detail: IssueDetail, plan_roots: tuple[Path, ...], workspace: Path | None
) -> tuple[str | None, str | None, tuple[PlanResearchEntry, ...]]:
    """Read the reference, tier and research of an epic's or phase's plan."""
    from sase.sdd.plan_ref_display import describe_design_reference
    from sase.sdd.plan_refs import canonicalize_plan_reference_from_roots

    plan = detail.plan
    if plan is None or detail.issue.issue_type is IssueType.TASK:
        return None, None, ()
    try:
        path = describe_design_reference(
            plan.path, roots=plan_roots, cwd=workspace or Path.cwd()
        ).resolved_path
        if path is None:
            return None, None, ()
        fields, error = parse_plan_frontmatter(Path(path).read_text(encoding="utf-8"))
        if error:
            return None, None, ()
        ref = canonicalize_plan_reference_from_roots(path, roots=plan_roots)
        tier = normalize_plan_tier(fields.get("tier"))
        return ref or plan.path, tier, plan_research_entries(fields)
    except Exception:  # noqa: BLE001 - optional detail must never break a read.
        return None, None, ()


def _canonical(ref: str) -> str:
    from sase.sdd.artifact_link_store import canonicalize_artifact_link_ref

    try:
        return canonicalize_artifact_link_ref(ref)
    except Exception:  # noqa: BLE001 - a repository path has no canonical form.
        return ref


def _printable(text: str | None) -> str | None:
    """Drop terminal control characters from text that agents wrote."""
    return "".join(char for char in text or "" if char.isprintable()).strip() or None


class _ReportTitles:
    """Look up report titles for one bead without fetching anything."""

    def __init__(
        self, workspace: Path | None, context: ArtifactRefContext | None
    ) -> None:
        self._workspace = workspace or Path.cwd()
        self._context = context

    @cached_property
    def _checkout(self) -> ArtifactRefContext | None:
        from sase.bead.cli_detail_context import artifact_reference_context

        return self._context or artifact_reference_context(self._workspace)

    @cached_property
    def _hidden_clone(self) -> ArtifactRefContext | None:
        from sase.artifact_cli.project_query import existing_hidden_document_context

        if self._checkout is None:
            return None
        return existing_hidden_document_context(
            "research", self._checkout, self._workspace
        )

    def title(self, ref: str) -> str | None:
        """Return the report's first heading, or ``None`` if it isn't here."""
        from sase.artifact_refs import parse_artifact_ref, resolve_artifact_ref

        if not ref.startswith("research:"):
            return None
        try:
            parsed = parse_artifact_ref(ref)
            for find_context in (lambda: self._checkout, lambda: self._hidden_clone):
                if (context := find_context()) is None:
                    continue
                path = resolve_artifact_ref(parsed, context=context).resolved_path
                if path is not None and path.is_file():
                    return _first_heading(path)
        except Exception:  # noqa: BLE001 - a title must never break a read.
            pass
        return None


def _first_heading(path: Path) -> str | None:
    with path.open(encoding="utf-8", errors="replace") as file:
        lines = file.read(_TITLE_SCAN_CHARS).splitlines()
    if lines and lines[0] == "---" and "---" in lines[1:]:
        lines = lines[lines.index("---", 1) + 1 :]
    fence = ""
    for line in lines:
        if marker := _FENCE_RE.match(line):
            if not fence:
                fence = marker[1]
            elif marker[1].startswith(fence):
                fence = ""
        elif not fence and (heading := _HEADING_RE.fullmatch(line)):
            if title := _printable(heading[1]):
                return title
    return None


__all__ = [
    "links_without_research",
    "render_research_lines",
    "research_for_detail",
]
