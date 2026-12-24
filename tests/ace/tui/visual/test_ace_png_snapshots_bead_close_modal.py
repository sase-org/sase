"""ACE PNG visual snapshot coverage for the Close bead dialog."""

from __future__ import annotations

from pathlib import Path

import pytest
from textual.widgets import Checkbox, Select

from sase.ace.testing import AcePage
from sase.ace.tui.widgets.artifacts.beads_pane import ArtifactsBeadsPane
from sase.ace.tui.widgets.artifacts.entry_navigation import ArtifactEntryTarget
from sase.agent.bead_stop import BeadAgent, BeadAgentsReport
from tests.ace.tui._artifacts_beads_helpers import snapshot as _snapshot
from tests.ace.tui._artifacts_plans_helpers import _choices
from tests.ace.tui.visual._ace_png_snapshot_helpers import (
    patches,
    patch_startup_loaders,
    wait_for_startup,
    wait_for_svg_contains,
    wait_for_visual_idle,
)
from tests.ace.tui.visual.png_diff import AcePngSnapshotFixture

pytestmark = pytest.mark.visual


def _agents(project: str, bead_id: str) -> BeadAgentsReport:
    working = tuple(
        BeadAgent(f"/turns/{n}", f"alpha-open.{n}", project, "working", "running")
        for n in range(3)
    )
    last = BeadAgent(
        "/turns/code", "alpha-open--code", project, "finishing", "finishing"
    )
    return BeadAgentsReport(project, (bead_id,), agents=(*working, last))


@pytest.mark.parametrize(
    ("state", "keep", "size", "shown"),
    [
        ("stops_agents", False, (120, 40), "may finish first."),
        ("keeps_agents", True, (120, 40), "Keeps 4 agents running."),
        ("stops_agents", False, (80, 24), "may finish first."),
    ],
    ids=["stops", "keeps", "stops-80x24"],
)
async def test_bead_close_modal_png_snapshots(
    ace_png_visual: AcePngSnapshotFixture,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    state: str,
    keep: bool,
    size: tuple[int, int],
    shown: str,
) -> None:
    patch_startup_loaders(monkeypatch)
    snapshot = _snapshot(tmp_path)
    monkeypatch.setattr(
        "sase.ace.tui.actions.artifacts._collect_artifacts_project_choices",
        _choices,
    )
    monkeypatch.setattr(
        "sase.ace.tui.widgets.artifacts.beads_pane.load_beads_snapshot",
        lambda _project, **_kwargs: snapshot,
    )
    monkeypatch.setattr(
        "sase.ace.tui.actions._artifacts_beads_mutations.find_agents_to_stop", _agents
    )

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
        assert pane.select_entry_target(
            ArtifactEntryTarget(pane_id="beads", parts=("alpha", "task", "alpha-open"))
        )
        page.app.action_beads_close()
        await page.expect_modal("BeadCloseModal")
        modal = page.app.screen
        modal.query_one("#bead-close-resolution", Select).value = "canceled"
        modal.query_one("#bead-close-keep-agents", Checkbox).value = keep
        await page.wait_for(
            lambda _state: shown in str(modal.query_one("#bead-close-agents").render())  # type: ignore[attr-defined]
        )
        await wait_for_svg_contains(page, shown)
        await wait_for_visual_idle(page)

        ace_png_visual.assert_page_png(
            page,
            f"bead_close_modal_{state}_{size[0]}x{size[1]}",
            title=f"ACE Close bead dialog: {state}",
        )
