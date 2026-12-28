"""Property-grid rows and chips for the shared bead presentation."""

from __future__ import annotations

from itertools import chain
from time import time

from rich.console import Group, RenderableType
from rich.table import Table
from rich.text import Text

from sase.bead.flag_fields import flag_fields
from sase.bead_flag_presentation import flag_key_chip
from sase.bead.model import CloseRecord, Dependency, Issue, PhaseSize, Status
from sase.bead.reopen_presentation import (
    REOPEN_RICH_STYLE,
    close_history_display_order,
    close_record_label,
    reopen_badge,
)
from sase.bead.run_presentation import (
    run_view,
    runs_total_label,
    works_on_close_label,
)
from sase.bead.runs import bead_runs
from sase.bead.snooze_presentation import (
    SNOOZE_ACCENT,
    snooze_plus_one_label,
    snooze_until_label,
)
from sase.bead.stranded_presentation import (
    STRANDED_LEAF_STYLE,
    STRANDED_BREADCRUMB_STYLE,
    blocked_sentence,
    stranded_age_label,
    stranded_cause_sentence,
    zombie_sentence,
)
from sase.bead_status_presentation import bead_status_presentation
from sase.bead_time_presentation import (
    BEAD_TIME_RICH_STYLE,
    BEAD_TIME_UNKNOWN_LABEL,
    bead_created_label,
)
from sase.phase_size_presentation import (
    PHASE_SIZE_STYLES,
    PHASE_SIZE_VALUES,
    normalize_phase_size,
)

from .beads_data import BeadsSnapshot
from .beads_standing import shown_runs
from .beads_stranded import cached_bead_verdict, cached_zombie_verdict


def stranded_property(issue: Issue, *, project: str) -> Text:
    """Describe cached stranded evidence without looking up session records."""
    verdict = cached_bead_verdict(project, issue.id)
    if verdict is None:
        return Text()
    if verdict.state == "stranded":
        sentences: list[str | None] = [
            verdict.last_turn,
            stranded_cause_sentence(verdict),
            stranded_age_label(verdict.since, time()),
        ]
        zombie = cached_zombie_verdict(project, issue.id)
        if zombie is not None:
            sentences.append(zombie_sentence(zombie, now=time()))
        return Text(
            " · ".join(part for part in sentences if part),
            style=STRANDED_LEAF_STYLE,
        )
    if verdict.state == "blocked":
        sentence = blocked_sentence(verdict)
        return Text(
            sentence[:1].upper() + sentence[1:], style=STRANDED_BREADCRUMB_STYLE
        )
    return Text()


DetailProperty = tuple[str, str | Text]


def properties_header(
    title: Text,
    properties: list[DetailProperty],
) -> RenderableType:
    table = Table.grid(padding=(0, 1), expand=True)
    table.add_column(justify="right", style="dim", no_wrap=True)
    table.add_column(ratio=1, overflow="fold")
    for label, value in properties:
        text = _property_text(value)
        if not text.plain.strip():
            continue
        table.add_row(label, text)
    divider = Text("─" * 72, style="dim #5F5F87", no_wrap=True, overflow="crop")
    return Group(title, table, divider)


def resolved_plan_path(
    issue: Issue,
    snapshot: BeadsSnapshot | None,
    *,
    project: str,
) -> str | None:
    if snapshot is None:
        return None
    return snapshot.plan_links.get((project, issue.id)) or None


def flag_properties(
    issue: Issue,
    snapshot: BeadsSnapshot | None,
    *,
    project: str,
) -> list[DetailProperty]:
    fields = flag_fields(issue)
    if fields is None:
        return []
    due = None if snapshot is None else snapshot.flag_due.get((project, issue.id))
    properties: list[DetailProperty] = [
        ("Flag", flag_key_chip(fields.key)),
        (
            "Removal",
            f"{fields.remove_by_date} · v{fields.remove_by_release}",
        ),
    ]
    if due is not None:
        due_text = Text(due.label, style=due.style.rich)
        due_text.append(f"  {due.state}", style="dim")
        properties.append(("Due state", due_text))
    return properties


