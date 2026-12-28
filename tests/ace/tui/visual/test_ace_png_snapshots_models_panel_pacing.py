"""Visual coverage for weekly usage pacing and the hand over confirmation."""

from pathlib import Path

import pytest
from textual.widgets import OptionList

from sase.ace.testing import AcePage
from sase.ace.tui.modals import ModelsPanel
from tests._models_panel_helpers import highlight_row
from tests._models_panel_pacing_helpers import setup_pacing
from tests.ace.tui.visual._ace_png_snapshot_helpers import (
    patch_startup_loaders,
    patches,
    wait_for_startup,
    wait_for_state,
    wait_for_visual_idle,
)
from tests.ace.tui.visual.png_diff import AcePngSnapshotFixture

pytestmark = pytest.mark.visual


@pytest.mark.parametrize(
    "case",
    ["on", "off", "blocked", "overridden", "missing", "narrow", "card", "confirm"],
)
async def test_models_panel_pacing_png_snapshot(
    ace_png_visual: AcePngSnapshotFixture,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    case: str,
) -> None:
    patch_startup_loaders(monkeypatch)
    size = (80, 32) if case == "narrow" else (120, 40)
    async with AcePage(query='"visual"', patches=patches(), size=size) as page:
        await wait_for_startup(page)
        await page.press(page.artifacts_digit("patches"))
        await page.expect_state("artifacts_subtab", "patches")
        setup_pacing(
            monkeypatch, tmp_path, "blocked" if case in {"confirm", "card"} else case
        )
        panel = ModelsPanel()
        page.app.push_screen(panel)
        await page.expect_modal("ModelsPanel")
        await wait_for_state(
            page,
            lambda: (
                "medium" in panel._row_by_id and panel._provider_snapshot_worker is None
            ),
            description="pacing projection and alias rows loaded",
        )
        assert panel._provider_snapshot.pacing.enabled == (case != "off")
        highlight_row(panel, "medium")
        panel.query_one(OptionList).scroll_to_highlight()
        if case in {"confirm", "card"}:
            await page.press("P" if case == "card" else "O")
            await page.expect_modal("_PacingCard")
        await wait_for_visual_idle(page)
        ace_png_visual.assert_page_png(
            page,
            f"models_panel_pacing_{case}_{size[0]}x{size[1]}",
            title=f"ACE Launch Control — usage pacing ({case})",
        )
