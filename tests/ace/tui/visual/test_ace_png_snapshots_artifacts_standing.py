"""ACE PNG visual snapshot coverage for standing tasks in the Beads pane."""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path

import pytest

from sase.ace.testing import AcePage
from sase.ace.tui.modals.standing_pause_modal import StandingPauseModal
from sase.ace.tui.widgets.artifacts import beads_delivery
from sase.ace.tui.widgets.artifacts.beads_pane import ArtifactsBeadsPane
from sase.ace.tui.widgets.artifacts.entry_navigation import ArtifactEntryTarget
from sase.axe.standing_detail import StandingDetail
from tests.ace.tui._artifacts_plans_helpers import _choices
from tests.ace.tui._standing_task_helpers import standing_snapshot
from tests.ace.tui.visual._ace_png_snapshot_helpers import (
    patch_startup_loaders,
    patches,
    wait_for_startup,
    wait_for_svg_contains,
    wait_for_visual_idle,
)
from tests.ace.tui.visual.png_diff import AcePngSnapshotFixture

pytestmark = pytest.mark.visual

_DETAIL = StandingDetail(
    "running",
    23,
    (),
    (
        ("Last check", "success · test_axe_chop_doctor.py 737 lines"),
        ("Today", "4 of 12 runs"),
        ("Set aside", "bead_preview_render.py"),
    ),
)


@asynccontextmanager
async def _standing_page(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, size: tuple[int, int]
) -> AsyncIterator[tuple[AcePage, ArtifactsBeadsPane]]:
    """Show the pane with a task, its open run and a missed one unfolded."""
    patch_startup_loaders(monkeypatch)
    snapshot = standing_snapshot(tmp_path)
    monkeypatch.setattr(
        "sase.ace.tui.actions.artifacts._collect_artifacts_project_choices",
        _choices,
    )
    monkeypatch.setattr(
        "sase.ace.tui.widgets.artifacts.beads_pane.load_beads_snapshot",
        lambda _project, **_kwargs: snapshot,
    )
    monkeypatch.setattr(beads_delivery, "_load_standing", lambda *_args: _DETAIL)

    async with AcePage(query='"visual"', patches=patches(), size=size) as page:
        await wait_for_startup(page)
        await page.press(page.artifacts_digit("beads"))
        await page.expect_state("artifacts_subtab", "beads")
        pane = page.query_one_widget("#artifacts-beads-pane", ArtifactsBeadsPane)
        await page.wait_for(lambda _state: pane.snapshot is snapshot)
        await page.wait_for(
            lambda _state: getattr(pane, "_project_display_name", None) == "Alpha",
            timeout=15.0,
        )
        for bead_id in ("alpha-s1", "alpha-s1r21", "alpha-s1r22"):
            assert pane.select_entry_target(_target("task", bead_id))
            pane.set_selected_epic_expanded(True)
        assert pane.select_entry_target(_target("task", "alpha-s1"))
        pane._update_detail()
        await wait_for_svg_contains(page, "4 of 12 runs")
        await wait_for_visual_idle(page)
        yield page, pane


def _target(kind: str, *parts: str) -> ArtifactEntryTarget:
    return ArtifactEntryTarget(pane_id="beads", parts=("alpha", kind, *parts))


async def test_artifacts_beads_standing_png_snapshots(
    ace_png_visual: AcePngSnapshotFixture,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    async with _standing_page(monkeypatch, tmp_path, (120, 40)) as (page, _pane):
        ace_png_visual.assert_page_png(
            page,
            "artifacts_beads_standing_unfolded_120x40",
            title="ACE Artifacts - Standing task, its runs and their agents",
        )

        await page.press("z")
        await page.wait_for(
            lambda _state: isinstance(page.app.screen, StandingPauseModal)
        )
        await wait_for_visual_idle(page)
        ace_png_visual.assert_page_png(
            page,
            "standing_pause_modal_120x40",
            title="ACE - Pause a standing task",
        )


@pytest.mark.parametrize("size", [(80, 40), (200, 50)])
async def test_artifacts_beads_standing_agent_png_snapshots(
    ace_png_visual: AcePngSnapshotFixture,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    size: tuple[int, int],
) -> None:
    """A selected agent, whose Enter key the footer names, in both window widths."""
    async with _standing_page(monkeypatch, tmp_path, size) as (page, pane):
        assert pane.select_entry_target(_target("agent", "alpha-s1r21", "split-21"))
        pane._update_detail()
        await wait_for_svg_contains(page, "go to agent")
        await wait_for_visual_idle(page)
        ace_png_visual.assert_page_png(
            page,
            f"artifacts_beads_standing_agent_{size[0]}x{size[1]}",
            title="ACE Artifacts - Agent of a standing task's run",
        )
