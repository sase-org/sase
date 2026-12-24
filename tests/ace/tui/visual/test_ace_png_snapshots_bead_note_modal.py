"""ACE PNG visual snapshot coverage for the Add note dialog."""

from __future__ import annotations

from pathlib import Path
from unittest.mock import Mock

import pytest

from sase.ace.testing import AcePage
from sase.ace.tui.widgets.artifacts.beads_pane import ArtifactsBeadsPane
from sase.ace.tui.widgets.artifacts.entry_navigation import ArtifactEntryTarget
from sase.bead.changes.interrupt import InterruptChoice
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


async def test_bead_note_modal_interrupt_png_snapshot(
    ace_png_visual: AcePngSnapshotFixture,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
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
        "sase.ace.tui.actions.bead_note_flow.find_bead_for_note",
        lambda _project, _bead_id: (tmp_path, Mock()),
    )
    monkeypatch.setattr(
        "sase.bead.changes.interrupt.interrupt_choice",
        lambda _issue: InterruptChoice("mon-1", "Stop `just check` now (8m so far)"),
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
        await page.press("N")
        await page.expect_modal("BeadNoteModal")
        await wait_for_svg_contains(page, "8m so far")
        await page.press(*"Stop", "ctrl+r")
        await wait_for_visual_idle(page)
        assert_page_svg_contains(page, "Ctrl+R")

        ace_png_visual.assert_page_png(
            page,
            "bead_note_modal_interrupt_120x40",
            title="ACE Add note dialog with a monitor to stop",
        )
