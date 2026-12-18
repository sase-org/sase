"""Stable PNG snapshots for the Statistics view picker."""

from __future__ import annotations

import pytest
from rich.text import Text
from textual.widgets import Input, OptionList

from sase.ace.testing import AcePage
from sase.ace.tui.modals.statistics_view_picker_modal import StatisticsViewPickerModal
from tests.ace.tui.visual._ace_config_center_statistics_png_snapshot_shared import (
    patch_siblings,
)
from tests.ace.tui.visual._ace_png_snapshot_helpers import (
    patches,
    wait_for_startup,
    wait_for_visual_idle,
)
from tests.ace.tui.visual.png_diff import AcePngSnapshotFixture

pytestmark = pytest.mark.visual


async def test_statistics_view_picker_last_row_dark_png_snapshot(
    ace_png_visual: AcePngSnapshotFixture,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    patch_siblings(monkeypatch)

    async with AcePage(query='"visual"', patches=patches()) as page:
        await wait_for_startup(page)
        page.app.theme = "textual-dark"
        page.app.push_screen(
            StatisticsViewPickerModal(
                current_view="projects", previous_view="providers"
            )
        )
        await page.expect_modal("StatisticsViewPickerModal")
        await wait_for_visual_idle(page)

        option_list = page.app.screen.query_one(
            "#statistics-view-picker-list", OptionList
        )
        picker_input = page.app.screen.query_one(
            "#statistics-view-picker-filter", Input
        )
        assert picker_input.has_focus
        assert option_list.get_option_at_index(0).id == "last:providers"
        assert option_list.highlighted == 0

        ace_png_visual.assert_page_png(
            page,
            "statistics_view_picker_last_dark_120x40",
            title="ACE Statistics view picker — Last row",
        )


async def test_statistics_view_picker_filtered_pro_light_png_snapshot(
    ace_png_visual: AcePngSnapshotFixture,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    patch_siblings(monkeypatch)

    async with AcePage(
        query='"visual"',
        patches=patches(),
        size=(90, 30),
    ) as page:
        await wait_for_startup(page)
        page.app.theme = "textual-light"
        page.app.push_screen(
            StatisticsViewPickerModal(
                current_view="projects",
                previous_view="providers",
                initial_query="pro",
            )
        )
        await page.expect_modal("StatisticsViewPickerModal")
        await wait_for_visual_idle(page)

        option_list = page.app.screen.query_one(
            "#statistics-view-picker-list", OptionList
        )
        picker_input = page.app.screen.query_one(
            "#statistics-view-picker-filter", Input
        )
        assert picker_input.value == "pro"
        prompts = [option.prompt for option in option_list.options]
        assert all(isinstance(prompt, Text) for prompt in prompts)
        assert any(
            "#FFD700" in str(span.style)
            for prompt in prompts
            if isinstance(prompt, Text)
            for span in prompt.spans
        )
        assert any(
            "· project" in prompt.plain.lower()
            for prompt in prompts
            if isinstance(prompt, Text)
        )

        ace_png_visual.assert_page_png(
            page,
            "statistics_view_picker_filtered_pro_light_90x30",
            title="ACE Statistics view picker — filtered pro",
        )
