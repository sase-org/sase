"""ACE PNG visual snapshot coverage for how far changes to a bead got."""

from __future__ import annotations

from pathlib import Path

import pytest

from sase.ace.testing import AcePage
from sase.ace.tui.widgets.artifacts.beads_pane import ArtifactsBeadsPane
from sase.ace.tui.widgets.artifacts.entry_navigation import ArtifactEntryTarget
from sase.bead.changes.delivery import BeadDelivery, DeliverySteps
from sase.bead.model import BeadNote, Status
from sase.core.bead_changes_facade import BeadChange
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

_NOTED_AT = "2026-07-30T22:12:00Z"


def _change(event_id: str, kind: str, *fields: str) -> BeadChange:
    return BeadChange(event_id, kind, "human", "owner", _NOTED_AT, fields)


async def test_artifacts_beads_delivery_detail_png_snapshot(
    ace_png_visual: AcePngSnapshotFixture,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    patch_startup_loaders(monkeypatch)
    snapshot = _snapshot(tmp_path)
    issue = snapshot.tasks[1].issue
    issue.status = Status.IN_PROGRESS
    issue.assignee = "alpha-open"
    issue.notes = [
        BeadNote("note-1", _NOTED_AT, "owner", "Keep the existing JSON shape."),
        BeadNote("note-2", _NOTED_AT, "owner", "Use tests/fixtures/new."),
    ]
    delivery = BeadDelivery(
        (
            (
                _change("edit-1", "fields_edited", "description"),
                DeliverySteps(("Shown",)),
            ),
            (
                _change("note-1", "note_added"),
                # A bead with followers: the owner's step and one count.
                DeliverySteps(
                    ("Read 18:26 · Read by 2 of 6 followers · 1 finished before it",)
                ),
            ),
            (
                _change("note-2", "note_added"),
                DeliverySteps(("alpha-open: Too late", "helper: Saved"), named=True),
            ),
        )
    )
    monkeypatch.setattr(
        "sase.ace.tui.widgets.artifacts.beads_delivery._load",
        lambda _project, shown: delivery if shown.id == issue.id else BeadDelivery(),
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
        await wait_for_svg_contains(page, "Changes")
        # The notes start below the fold.
        pane.query_one("#beads-detail-scroll").scroll_end(animate=False)
        await wait_for_svg_contains(page, "helper: Saved")
        await wait_for_visual_idle(page)

        for token in ("Shown", "Read 18:26", "followers", "Too late"):
            assert_page_svg_contains(page, token)

        ace_png_visual.assert_page_png(
            page,
            "artifacts_beads_delivery_detail_120x40",
            title="ACE Artifacts - Beads change delivery",
        )
