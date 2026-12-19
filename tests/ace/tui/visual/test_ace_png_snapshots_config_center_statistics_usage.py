"""ACE PNG snapshots for the Statistics Usage view."""

from __future__ import annotations

import pytest

from sase.ace.testing import AcePage
from sase.ace.tui.modals.statistics_pane import StatisticsPane
from tests.ace.tui.visual._ace_config_center_statistics_png_snapshot_shared import (
    open_statistics_modal,
    patch_siblings,
    patch_statistics_usage,
)
from tests.ace.tui.visual._ace_png_snapshot_helpers import (
    patches,
    wait_for_startup,
    wait_for_visual_idle,
)
from tests.ace.tui.visual.png_diff import AcePngSnapshotFixture

pytestmark = pytest.mark.visual


async def _wait_usage_settled(
    page: AcePage,
    pane: StatisticsPane,
    *,
    drilldown: str | None = None,
) -> None:
    await page.wait_for(
        lambda _state: (
            pane._view == "usage"
            and pane._usage_drilldown_provider == drilldown
            and pane._last_result is not None
            and pane._last_result.usage_stats is not None
            and pane._last_result.usage_stats.drilldown_provider == drilldown
            and not pane._loading
            and pane._usage_last_painted_width is not None
            and pane._usage_last_painted_width == pane._usage_body_width()
        )
    )
    await wait_for_visual_idle(page)


async def test_config_center_statistics_usage_overview_png_snapshot(
    ace_png_visual: AcePngSnapshotFixture,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    patch_siblings(monkeypatch)
    patch_statistics_usage(monkeypatch)

    async with AcePage(query='"visual"', patches=patches()) as page:
        await wait_for_startup(page)
        page.app.theme = "textual-dark"
        await page.press(page.artifacts_digit("patches"))
        await page.expect_state("artifacts_subtab", "patches")
        _, pane = await open_statistics_modal(page)
        pane._set_view("usage")
        await _wait_usage_settled(page, pane)

        ace_png_visual.assert_page_png(
            page,
            "config_center_statistics_usage_overview_120x40",
            title="ACE SASE Admin Center — Statistics Usage overview",
        )


async def test_config_center_statistics_usage_drilldown_png_snapshot(
    ace_png_visual: AcePngSnapshotFixture,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    patch_siblings(monkeypatch)
    patch_statistics_usage(monkeypatch)

    async with AcePage(query='"visual"', patches=patches()) as page:
        await wait_for_startup(page)
        page.app.theme = "textual-dark"
        await page.press(page.artifacts_digit("patches"))
        await page.expect_state("artifacts_subtab", "patches")
        _, pane = await open_statistics_modal(page)
        pane._set_view("usage")
        await _wait_usage_settled(page, pane)
        await page.press("j")
        assert pane._usage_selected_provider == "claude"
        await page.press("enter")
        await _wait_usage_settled(page, pane, drilldown="claude")

        ace_png_visual.assert_page_png(
            page,
            "config_center_statistics_usage_drilldown_120x40",
            title="ACE SASE Admin Center — Statistics Usage drilldown",
        )


async def test_config_center_statistics_usage_cold_start_narrow_png_snapshot(
    ace_png_visual: AcePngSnapshotFixture,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    patch_siblings(monkeypatch)
    patch_statistics_usage(monkeypatch, cold_start=True)

    async with AcePage(
        query='"visual"',
        patches=patches(),
        size=(90, 30),
    ) as page:
        await wait_for_startup(page)
        page.app.theme = "textual-dark"
        await page.press(page.artifacts_digit("patches"))
        await page.expect_state("artifacts_subtab", "patches")
        _, pane = await open_statistics_modal(page)
        pane._project_filter = "gh_acme__widgets"
        pane._set_view("usage")
        await _wait_usage_settled(page, pane)
        assert pane._compact_scope is True

        ace_png_visual.assert_page_png(
            page,
            "config_center_statistics_usage_cold_start_narrow_90x30",
            title="ACE SASE Admin Center — Statistics Usage cold start narrow",
        )
