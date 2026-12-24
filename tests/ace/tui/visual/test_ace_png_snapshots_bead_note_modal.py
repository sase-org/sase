"""ACE PNG visual snapshot coverage for the Add note dialog."""

from __future__ import annotations

from pathlib import Path

import pytest

from sase.ace.testing import AcePage
from sase.ace.tui.widgets.artifacts.beads_pane import ArtifactsBeadsPane
from sase.ace.tui.widgets.artifacts.entry_navigation import ArtifactEntryTarget
from sase.bead.changes.interrupt import InterruptChoice
from sase.bead.changes.outlook import NoteOutlook
from sase.bead.model import Issue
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

_MONITORING = NoteOutlook(
    "monitoring", "alpha-open", "alpha-open sees this when its monitor finishes."
)
_CHOICE = InterruptChoice(
    "mon-1", "Stop `just check` now (8m so far)", "just check", "alpha-open"
)


@pytest.mark.parametrize(
    "size", [(120, 40), (80, 24)], ids=lambda size: f"{size[0]}x{size[1]}"
)
@pytest.mark.parametrize(
    ("state", "outlook", "choice", "keys", "shown"),
    [
        ("interrupt", _MONITORING, _CHOICE, ("ctrl+r",), "restarts alpha-open."),
        ("offer", _MONITORING, _CHOICE, (), "its monitor finishes."),
        (
            "working",
            NoteOutlook(
                "working",
                "alpha-open",
                "alpha-open sees this after its next sase command.",
            ),
            None,
            (),
            "after its next sase command.",
        ),
        (
            "finished",
            NoteOutlook(
                "finished",
                "alpha-open",
                "alpha-open has finished and will not see this.",
            ),
            None,
            (),
            "will not see this.",
        ),
    ],
    ids=["ticked", "unticked", "working", "finished"],
)
async def test_bead_note_modal_png_snapshots(
    ace_png_visual: AcePngSnapshotFixture,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    size: tuple[int, int],
    state: str,
    outlook: NoteOutlook,
    choice: InterruptChoice | None,
    keys: tuple[str, ...],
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
        "sase.ace.tui.actions.bead_note_flow.find_bead_for_note",
        lambda _project, bead_id: (
            tmp_path,
            Issue(id=bead_id, title="Return JSON from the exporter"),
        ),
    )
    monkeypatch.setattr(
        "sase.ace.tui.actions.bead_note_flow.find_note_outlook",
        lambda _checkout, _issue: outlook,
    )
    monkeypatch.setattr(
        "sase.bead.changes.interrupt.interrupt_choice", lambda _issue: choice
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
        await page.press("N")
        await page.expect_modal("BeadNoteModal")
        await wait_for_svg_contains(page, "alpha-open ")
        await page.press(*"Stop", *keys)
        await wait_for_svg_contains(page, shown)
        await wait_for_visual_idle(page)
        assert_page_svg_contains(page, "Return JSON from the exporter")

        ace_png_visual.assert_page_png(
            page,
            f"bead_note_modal_{state}_{size[0]}x{size[1]}",
            title=f"ACE Add note dialog: {state}",
        )