def plan_reference_properties(
    issue: Issue,
    snapshot: BeadsSnapshot | None,
    *,
    project: str,
) -> tuple[DetailProperty, ...]:
    reference = issue.design.strip()
    if not reference:
        return ()
    resolved = resolved_plan_path(issue, snapshot, project=project)
    rows: list[DetailProperty] = []
    if snapshot is not None:
        research_refs = snapshot.plan_research.get((project, issue.id))
        if research_refs:
            research_text = Text(research_refs[0], style="#87D7FF")
            if len(research_refs) > 1:
                research_text.append(f" +{len(research_refs) - 1} more", style="dim")
            rows.append(("Research", research_text))
    if resolved is None:
        rows.extend(
            (
                ("Plan reference", reference),
                ("Linked plan", Text("cannot resolve", style="#FF8787")),
            )
        )
        return tuple(rows)
    rows.extend((("Plan reference", reference), ("Linked plan", resolved)))
    return tuple(rows)


def previously_closed_text(history: list[CloseRecord]) -> Text:
    latest = close_history_display_order(history)[0]
    text = Text(reopen_badge(len(history)), style=REOPEN_RICH_STYLE)
    text.append(f"  {close_record_label(latest)}", style="white")
    return text


def references_text(issue: Issue) -> Text:
    if not issue.refs:
        return Text()
    text = Text()
    for index, reference in enumerate(issue.refs):
        if index:
            text.append("\n")
        text.append(reference, style="white")
    return text


def dependencies_text(
    issue: Issue,
    snapshot: BeadsSnapshot | None,
    *,
    project: str,
    runs: tuple[Issue, ...] = (),
) -> Text:
    """Render every dependency but *runs*, which have a row of their own."""
    dependencies = dependencies_without_runs(issue, runs)
    text = Text()
    statuses = {status.value: status for status in Status}
    for index, dependency in enumerate(dependencies):
        if index:
            text.append("\n")
        state = dependency_state(snapshot, dependency.depends_on_id, project=project)
        status = statuses.get(state)
        glyph = "?" if status is None else bead_status_presentation(status).tui_glyph
        style = "dim" if status is None else bead_status_presentation(status).rich_style
        text.append(glyph, style=style)
        text.append(f" {dependency.depends_on_id}", style="white")
        text.append(f"  {state.replace('_', ' ')}", style=style)
    return text


def dependencies_without_runs(
    issue: Issue, runs: tuple[Issue, ...]
) -> list[Dependency]:
    run_ids = {run.id for run in runs}
    return [
        dependency
        for dependency in issue.dependencies
        if dependency.depends_on_id not in run_ids
    ]


def epic_phase_sizes(
    issue: Issue,
    snapshot: BeadsSnapshot | None,
    *,
    project: str,
) -> Text | None:
    if snapshot is None:
        return None
    phases = snapshot.phases_by_epic.get((project, issue.id))
    if not phases:
        return None
    counts = dict.fromkeys(PHASE_SIZE_VALUES, 0)
    for phase in phases:
        size = normalize_phase_size(phase.issue.size or PhaseSize.SMALL)
        if size is None:
            return None
        counts[size] += 1
    text = Text()
    for size in PHASE_SIZE_VALUES:
        if not counts[size]:
            continue
        if text:
            text.append(" · ", style="dim")
        text.append(f"{counts[size]} ", style="white")
        text.append(size, style=PHASE_SIZE_STYLES[size])
    return text or None


def dependency_state(
    snapshot: BeadsSnapshot | None,
    issue_id: str,
    *,
    project: str,
) -> str:
    issue = _snapshot_issue(snapshot, issue_id, project=project)
    return "unknown" if issue is None else issue.status.value


