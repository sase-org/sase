"""Checks on the reports a tale or epic names in ``research:``."""

from __future__ import annotations

from typing import Any

from sase.sdd._plan_research_context import (
    agent_turn_context,
    chain_read_events,
    explicit_snapshot_paths,
    is_same_turn_created,
    research_workspace_root,
    was_read_in_chain,
)
from sase.sdd._plan_research_lines import research_item_lines
from sase.sdd._plan_research_reports import (
    FoundReport,
    ReportSources,
    find_report,
)
from sase.sdd.plan_validate import PlanDiagnostic, PlanDiagnosticSeverity

_MISSING_CODE = "research-missing"
_PRIVATE_CODE = "research-private"
UNCHECKED_CODE = "research-unchecked"


def check_named_reports(
    content: str,
    entries: tuple[str, ...],
    artifacts_dir: str,
) -> list[PlanDiagnostic]:
    """Check the reports a tale or epic names."""
    lines = research_item_lines(content, len(entries))
    workspace_root = research_workspace_root()
    in_agent, agent_name = agent_turn_context(artifacts_dir)
    read_events = chain_read_events(artifacts_dir) if in_agent else ()
    explicit_paths = explicit_snapshot_paths(artifacts_dir)
    sources = ReportSources(workspace_root)

    def was_seen(entry: str, found: FoundReport) -> bool:
        """Whether the session read the report, or wrote it."""
        if not in_agent or not found.is_ref:
            return True
        return was_read_in_chain(
            entry, found.canonical, read_events, artifacts_dir, agent_name
        ) or (
            found.path is not None
            and is_same_turn_created(found.path, explicit_paths, new_directories=True)
        )

    diagnostics: list[PlanDiagnostic] = []
    for index, entry in enumerate(entries):
        name = f"research[{index}]"
        found = find_report(entry, workspace_root)
        visible = sources.visible_in_plans(entry, found.role)
        problems: list[tuple[PlanDiagnosticSeverity, str, str]] = []
        if visible is None:
            problems.append(
                (
                    PlanDiagnosticSeverity.WARNING,
                    UNCHECKED_CODE,
                    f"SASE could not verify who can see {name}. Keep the entry only "
                    "if everyone who can read this plan may know the report exists",
                )
            )
        if visible is False:
            # Report nothing else here: other messages repeat the report's name.
            problems.append(
                (
                    PlanDiagnosticSeverity.ERROR,
                    _PRIVATE_CODE,
                    f"{name} is a private report, and this project's plans "
                    "repository is public. Remove the entry, and don't name the "
                    "report anywhere else in the plan",
                )
            )
        elif found.status == "unchecked":
            problems.append(
                (
                    PlanDiagnosticSeverity.WARNING,
                    UNCHECKED_CODE,
                    f"SASE could not check that {name} exists: {found.detail}",
                )
            )
        elif found.status == "missing":
            problems.append(
                (
                    PlanDiagnosticSeverity.ERROR,
                    _MISSING_CODE,
                    f"{name} {entry!r} "
                    + _missing_report_fix(entry, found.canonical, read_events),
                )
            )
        elif not was_seen(entry, found):
            problems.append(
                (
                    PlanDiagnosticSeverity.WARNING,
                    "research-unread",
                    f"this session never read {name}. Read it before relying on it: "
                    f'`sase artifact read {found.canonical or entry} "<why>"`',
                )
            )
        diagnostics.extend(
            PlanDiagnostic(severity, code, name, message, lines[index])
            for severity, code, message in problems
        )
    return diagnostics


def _missing_report_fix(
    entry: str, canonical: str | None, read_events: tuple[Any, ...]
) -> str:
    """Say what to do about a report this project doesn't have."""
    reference = canonical or entry
    owner = next(
        (
            event.target_project
            for event in reversed(read_events)
            if getattr(event, "target_project", None)
            and getattr(event, "ref", None) in {entry, reference}
        ),
        None,
    )
    if owner is not None:
        from sase.project_display_names import project_display_name_for

        project = project_display_name_for(owner)
        return (
            f"belongs to project {project}, and `research` can name only this "
            "project's reports. Remove the entry and name the report in the plan "
            f'body with `sase artifact read -p {project} {reference} "<why>"`'
        )
    fix = "does not exist in this project. Correct the path or remove the entry"
    if ":" not in entry:
        return fix
    return (
        f"{fix}. If the report belongs to another project, name it in the plan "
        f'body instead, with `sase artifact read -p <project> {reference} "<why>"`'
    )
