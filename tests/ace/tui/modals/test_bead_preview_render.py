"""Tests for bead preview card render helpers."""

from __future__ import annotations

import io
from pathlib import Path
from types import SimpleNamespace

import pytest
from rich.console import Console, Group

from sase.ace.tui.modals.bead_preview_render import (
    BeadCardPalette,
    bead_card_palette,
    bead_notes_markdown,
    build_bead_loading_title,
    build_bead_meta,
    build_bead_related,
    build_bead_title,
    build_bead_why,
)
from sase.ace.tui.models.bead_preview import BeadPreview, BeadStoreRef
from sase.ace.tui.widgets.artifacts.beads_note_body import note_markdown
from sase.bead.model import (
    BeadNote,
    BeadTier,
    Issue,
    IssueType,
    Resolution,
    Status,
)


def _render_text(renderable: object) -> str:
    console = Console(file=io.StringIO(), width=100, record=True)
    console.print(renderable)
    return console.export_text()


def _store() -> BeadStoreRef:
    return BeadStoreRef(
        project_key="sase",
        project_label="sase",
        beads_dir=Path("/tmp/beads"),
        primary_workspace=Path("/tmp"),
    )


def _issue(**overrides: object) -> Issue:
    values: dict[str, object] = {
        "id": "sase-1aa",
        "title": "Bead title",
        "status": Status.OPEN,
        "issue_type": IssueType.TASK,
        "description": "A description.",
    }
    values.update(overrides)
    return Issue(**values)  # type: ignore[arg-type]


def _palette() -> BeadCardPalette:
    return bead_card_palette(
        SimpleNamespace(background="#1a1a1a", foreground="#f0f0f0")
    )


def test_identity_for_epic_tale_plan_phase_task_and_flag() -> None:
    epic = _issue(issue_type=IssueType.PLAN, tier=BeadTier.EPIC)
    tale = _issue(issue_type=IssueType.PLAN, tier=BeadTier.PLAN)
    plan = _issue(issue_type=IssueType.PLAN, tier=None)
    phase = _issue(issue_type=IssueType.PHASE, parent_id="sase-1aa")
    task = _issue(issue_type=IssueType.TASK, task_type="bug")
    flag = _issue(
        issue_type=IssueType.TASK,
        task_type="flag",
        task_type_fields={
            "key": "plugins_enabled",
            "remove_by_date": "2027-01-01",
            "remove_by_release": "1.0.0",
        },
    )
    palette = _palette()
    for issue, label in (
        (epic, "EPIC"),
        (tale, "TALE"),
        (plan, "PLAN"),
        (phase, "PHASE"),
        (task, "TASK · bug"),
        (flag, "FLAG"),
    ):
        title = _render_text(build_bead_title(issue, project_label="", palette=palette))
        assert title.splitlines()[0].endswith(f" {label}  {issue.id}")


def test_title_and_chips_for_epic_phase_task_flag_and_closed() -> None:
    palette = _palette()
    epic = _issue(
        issue_type=IssueType.PLAN,
        tier=BeadTier.EPIC,
        status=Status.IN_PROGRESS,
        title="Epic title",
    )
    title = _render_text(build_bead_title(epic, project_label="sase", palette=palette))
    assert "EPIC" in title
    assert "sase-1aa" in title
    assert "Epic title" in title
    assert "sase" in title
    assert "◐ in progress" in title

    phase = _issue(
        issue_type=IssueType.PHASE,
        parent_id="sase-1aa",
        size="medium",
        id="sase-1aa.1",
    )
    phase_title = _render_text(
        build_bead_title(phase, project_label="sase", palette=palette)
    )
    assert "PHASE" in phase_title
    assert "medium" in phase_title

    flag = _issue(
        issue_type=IssueType.TASK,
        task_type="flag",
        task_type_fields={
            "key": "plugins_enabled",
            "remove_by_date": "2027-01-01",
            "remove_by_release": "1.0.0",
        },
    )
    flag_title = _render_text(
        build_bead_title(flag, project_label="sase", palette=palette)
    )
    assert "FLAG" in flag_title
    assert "plugins_enabled" in flag_title

    closed = _issue(
        status=Status.CLOSED,
        resolution=Resolution.DONE,
        close_reason="shipped",
        closed_at="2026-11-01T00:00:00-04:00",
    )
    closed_title = _render_text(
        build_bead_title(closed, project_label="sase", palette=palette)
    )
    assert "● closed" in closed_title
    assert "done" in closed_title


