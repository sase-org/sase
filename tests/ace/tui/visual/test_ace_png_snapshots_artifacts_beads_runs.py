"""ACE PNG visual snapshot coverage for a bead with runs in the detail pane."""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path

import pytest

from sase.ace.testing import AcePage
from sase.ace.tui.widgets.artifacts.beads_data_models import ProjectBead
from sase.ace.tui.widgets.artifacts.beads_pane import ArtifactsBeadsPane
from sase.ace.tui.widgets.artifacts.entry_navigation import ArtifactEntryTarget
from sase.bead.model import (
    BeadReturn,
    BeadWorksOn,
    Dependency,
    Issue,
    IssueType,
    Resolution,
    ReturnOutcome,
    Status,
)
from tests.ace.tui._artifacts_beads_helpers import snapshot as _snapshot
from tests.ace.tui._artifacts_plans_helpers import _choices
from tests.ace.tui.visual._ace_agents_png_snapshot_helpers import (
    assert_page_svg_contains,
)
from tests.ace.tui.visual._ace_png_snapshot_helpers import (
    patches,
    patch_startup_loaders,
    wait_for_startup,
    wait_for_svg_contains,
    wait_for_visual_idle,
)
from tests.ace.tui.visual.png_diff import AcePngSnapshotFixture

pytestmark = pytest.mark.visual


def _runs(named_id: str) -> tuple[Issue, Issue]:
    ended = Issue(
        "alpha-r1",
        "Fix the flaky tests",
        issue_type=IssueType.TASK,
        status=Status.CLOSED,
        resolution=Resolution.DONE,
        created_at="2026-07-04T12:00:00Z",
        closed_at="2026-07-05T12:00:00Z",
        works_on=BeadWorksOn(named_id),
        return_record=BeadReturn(
            ReturnOutcome.PARTIAL,
            "Fixed two of the three rows",
            "Run the tests",
            "alpha.agent",
            "2026-07-05T12:00:00Z",
            no_evidence="A fixture",
        ),
    )
    running = Issue(
        "alpha-r2",
        "Fix the last row",
        issue_type=IssueType.TASK,
        status=Status.IN_PROGRESS,
        created_at="2026-07-06T12:00:00Z",
        works_on=BeadWorksOn(named_id),
    )
    return ended, running


async def test_artifacts_beads_runs_detail_png_snapshot(
    ace_png_visual: AcePngSnapshotFixture,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    patch_startup_loaders(monkeypatch)
    base = _snapshot(tmp_path)
    ready, named = base.tasks
    runs = _runs(named.issue.id)
    named = replace(
        named,
        issue=replace(
            named.issue,
            dependencies=[
                Dependency(named.issue.id, issue.id, issue.created_at)
                for issue in (*runs, ready.issue)
            ],
        ),
    )
    snapshot = replace(
        base,
        tasks=(ready, named, *(ProjectBead("alpha", run) for run in runs)),
    )
    monkeypatch.setattr(
        "sase.ace.tui.actions.artifacts._collect_artifacts_project_choices",
        _choices,
    )
    monkeypatch.setattr(
        "sase.ace.tui.widgets.artifacts.beads_pane.load_beads_snapshot",
        lambda _project, **_kwargs: snapshot,
    )

    async with AcePage(query='"visual"', patches=patches()) as page:
        await wait_for_startup(page)
        await page.press(page.artifacts_digit("beads"))
        await page.expect_state("artifacts_subtab", "beads")
        pane = page.query_one_widget("#artifacts-beads-pane", ArtifactsBeadsPane)
        await page.wait_for(lambda _state: pane.snapshot is snapshot)
        await page.wait_for(
            lambda _state: getattr(pane, "_project_display_name", None) == "Alpha",
            timeout=15.0,
        )
        assert pane.select_entry_target(
            ArtifactEntryTarget(pane_id="beads", parts=("alpha", "task", "alpha-open"))
        )
        pane._update_detail()
        await wait_for_svg_contains(page, "alpha-r2")
        await wait_for_visual_idle(page)

        for token in ("Runs", "alpha-r1", "partial", "running", "Dependencies"):
            assert_page_svg_contains(page, token)

        ace_png_visual.assert_page_png(
            page,
            "artifacts_beads_runs_detail_120x40",
            title="ACE Artifacts - Beads runs detail",
        )
