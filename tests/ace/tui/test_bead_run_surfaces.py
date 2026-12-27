"""A bead's runs in the Beads detail pane, its Markdown, and the preview."""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

import pytest
from rich.console import Console, RenderableType

from sase.ace.tui.modals.bead_preview_render import (
    bead_card_palette,
    build_bead_related,
)
from sase.ace.tui.models.bead_preview import BeadStoreRef, load_bead_preview
from sase.ace.tui.widgets.artifacts.beads_data import BeadsSnapshot
from sase.ace.tui.widgets.artifacts.beads_data_models import ProjectBead
from sase.ace.tui.widgets.artifacts.beads_detail import (
    bead_preview_markdown,
    bead_properties_header,
)
from sase.bead.model import BeadWorksOn, Dependency, Issue, IssueType, Status
from sase.bead.project import BeadProject
from tests.ace.tui._artifacts_beads_helpers import (  # noqa: F401
    pinned_clock,
    snapshot,
)

pytestmark = pytest.mark.usefixtures("pinned_clock")


def _render(renderable: RenderableType) -> str:
    console = Console(width=100, color_system=None)
    with console.capture() as capture:
        console.print(renderable)
    return capture.get()


@pytest.fixture
def attached(tmp_path: Path) -> tuple[Issue, Issue, BeadsSnapshot]:
    """A bead with one run and one other blocker, and the snapshot of both."""
    base = snapshot(tmp_path)
    blocker = base.tasks[1].issue
    run = Issue(
        "alpha-run",
        "Fix the flaky tests",
        issue_type=IssueType.TASK,
        status=Status.IN_PROGRESS,
        created_at="2026-07-08T15:46:00Z",
        works_on=BeadWorksOn("alpha-ready"),
    )
    named = replace(
        base.tasks[0].issue,
        dependencies=[
            Dependency("alpha-ready", bead_id, "2026-07-08T11:46:00Z")
            for bead_id in (run.id, blocker.id)
        ],
    )
    tasks = tuple(ProjectBead("alpha", issue) for issue in (named, blocker, run))
    return named, run, replace(base, tasks=tasks)


def _detail(issue: Issue, value: BeadsSnapshot) -> list[str]:
    rendered = _render(
        bead_properties_header(issue, value, project="alpha", project_name="Alpha")
    )
    return [" ".join(line.split()) for line in rendered.splitlines()]


def test_the_detail_pane_shows_both_sides(
    attached: tuple[Issue, Issue, BeadsSnapshot],
) -> None:
    named, run, value = attached

    lines = _detail(named, value)
    assert "Runs ● alpha-run running 14m Fix the flaky tests" in lines
    assert "Dependencies ○ alpha-open open" in lines
    assert sum("alpha-run" in line for line in lines) == 1

    assert "For alpha-ready · Ready for triage · closes when done" in _detail(
        run, value
    )


def test_the_markdown_preview_shows_both_sides(
    attached: tuple[Issue, Issue, BeadsSnapshot],
) -> None:
    named, run, value = attached

    markdown = bead_preview_markdown(named, value, project="alpha")
    assert (
        "\n## Runs\n\n- ● alpha-run — running 14m — Fix the flaky tests\n"
        "\n## Dependencies\n\n- alpha-open — open\n"
    ) in markdown

    assert (
        "**For:** alpha-ready · Ready for triage · closes when done"
        in bead_preview_markdown(run, value, project="alpha")
    )


@pytest.mark.parametrize("released", [False, True])
def test_the_preview_card_shows_both_sides(tmp_path: Path, released: bool) -> None:
    with BeadProject.init(tmp_path) as project:
        named = project.create(
            "Flaky tests", IssueType.TASK, task_type="bug", size="small"
        ).id
        run = project.create(
            "Fix them",
            IssueType.TASK,
            task_type="bug",
            size="small",
            works_on=BeadWorksOn(named, "never"),
        ).id
        blocker = project.create(
            "Other blocker", IssueType.TASK, task_type="bug", size="small"
        ).id
        for target in (blocker,) if released else (run, blocker):
            project.add_dependency(named, target)
        store = BeadStoreRef("alpha", "Alpha", project.beads_dir, tmp_path)
    palette = bead_card_palette(SimpleNamespace(background="#000", foreground="#fff"))

    def related(bead_id: str) -> str:
        block = build_bead_related(load_bead_preview(bead_id, store), palette=palette)
        assert block is not None
        return _render(block)

    card = related(named)
    assert ("RUNS" in card and "Fix them" in card) is not released
    assert f"Blocked by\n○ {blocker} · Other blocker" in card
    assert f"For  ○ {named} · Flaky tests · stays open" in related(run)
