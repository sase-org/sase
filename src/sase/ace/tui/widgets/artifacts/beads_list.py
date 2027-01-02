"""Selectable rows and option construction for the Artifacts Beads pane."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Literal

from rich.text import Text
from textual.widgets.option_list import Option

from sase.bead.stranded_presentation import STRANDED_GLYPH, STRANDED_LEAF_STYLE
from sase.bead.model import Issue
from sase.bead.run_presentation import needs_you_label

from .beads_data import BeadsSnapshot, ProjectBead
from .beads_data_models import StandingAgent, StandingRuns
from .entry_navigation import (
    ArtifactEntryTarget,
    prepend_jump_hint,
    prepend_mark_glyph,
)
from .beads_rendering import (
    BLOCKED_STATE_GLYPH,
    LAUNCHED_STATE_GLYPH,
    READY_STATE_GLYPH,
    epic_text,
    flag_text,
    phase_text,
    project_badge,
    single_line_text,
    task_text,
)
from .beads_standing import (
    agent_row_text,
    ordinary_tasks,
    run_notes,
    run_row_text,
    shown_runs,
    standing_task_text,
)
from .types import ARTIFACTS_ACCENTS
from .beads_stranded import cached_bead_verdict

BeadRowKind = Literal["task", "flag", "epic", "phase", "agent"]


@dataclass(frozen=True)
class BeadRow:
    """Stable identity and payload for one selectable bead row."""

    kind: BeadRowKind
    row_id: str
    project: str
    issue: Issue
    agent: StandingAgent | None = None
    """The agent of the run ``issue`` that an ``agent`` row stands for."""


def bead_row_target(row: BeadRow) -> ArtifactEntryTarget:
    if row.agent is not None:
        return ArtifactEntryTarget(
            pane_id="beads",
            parts=(row.project, row.kind, row.issue.id, row.agent.name),
        )
    return ArtifactEntryTarget(
        pane_id="beads",
        parts=(row.project, row.kind, row.issue.id),
    )


def row_option_id(
    snapshot: BeadsSnapshot,
    kind: BeadRowKind,
    project: str,
    bead_id: str,
) -> str:
    if snapshot.project is None:
        return f"{kind}:{project}:{bead_id}"
    return f"{kind}:{bead_id}"


def agent_option_id(
    snapshot: BeadsSnapshot, project: str, run_id: str, agent: StandingAgent
) -> str:
    """Return the option ID of one agent of a run on a standing task."""
    return row_option_id(snapshot, "agent", project, f"{run_id}:{agent.name}")


def build_bead_options(
    snapshot: BeadsSnapshot | None,
    *,
    project_scope: str | None,
    loading: bool,
    expanded_epics: set[tuple[str, str]],
    jump_hints: Mapping[ArtifactEntryTarget, str] | None = None,
    marks: set[ArtifactEntryTarget] | None = None,
    matched_option_ids: frozenset[str] | None = None,
) -> tuple[list[Option], dict[str, BeadRow]]:
    options: list[Option] = []
    rows: dict[str, BeadRow] = {}
    if snapshot is None or snapshot.project != project_scope:
        label = "Loading beads…" if loading else "Beads have not loaded yet."
        return [Option(single_line_text(label), disabled=True)], rows

    for project, error in sorted(snapshot.errors.items()):
        label = snapshot.display_names.get(project, project)
        options.append(
            Option(
                single_line_text(f"! {label}: {error}", style="bold #FF5F5F"),
                id=f"error:{project}",
                disabled=True,
            )
        )

    active_marks = marks or set()
    filter_active = matched_option_ids is not None
    matched_ids = matched_option_ids or frozenset()
    matched_tasks = {
        (item.project, item.issue.id)
        for item in snapshot.tasks
        if not filter_active
        or row_option_id(snapshot, "task", item.project, item.issue.id) in matched_ids
    }
    all_tasks = ordinary_tasks(snapshot)
    visible_tasks = tuple(
        item for item in all_tasks if (item.project, item.issue.id) in matched_tasks
    )
    visible_flags = tuple(
        item
        for item in snapshot.flags
        if not filter_active
        or row_option_id(snapshot, "flag", item.project, item.issue.id) in matched_ids
    )
    visible_epics: list[ProjectBead] = []
    visible_phases_by_epic: dict[tuple[str, str], tuple[ProjectBead, ...]] = {}
    visible_epic_matches: dict[tuple[str, str], bool] = {}
    for item in snapshot.epics:
        project = item.project
        epic = item.issue
        epic_key = (project, epic.id)
        epic_option_id = row_option_id(snapshot, "epic", project, epic.id)
        epic_matches = not filter_active or epic_option_id in matched_ids
        phase_items = snapshot.phases_by_epic.get((project, epic.id), ())
        visible_phases = tuple(
            phase_item
            for phase_item in phase_items
            if not filter_active
            or row_option_id(
                snapshot,
                "phase",
                phase_item.project,
                phase_item.issue.id,
            )
            in matched_ids
        )
        if epic_matches or visible_phases:
            visible_epics.append(item)
            visible_phases_by_epic[epic_key] = visible_phases
            visible_epic_matches[epic_key] = epic_matches
    if snapshot.standing:
        _append_standing_section(
            options,
            rows,
            snapshot,
            matched_tasks=matched_tasks,
            matched_ids=matched_ids if filter_active else None,
            expanded=expanded_epics,
            jump_hints=jump_hints or {},
            marks=active_marks,
        )
    options.append(
        _section_option(
            "Tasks",
            len(visible_tasks),
            total=len(all_tasks) if filter_active else None,
            triage_count=sum(
                (item.project, item.issue.id) in snapshot.triage_gates
                for item in visible_tasks
            ),
        )
    )
    for item in visible_tasks:
        issue = item.issue
        option_id = row_option_id(snapshot, "task", item.project, issue.id)
        row = BeadRow("task", option_id, item.project, issue)
        rows[option_id] = row
        target = bead_row_target(row)
        options.append(
            Option(
                prepend_jump_hint(
                    prepend_mark_glyph(
                        task_text(
                            issue,
                            stranded=cached_bead_verdict(item.project, issue.id),
                            triage=(item.project, issue.id) in snapshot.triage_gates,
                            plan_link=bool(
                                snapshot.plan_links.get((item.project, issue.id))
                            ),
                            project_badge=project_badge(snapshot, item.project),
                            external_links=snapshot.external_links.get(
                                (item.project, issue.id),
                                (),
                            ),
                        ),
                        target in active_marks,
                    ),
                    (jump_hints or {}).get(target),
                ),
                id=option_id,
            )
        )
    if not visible_tasks:
        options.append(
            Option(
                single_line_text(
                    "  No matching task beads" if filter_active else "  No task beads",
                    style="dim",
                ),
                disabled=True,
            )
        )

    options.append(
        _section_option(
            "Flags",
            len(visible_flags),
            total=len(snapshot.flags) if filter_active else None,
        )
    )
    for item in visible_flags:
        issue = item.issue
        option_id = row_option_id(snapshot, "flag", item.project, issue.id)
        row = BeadRow("flag", option_id, item.project, issue)
        rows[option_id] = row
        target = bead_row_target(row)
        options.append(
            Option(
                prepend_jump_hint(
                    prepend_mark_glyph(
                        flag_text(
                            issue,
                            due=snapshot.flag_due.get((item.project, issue.id)),
                            project_badge=project_badge(snapshot, item.project),
                        ),
                        target in active_marks,
                    ),
                    (jump_hints or {}).get(target),
                ),
                id=option_id,
            )
        )
    if not visible_flags:
        options.append(
            Option(
                single_line_text(
                    "  No matching flag beads" if filter_active else "  No flag beads",
                    style="dim",
                ),
                disabled=True,
            )
        )

    options.append(
        _section_option(
            "Epics",
            len(visible_epics),
            total=len(snapshot.epics) if filter_active else None,
        )
    )
    for item in visible_epics:
        project = item.project
        epic = item.issue
        epic_key = (project, epic.id)
        option_id = row_option_id(snapshot, "epic", project, epic.id)
        row = BeadRow("epic", option_id, project, epic)
        rows[option_id] = row
        target = bead_row_target(row)
        phases = snapshot.phases_by_epic.get(epic_key, ())
        epic_matches = visible_epic_matches.get(epic_key, False)
        visible_phases = visible_phases_by_epic.get(epic_key, ())
        expanded = epic_key in expanded_epics or (
            filter_active and not epic_matches and bool(visible_phases)
        )
        options.append(
            Option(
                prepend_jump_hint(
                    prepend_mark_glyph(
                        epic_text(
                            epic,
                            tuple(phase.issue for phase in phases),
                            expanded=expanded,
                            project=project,
                            ready_ids=snapshot.ready_ids,
                            blocked_ids=snapshot.blocked_ids,
                            plan_link=bool(snapshot.plan_links.get(epic_key)),
                            plan_tier=snapshot.plan_tiers.get(epic_key),
                            project_badge=project_badge(snapshot, project),
                            external_links=snapshot.external_links.get(epic_key, ()),
                        ),
                        target in active_marks,
                    ),
                    (jump_hints or {}).get(target),
                ),
                id=option_id,
            )
        )
        if not expanded:
            continue
        for phase_item in visible_phases_by_epic.get(epic_key, phases):
            phase = phase_item.issue
            phase_id = row_option_id(snapshot, "phase", project, phase.id)
            phase_row = BeadRow("phase", phase_id, project, phase)
            rows[phase_id] = phase_row
            phase_target = bead_row_target(phase_row)
            options.append(
                Option(
                    prepend_jump_hint(
                        prepend_mark_glyph(
                            phase_text(
                                phase,
                                stranded=cached_bead_verdict(project, phase.id),
                                plan_link=bool(
                                    snapshot.plan_links.get((project, phase.id))
                                ),
                                project_badge=project_badge(snapshot, project),
                                external_links=snapshot.external_links.get(
                                    (project, phase.id),
                                    (),
                                ),
                            ),
                            phase_target in active_marks,
                        ),
                        (jump_hints or {}).get(phase_target),
                    ),
                    id=phase_id,
                )
            )
    if not visible_epics:
        options.append(
            Option(
                single_line_text(
                    "  No matching epic beads" if filter_active else "  No epic beads",
                    style="dim",
                ),
                disabled=True,
            )
        )
    return options, rows


def _append_standing_section(
    options: list[Option],
    rows: dict[str, BeadRow],
    snapshot: BeadsSnapshot,
    *,
    matched_tasks: set[tuple[str, str]],
    matched_ids: frozenset[str] | None,
    expanded: set[tuple[str, str]],
    jump_hints: Mapping[ArtifactEntryTarget, str],
    marks: set[ArtifactEntryTarget],
) -> None:
    """Append the standing tasks, with their unfolded runs and agents.

    *matched_ids* is ``None`` without a filter. A match brings along what it is
    folded under, as a phase does its epic. A filter that hides closed beads still
    leaves the history of a matching task to unfold.
    """
    visible: list[tuple[str, StandingRuns]] = []
    shown: dict[tuple[str, str], tuple[Issue, ...]] = {}
    agents: dict[tuple[str, str], tuple[StandingAgent, ...]] = {}
    for key, group in snapshot.standing.items():
        project = key[0]
        for run in group.runs:
            found = tuple(
                agent
                for agent in group.facts.agents.get(run.id, ())
                if matched_ids
                and agent_option_id(snapshot, project, run.id, agent) in matched_ids
            )
            if found and (project, run.id) not in matched_tasks:
                agents[project, run.id] = found
        if key in matched_tasks:
            shown[key] = group.runs
        elif found_runs := tuple(
            run
            for run in group.runs
            if (project, run.id) in matched_tasks or (project, run.id) in agents
        ):
            shown[key] = found_runs
        else:
            continue
        visible.append((project, group))

    options.append(
        _section_option(
            "Standing",
            len(visible),
            total=None if matched_ids is None else len(snapshot.standing),
            needs_you=sum(group.needs_you for _, group in visible),
        )
    )

    def append_row(row: BeadRow, text: Text) -> None:
        rows[row.row_id] = row
        target = bead_row_target(row)
        text = prepend_mark_glyph(text, target in marks)
        options.append(
            Option(prepend_jump_hint(text, jump_hints.get(target)), id=row.row_id)
        )

    def append_note(text: str, *, indent: int) -> None:
        options.append(
            Option(
                single_line_text(f"{' ' * indent}{text}", style="dim"), disabled=True
            )
        )

    def bead_row(project: str, issue: Issue) -> BeadRow:
        option_id = row_option_id(snapshot, "task", project, issue.id)
        return BeadRow("task", option_id, project, issue)

    for project, group in visible:
        key = (project, group.task.id)
        is_open = key in expanded or key not in matched_tasks
        append_row(
            bead_row(project, group.task),
            standing_task_text(
                group,
                expanded=is_open,
                triage=any(
                    (project, run.id) in snapshot.triage_gates for run in group.runs
                ),
                project_badge=project_badge(snapshot, project),
            ),
        )
        if not is_open:
            continue
        newest = shown_runs(shown[key])
        for run in newest:
            run_key = (project, run.id)
            run_is_open = run_key in expanded or run_key in agents
            append_row(
                bead_row(project, run),
                run_row_text(
                    run,
                    group.facts,
                    expanded=run_is_open,
                    triage=run_key in snapshot.triage_gates,
                ),
            )
            if not run_is_open:
                continue
            for agent in agents.get(run_key) or group.facts.agents.get(run.id, ()):
                option_id = agent_option_id(snapshot, project, run.id, agent)
                append_row(
                    BeadRow("agent", option_id, project, run, agent),
                    agent_row_text(agent),
                )
            for note in run_notes(run, group.facts):
                append_note(note, indent=6)
        older = len(shown[key]) - len(newest)
        if not newest:
            append_note("No runs yet", indent=4)
        elif older > 0:
            append_note(f"… {older} older run{'' if older == 1 else 's'}", indent=4)
    if not visible:
        append_note("No matching standing tasks", indent=2)


def _section_option(
    label: str,
    count: int,
    *,
    total: int | None = None,
    triage_count: int = 0,
    needs_you: int = 0,
) -> Option:
    text = single_line_text()
    text.append(f"── {label} ", style=f"bold {ARTIFACTS_ACCENTS['beads']}")
    count_label = str(count) if total is None else f"{count}/{total}"
    text.append(f"({count_label}) ", style="dim")
    if label == "Tasks" and triage_count:
        text.append(f"· ✦ {triage_count} awaiting triage ", style="bold #D787FF")
    elif needs_you:
        text.append(f"· {needs_you_label(needs_you)} ", style="bold yellow")
    elif label == "Epics":
        text.append("· ", style="dim")
        text.append(BLOCKED_STATE_GLYPH, style="bold #FF5F5F")
        text.append(" blocked ", style="dim")
        text.append(READY_STATE_GLYPH, style="bold #5FD787")
        text.append(" ready ", style="dim")
        text.append(LAUNCHED_STATE_GLYPH, style="bold #00D7AF")
        text.append(" launched ", style="dim")
        text.append(STRANDED_GLYPH, style=STRANDED_LEAF_STYLE)
        text.append(" stranded ", style="dim")
    text.append("─" * 8, style="dim #5F5F87")
    return Option(text, id=f"header:{label.casefold()}", disabled=True)


__all__ = [
    "BeadRow",
    "BeadRowKind",
    "agent_option_id",
    "bead_row_target",
    "build_bead_options",
    "row_option_id",
]