def test_light_theme_colors_differ_from_dark() -> None:
    dark = bead_card_palette(
        SimpleNamespace(background="#1a1a1a", foreground="#f5f5f5")
    )
    light = bead_card_palette(
        SimpleNamespace(background="#f5f5f5", foreground="#1a1a1a")
    )
    assert dark.plan != light.plan
    assert dark.phase != light.phase
    assert dark.task != light.task


def test_loading_title_and_meta_plan_notes() -> None:
    loading = _render_text(
        build_bead_loading_title(
            "sase-1aa",
            project_label="sase",
            accent="#FFD700",
        )
    )
    assert "sase-1aa" in loading
    assert "sase" in loading

    preview = BeadPreview(
        issue=_issue(
            issue_type=IssueType.PHASE,
            parent_id="sase-1",
            created_at="2026-11-01T00:00:00-04:00",
            updated_at="2026-11-14T00:00:00-04:00",
            notes=[
                BeadNote(
                    id="n1",
                    timestamp="2026-11-14T00:00:00-04:00",
                    author="bryan",
                    text="first line\nsecond line\nthird line\nfourth",
                )
            ],
        ),
        ancestors=(),
        children=(),
        depends_on=(),
        blocks=(),
        store=_store(),
        plan_reference="gmail_archive.md",
        plan_source="parent",
        plan_path=None,
    )
    meta = _render_text(build_bead_meta(preview))
    assert "Plan (epic)" in meta
    assert "cannot resolve" in meta
    assert "Notes" in meta
    assert "1 · latest" in meta
    # The notes are shown in full below the facts.
    assert "first line" not in meta


def test_meta_abbreviates_only_paths_under_home() -> None:
    for path, expected in (
        (str(Path.home() / "plans/x.md"), "~/plans/x.md"),
        ("/not-home/x.md", "/not-home/x.md"),
    ):
        preview = BeadPreview(
            issue=_issue(),
            ancestors=(),
            children=(),
            depends_on=(),
            blocks=(),
            store=_store(),
            plan_reference=None,
            plan_source="self",
            plan_path=path,
        )
        assert expected in _render_text(build_bead_meta(preview))


def test_progress_meter_caps_at_twelve_and_counts_all_closed() -> None:
    children = tuple(
        _issue(
            id=f"sase-1aa.{index}",
            title=f"Phase {index}",
            issue_type=IssueType.PHASE,
            parent_id="sase-1aa",
            status=Status.CLOSED if index <= 12 else Status.OPEN,
        )
        for index in range(1, 14)
    )
    title = _render_text(
        build_bead_title(
            _issue(issue_type=IssueType.PLAN),
            project_label="",
            palette=_palette(),
            children=children,
        )
    )
    assert "●" * 12 + "… 12/13 phases closed" in title


def test_related_dims_closed_children_and_uses_relative_ids() -> None:
    palette = _palette()
    preview = BeadPreview(
        issue=_issue(
            id="sase-1aa",
            issue_type=IssueType.PLAN,
            tier=BeadTier.EPIC,
            title="Epic title",
        ),
        ancestors=(),
        children=(
            _issue(
                id="sase-1aa.1",
                title="Closed phase",
                issue_type=IssueType.PHASE,
                parent_id="sase-1aa",
                status=Status.CLOSED,
                size="small",
            ),
            _issue(
                id="sase-1aa.2",
                title="Open phase",
                issue_type=IssueType.PHASE,
                parent_id="sase-1aa",
                status=Status.OPEN,
                size="medium",
            ),
        ),
        depends_on=(),
        blocks=(),
        store=_store(),
        plan_reference=None,
        plan_source=None,
        plan_path=None,
    )
    block = build_bead_related(preview, palette=palette)
    assert block is not None
    related = _render_text(block)
    assert "PHASES" in related
    assert ".1" in related
    assert ".2" in related
    assert "sase-1aa.1" not in related
    assert "Closed phase" in related
    assert "Open phase" in related
    dim_text = "".join(
        segment.text
        for segment in Console(width=100).render(block)
        if segment.style and segment.style.dim
    )
    assert "Closed phase" in dim_text
    assert "Open phase" not in dim_text