def _snapshot_issue(
    snapshot: BeadsSnapshot | None,
    issue_id: str,
    *,
    project: str,
) -> Issue | None:
    """Return one project's bead from the loaded snapshot."""
    if snapshot is None:
        return None
    for item in chain(snapshot.tasks, snapshot.flags, snapshot.epics):
        if item.project == project and item.issue.id == issue_id:
            return item.issue
    for (owner, _epic_id), phases in snapshot.phases_by_epic.items():
        if owner != project:
            continue
        for item in phases:
            if item.issue.id == issue_id:
                return item.issue
    return None


def snapshot_runs(
    issue: Issue,
    snapshot: BeadsSnapshot | None,
    *,
    project: str,
) -> tuple[Issue, ...]:
    """Return the runs on *issue* that the snapshot holds, newest first."""
    if snapshot is not None and (group := snapshot.standing.get((project, issue.id))):
        # Its ended runs released their dependency.
        return group.runs
    return bead_runs(
        issue.id,
        (
            _snapshot_issue(snapshot, dependency.depends_on_id, project=project)
            for dependency in issue.dependencies
        ),
    )


def runs_text(runs: tuple[Issue, ...], *, standing: bool = False) -> Text:
    """Render *runs*, of a standing task only the newest below their total."""
    text = Text()
    shown = shown_runs(runs) if standing else runs
    if standing:
        text.append(runs_total_label(len(runs), len(shown)), style="dim")
    for row in map(run_view, shown):
        if text:
            text.append("\n")
        text.append(row.glyph, style=row.rich_color)
        text.append(f" {row.run_id}", style="white")
        text.append(f"  {row.state}", style=row.rich_color)
        text.append(f"  {row.headline}", style="white")
    return text


def works_on_text(
    issue: Issue,
    snapshot: BeadsSnapshot | None,
    *,
    project: str,
) -> Text:
    """Render the bead a run works on, and what the run's end means for it."""
    if issue.works_on is None:
        return Text()
    text = Text()
    text.append(issue.works_on.bead_id, style="bold #FFD700")
    named = _snapshot_issue(snapshot, issue.works_on.bead_id, project=project)
    if named is not None:
        text.append(f" · {named.title}", style="white")
    text.append(f" · {works_on_close_label(issue.works_on)}", style="white")
    return text


def created_text(issue: Issue) -> Text:
    """Render the shared creation label in the provenance accent."""
    label = bead_created_label(issue.created_at)
    if label == BEAD_TIME_UNKNOWN_LABEL:
        return Text()
    return Text(label, style=BEAD_TIME_RICH_STYLE, overflow="fold")


def status_chip(status: Status) -> Text:
    presentation = bead_status_presentation(status)
    return _chip(
        presentation.label.replace("_", " ").lower(),
        presentation.rich_color,
        glyph=presentation.tui_glyph,
    )


def snooze_text(issue: Issue) -> Text:
    """Render the wake conditions in one cell, wake time first."""
    record = issue.snooze
    assert record is not None
    parts = [snooze_until_label(record.until)]
    if plus_one := snooze_plus_one_label(issue):
        parts.append(f"+1 target: {plus_one}")
    if record.reason:
        parts.append(record.reason)
    return Text(" · ".join(parts), style=SNOOZE_ACCENT, overflow="fold")


def _property_text(value: str | Text) -> Text:
    if isinstance(value, Text):
        return value
    return Text(value, style="white", overflow="fold")


def _chip(label: str, color: str, *, glyph: str = "") -> Text:
    prefix = f"{glyph} " if glyph else ""
    text = Text()
    text.append(f" {prefix}{label} ", style=f"bold #1a1a1a on {color}")
    text.append(" ")
    return text


__all__ = [
    "DetailProperty",
    "created_text",
    "dependencies_text",
    "dependencies_without_runs",
    "dependency_state",
    "epic_phase_sizes",
    "flag_properties",
    "plan_reference_properties",
    "previously_closed_text",
    "properties_header",
    "references_text",
    "resolved_plan_path",
    "runs_text",
    "snapshot_runs",
    "snooze_text",
    "status_chip",
    "works_on_text",
]
