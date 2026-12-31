"""Layer-2 host checks for plan ``research:`` locators.

Layer-1 (``sase-core``) validates ``research:`` syntax offline: scalar or
1-5 unique strings, no placeholders, no absolute/unsafe paths, and only
non-plan artifact kinds. This module resolves each locator against the
host — the filesystem, the artifact index, and the proposing agent's
own audit trail — and runs only in authoring (``sase plan propose``, and
``sase plan validate`` in an agent session for tales and epics), never in
CI ``mode="archived"`` validation.

Tales and epics may name research written during the same effort:

- ``research-missing`` (error): no such report in this project.
- ``research-private`` (error): a private report in a public plans repo. The
  message never repeats the report's name.
- ``research-unread`` (warning, agent turns only): the session has no audited
  read of the report.
- ``research-unchecked`` (warning): SASE could not look for the report, or
  could not verify who can see it.

Legends follow ``decisions:research_enforcement = strict``:

- ``legend-research-self-created`` (error): the research file was created
  or modified in the planning turn. Legend plans require pre-existing
  research.
- ``legend-research-unread`` (error, agent turns only): no audited
  ``sase artifact read`` of the artifact-ref entry exists in the
  session/handoff chain. Direct human CLI runs skip this check.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass

from sase.sdd._plan_research_context import (
    agent_turn_context,
    chain_read_events,
    read_by_session,
    research_workspace_root,
)
from sase.sdd._plan_research_legend import check_legend_entries
from sase.sdd._plan_research_lines import research_key_line
from sase.sdd._plan_research_named import UNCHECKED_CODE, check_named_reports
from sase.sdd._plan_research_reports import ReportSources, find_report
from sase.sdd.plan_validate import (
    PlanDiagnostic,
    PlanDiagnosticSeverity,
    PlanValidationResult,
)


@dataclass(frozen=True)
class UnnamedReports:
    """Reports missing from a plan's ``research:``, by where they turned up."""

    read: tuple[str, ...] = ()
    named_in_body: tuple[str, ...] = ()


def validate_plan_research(
    content: str,
    validation: PlanValidationResult,
    artifacts_dir: str,
) -> list[PlanDiagnostic]:
    """Run Layer-2 ``research:`` host checks for one validated plan.

    Returns extra diagnostics; an empty list means nothing to report. Never
    raises. An unexpected host failure is an error on a legend, whose checks
    fail closed, and a warning on a tale or epic.
    """
    plan = validation.plan
    if plan is None:
        return []
    entries = tuple(plan.research)
    if not entries:
        return []
    if plan.tier != "legend":
        try:
            return check_named_reports(content, entries, artifacts_dir)
        except Exception as exc:  # noqa: BLE001 - a host fault is not the plan's.
            return [
                PlanDiagnostic(
                    severity=PlanDiagnosticSeverity.WARNING,
                    code=UNCHECKED_CODE,
                    field_path="research",
                    # Name the fault only by type: its text may name a report.
                    message=(
                        "SASE could not check this plan's research "
                        f"({type(exc).__name__})"
                    ),
                    line=research_key_line(content),
                )
            ]
    try:
        return check_legend_entries(content, entries, artifacts_dir)
    except Exception as exc:  # noqa: BLE001 - strict stays fail-closed.
        return [
            PlanDiagnostic(
                severity=PlanDiagnosticSeverity.ERROR,
                code="legend-research-host-check-failed",
                field_path="research",
                message=f"legend research host checks failed: {exc}",
                line=research_key_line(content),
            )
        ]


def unnamed_reports(content: str, artifacts_dir: str) -> UnnamedReports:
    """Return the reports a planner may have relied on but left unnamed.

    Empty when the plan has a ``research:`` field. A report is skipped when
    naming it would be refused or would repeat an authored link.
    """
    from sase.artifact_ref_operations import scan_artifact_ref_document
    from sase.sdd.frontmatter import frontmatter_span
    from sase.sdd.plan_tiers import parse_plan_frontmatter

    frontmatter, error = parse_plan_frontmatter(content)
    in_agent, agent_name = agent_turn_context(artifacts_dir)
    if error is not None or "research" in frontmatter or not in_agent:
        return UnnamedReports()
    links = frontmatter.get("links")
    linked = {
        link.get("ref")
        for link in (links if isinstance(links, list) else ())
        if isinstance(link, dict)
    }
    workspace_root = research_workspace_root()
    sources = ReportSources(workspace_root)

    def usable(refs: Iterable[str | None]) -> tuple[str, ...]:
        """Keep each report of this project that the plan may name, once."""
        kept: dict[str, None] = {}
        for ref in dict.fromkeys(refs):
            if ref is None or not ref.startswith("research:") or ref in linked:
                continue
            found = find_report(ref, workspace_root)
            if found.status == "found" and (
                sources.visible_in_plans(ref, found.role) is not False
            ):
                kept[found.canonical or ref] = None
        return tuple(ref for ref in kept if ref not in linked)

    read = usable(
        event.ref
        for event in chain_read_events(artifacts_dir)
        if read_by_session(event, artifacts_dir, agent_name)
    )
    end = frontmatter_span(content)
    body = content if end is None else content[end:]
    scan = scan_artifact_ref_document(body, known_kinds=("research",))
    named = usable(link.artifact_reference for link in scan.links)
    return UnnamedReports(read, tuple(ref for ref in named if ref not in read))


__all__ = ["UnnamedReports", "unnamed_reports", "validate_plan_research"]