def test_related_lineage_dependencies_and_unresolved_ancestor() -> None:
    palette = _palette()
    epic = _issue(
        id="sase-1aa",
        title="Gmail archive on task close",
        issue_type=IssueType.PLAN,
        tier=BeadTier.EPIC,
        status=Status.IN_PROGRESS,
    )
    blocker = _issue(
        id="sase-1ab",
        title="Blocked on spike",
        status=Status.IN_PROGRESS,
    )
    blocked = _issue(
        id="sase-1ac",
        title="Downstream",
        status=Status.OPEN,
    )
    preview = BeadPreview(
        issue=_issue(
            id="sase-1aa.2",
            title="Archive machinery",
            issue_type=IssueType.PHASE,
            parent_id="sase-1aa",
            size="medium",
        ),
        ancestors=(epic, None),
        children=(),
        depends_on=(blocker, None),
        blocks=(blocked,),
        store=_store(),
        plan_reference=None,
        plan_source="parent",
        plan_path=None,
    )
    related = _render_text(build_bead_related(preview, palette=palette))
    assert "Epic" in related
    assert "sase-1aa" in related
    assert "Gmail archive on task close" in related
    assert "Parent" in related
    assert "?" in related
    assert "Blocked by" in related
    assert "sase-1ab" in related
    assert "Blocks" in related
    assert "sase-1ac" in related
    assert "CHILDREN" not in related
    assert "PHASES" not in related


def test_title_breadcrumb_and_chip_meter() -> None:
    palette = _palette()
    children = tuple(
        _issue(
            id=f"sase-1aa.{index}",
            title=f"Phase {index}",
            issue_type=IssueType.PHASE,
            parent_id="sase-1aa",
            status=Status.CLOSED if index < 5 else Status.IN_PROGRESS,
            size="small",
        )
        for index in range(1, 6)
    )
    epic = _issue(
        id="sase-1aa",
        title="Epic title",
        issue_type=IssueType.PLAN,
        tier=BeadTier.EPIC,
        status=Status.IN_PROGRESS,
    )
    title = _render_text(
        build_bead_title(
            epic,
            project_label="sase",
            palette=palette,
            children=children,
            breadcrumb="sase-1aa.2",
        )
    )
    assert "⌫" in title
    assert "sase-1aa.2" in title
    assert "4/5 phases closed" in title


def _with_notes(count: int) -> Issue:
    return _issue(
        notes=[
            BeadNote(
                id=f"n{number}",
                timestamp="2026-11-14T00:00:00-04:00",
                author="bryan",
                text=f"Text of note {number}.\n\nIts last line.",
            )
            for number in range(1, count + 1)
        ]
    )


def test_notes_are_shown_in_full_oldest_first() -> None:
    assert bead_notes_markdown(_issue()) == ""
    shown = bead_notes_markdown(_with_notes(20))

    assert "## Notes (20)" in shown
    assert "older note" not in shown
    numbers = [line.split()[1] for line in shown.splitlines() if line[:4] == "### "]
    assert numbers == [f"#{number}" for number in range(1, 21)]
    assert shown.count("Its last line.") == 20


@pytest.mark.parametrize(
    ("count", "line"),
    [
        (21, "*1 older note not shown. Enter shows them all.*"),
        (25, "*5 older notes not shown. Enter shows them all.*"),
    ],
)
def test_a_long_log_keeps_its_newest_notes_and_their_numbers(
    count: int, line: str
) -> None:
    issue = _with_notes(count)
    lines = bead_notes_markdown(issue).splitlines()

    assert f"## Notes ({count})" in lines
    numbers = [text.split()[1] for text in lines if text[:4] == "### "]
    assert numbers == [f"#{number}" for number in range(count - 19, count + 1)]
    first = next(index for index, text in enumerate(lines) if text[:4] == "### ")
    assert lines.index(line) < first
    # The Beads pane still shows every note.
    assert sum(text[:4] == "### " for text in note_markdown(issue)) == count


def test_the_why_line_is_one_line_of_plain_text() -> None:
    why = build_bead_why("[bold]a\x1b[31m\nb[/bold] works on this bead " + "x" * 200)
    # In a group, as on the card: printing a bare text would wrap it.
    shown = _render_text(Group(why)).rstrip("\n")

    assert shown.startswith("↳ [bold]a b[/bold] works on this bead xxx")
    assert "\n" not in shown
    assert shown.rstrip().endswith("…")
