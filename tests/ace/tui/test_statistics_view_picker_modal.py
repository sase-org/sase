"""Keyboard, rendering, and selection coverage for the Statistics picker modal."""

from __future__ import annotations

from dataclasses import replace
from typing import cast

from rich.text import Text
from textual.app import App, ComposeResult
from textual.containers import Container, Horizontal
from textual.events import Paste
from textual.widgets import Input, OptionList, Static

from sase.ace.testing import AcePage
from sase.ace.tui.modals import (
    StatisticsViewPickerModal as LazyStatisticsViewPickerModal,
)
from sase.ace.tui.modals.statistics_view_picker_modal import StatisticsViewPickerModal
from sase.stats.registry import STATISTICS_VIEW_SPECS, StatisticsView


def test_modal_has_a_public_lazy_export() -> None:
    assert LazyStatisticsViewPickerModal is StatisticsViewPickerModal


async def test_modal_styles_load_in_the_ace_application() -> None:
    async with AcePage() as page:
        page.app.push_screen(StatisticsViewPickerModal())
        await page.expect_modal("StatisticsViewPickerModal")
        assert _plain(
            cast(StatisticsViewPickerModal, page.app.screen),
            "#statistics-view-picker-legend",
        )


class _ModalHost(App[None]):
    ENABLE_COMMAND_PALETTE = False

    def __init__(self, modal: StatisticsViewPickerModal) -> None:
        super().__init__()
        self.modal = modal
        self.result: list[str | None] = []

    def compose(self) -> ComposeResult:
        yield from ()

    def on_mount(self) -> None:
        self.push_screen(self.modal, self._save_result)

    def _save_result(self, result: object) -> None:
        self.result.append(result if isinstance(result, str) else None)


def _plain(modal: StatisticsViewPickerModal, selector: str) -> str:
    content = modal.query_one(selector, Static).content
    return content.plain if isinstance(content, Text) else str(content)


async def test_empty_picker_pins_last_and_starts_with_input_focus() -> None:
    modal = StatisticsViewPickerModal(
        current_view="providers",
        previous_view="perf",
    )
    host = _ModalHost(modal)

    async with host.run_test(size=(120, 40)) as pilot:
        picker_input = modal.query_one("#statistics-view-picker-filter", Input)
        option_list = modal.query_one("#statistics-view-picker-list", OptionList)
        assert picker_input.has_focus
        assert _plain(modal, "#statistics-view-picker-title") == "✦ Statistics Views ✦"
        assert _plain(modal, "#statistics-view-picker-count") == "10 / 10"
        assert option_list.get_option_at_index(0).id == "last:perf"
        assert option_list.get_option_at_index(1).disabled
        assert option_list.highlighted == 0
        assert option_list.get_option_at_index(2).id == "view:overview"
        assert "1" in str(option_list.get_option_at_index(2).prompt)
        assert "●" in str(option_list.get_option_at_index(5).prompt)

        await pilot.press("down")
        assert option_list.highlighted == 2
        assert picker_input.has_focus


async def test_filter_ranks_aliases_and_keeps_manual_movement() -> None:
    modal = StatisticsViewPickerModal(current_view="projects")
    host = _ModalHost(modal)

    async with host.run_test(size=(120, 40)) as pilot:
        picker_input = modal.query_one("#statistics-view-picker-filter", Input)
        option_list = modal.query_one("#statistics-view-picker-list", OptionList)
        await pilot.press("p", "r", "o")
        assert picker_input.value == "pro"
        assert option_list.get_option_at_index(0).id == "view:providers"
        assert option_list.get_option_at_index(1).id == "view:projects"
        assert option_list.highlighted == 0
        assert all("last:" not in (option.id or "") for option in option_list.options)
        assert all("3 " not in str(option.prompt) for option in option_list.options)

        first = option_list.get_option_at_index(0).prompt
        assert isinstance(first, Text)
        assert any("#FFD700" in str(span.style) for span in first.spans)

        await pilot.press("down")
        assert (
            option_list.get_option_at_index(option_list.highlighted or 0).id
            == "view:projects"
        )
        await pilot.press("enter")
        await pilot.pause()

    assert host.result == ["projects"]


async def test_mixed_query_incremental_typing_shows_runs_and_alias_and_commits() -> (
    None
):
    modal = StatisticsViewPickerModal()
    host = _ModalHost(modal)

    async with host.run_test(size=(120, 40)) as pilot:
        picker_input = modal.query_one("#statistics-view-picker-filter", Input)
        option_list = modal.query_one("#statistics-view-picker-list", OptionList)
        for char in "pj code":
            await pilot.press(char)
        await pilot.pause()

        assert picker_input.value == "pj code"
        assert option_list.option_count == 1
        assert option_list.get_option_at_index(0).id == "view:projects"
        prompt = option_list.get_option_at_index(0).prompt
        assert isinstance(prompt, Text)
        assert "Projects" in prompt.plain
        assert "· code" in prompt.plain
        assert any("#FFD700" in str(span.style) for span in prompt.spans)

        await pilot.press("enter")
        await pilot.pause()

    assert host.result == ["projects"]


async def test_sole_match_requires_enter_and_mouse_click_accepts() -> None:
    modal = StatisticsViewPickerModal()
    host = _ModalHost(modal)

    async with host.run_test(size=(120, 40)) as pilot:
        picker_input = modal.query_one("#statistics-view-picker-filter", Input)
        option_list = modal.query_one("#statistics-view-picker-list", OptionList)
        await pilot.press("l", "a", "t", "e", "n", "c", "y")
        assert option_list.option_count == 1
        assert option_list.highlighted == 0
        assert host.result == []
        await pilot.click(option_list, offset=(10, 1))
        await pilot.pause()
        assert picker_input.value == "latency"

    assert host.result == ["perf"]


async def test_empty_input_digit_jumps_but_zero_and_pasted_digits_stay_literal() -> (
    None
):
    modal = StatisticsViewPickerModal()
    host = _ModalHost(modal)

    async with host.run_test(size=(120, 40)) as pilot:
        picker_input = modal.query_one("#statistics-view-picker-filter", Input)
        await pilot.press("0")
        assert picker_input.value == ""
        assert host.result == []

        await pilot.press("p", "9", "5")
        assert picker_input.value == "p95"
        assert host.result == []

    modal = StatisticsViewPickerModal()
    host = _ModalHost(modal)
    async with host.run_test(size=(120, 40)) as pilot:
        picker_input = modal.query_one("#statistics-view-picker-filter", Input)
        picker_input.post_message(Paste("04"))
        await pilot.pause()
        assert picker_input.value == "04"
        assert host.result == []

    modal = StatisticsViewPickerModal()
    host = _ModalHost(modal)
    async with host.run_test(size=(120, 40)) as pilot:
        await pilot.press("4")
        await pilot.pause()
    assert host.result == ["providers"]


async def test_repeat_punctuation_returns_to_last_or_cancels_without_history() -> None:
    modal = StatisticsViewPickerModal(
        current_view="projects", previous_view="providers"
    )
    host = _ModalHost(modal)
    async with host.run_test(size=(120, 40)) as pilot:
        await pilot.press("'")
        await pilot.pause()
    assert host.result == ["providers"]

    modal = StatisticsViewPickerModal(current_view="projects")
    host = _ModalHost(modal)
    async with host.run_test(size=(120, 40)) as pilot:
        await pilot.press("'")
        await pilot.pause()
    assert host.result == [None]

    modal = StatisticsViewPickerModal(current_view="projects", repeat_key="j")
    host = _ModalHost(modal)
    async with host.run_test(size=(120, 40)) as pilot:
        picker_input = modal.query_one("#statistics-view-picker-filter", Input)
        await pilot.press("j")
        assert picker_input.value == "j"
        assert host.result == []
        await pilot.press("escape")
        await pilot.pause()
    assert host.result == [None]


async def test_no_matches_has_no_selection_and_enter_is_inert() -> None:
    modal = StatisticsViewPickerModal()
    host = _ModalHost(modal)

    async with host.run_test(size=(120, 40)) as pilot:
        picker_input = modal.query_one("#statistics-view-picker-filter", Input)
        option_list = modal.query_one("#statistics-view-picker-list", OptionList)
        await pilot.press("<", "b", "a", "d", ">")
        assert picker_input.value == "<bad>"
        assert option_list.highlighted is None
        assert option_list.get_option_at_index(0).disabled
        empty_prompt = option_list.get_option_at_index(0).prompt
        assert isinstance(empty_prompt, Text)
        assert (
            empty_prompt.plain == "No matches for <bad> · Backspace edit · Esc cancel"
        )
        await pilot.press("enter")
        assert host.result == []
        await pilot.press("escape")
        await pilot.pause()

    assert host.result == [None]


async def test_queued_filter_edits_precede_movement_and_acceptance() -> None:
    modal = StatisticsViewPickerModal(current_view="projects")
    host = _ModalHost(modal)

    async with host.run_test(size=(120, 40)) as pilot:
        picker_input = modal.query_one("#statistics-view-picker-filter", Input)
        await pilot.press("p", "r", "o", "down", "enter")
        await pilot.pause()
        assert picker_input.value == "pro"
        assert host.result == ["projects"]


async def test_all_movement_keys_stay_local_and_printable_vim_keys_filter() -> None:
    modal = StatisticsViewPickerModal()
    host = _ModalHost(modal)

    async with host.run_test(size=(120, 40)) as pilot:
        picker_input = modal.query_one("#statistics-view-picker-filter", Input)
        option_list = modal.query_one("#statistics-view-picker-list", OptionList)
        await pilot.press("down")
        assert (
            option_list.get_option_at_index(option_list.highlighted or 0).id
            == "view:runners"
        )
        await pilot.press("ctrl+n")
        assert (
            option_list.get_option_at_index(option_list.highlighted or 0).id
            == "view:projects"
        )
        await pilot.press("tab")
        assert (
            option_list.get_option_at_index(option_list.highlighted or 0).id
            == "view:providers"
        )
        await pilot.press("ctrl+p")
        assert (
            option_list.get_option_at_index(option_list.highlighted or 0).id
            == "view:projects"
        )
        await pilot.press("shift+tab")
        assert (
            option_list.get_option_at_index(option_list.highlighted or 0).id
            == "view:runners"
        )
        await pilot.press("up")
        assert (
            option_list.get_option_at_index(option_list.highlighted or 0).id
            == "view:overview"
        )
        assert picker_input.has_focus

        await pilot.press("j", "k", "q", "/")
        assert picker_input.value == "jkq/"
        await pilot.press("backspace", "backspace", "backspace", "backspace")
        assert picker_input.value == ""
        await pilot.press("4")
        await pilot.pause()
        assert host.result == ["providers"]


async def test_stale_changed_message_does_not_reset_manual_highlight() -> None:
    modal = StatisticsViewPickerModal(current_view="projects")
    host = _ModalHost(modal)

    async with host.run_test(size=(120, 40)) as pilot:
        picker_input = modal.query_one("#statistics-view-picker-filter", Input)
        option_list = modal.query_one("#statistics-view-picker-list", OptionList)
        picker_input.value = "pro"
        await pilot.pause()
        await pilot.press("down")
        assert (
            option_list.get_option_at_index(option_list.highlighted or 0).id
            == "view:projects"
        )
        modal.on_input_changed(Input.Changed(picker_input, "p"))
        assert (
            option_list.get_option_at_index(option_list.highlighted or 0).id
            == "view:projects"
        )


async def test_tall_catalog_scrolls_and_compacts_on_small_terminals() -> None:
    catalog = tuple(
        replace(
            STATISTICS_VIEW_SPECS[index % len(STATISTICS_VIEW_SPECS)],
            id=cast(StatisticsView, f"synthetic_{index}"),
            label=f"Synthetic View {index}",
            glyph=str(index % 10),
            keywords=(f"needle_{index}",),
        )
        for index in range(12)
    )
    modal = StatisticsViewPickerModal(catalog=catalog)
    host = _ModalHost(modal)

    async with host.run_test(size=(70, 17)) as pilot:
        option_list = modal.query_one("#statistics-view-picker-list", OptionList)
        assert option_list.option_count == 12
        assert modal._show_descriptions is False
        assert option_list.styles.max_height.value == 8
        assert "Type" in _plain(modal, "#statistics-view-picker-legend")
        await pilot.press(*("down",) * 10)
        assert modal._selected_option_id == "view:synthetic_10"
        assert option_list.scroll_y > 0


async def test_backdrop_click_and_repeated_cancel_dismiss_once() -> None:
    modal = StatisticsViewPickerModal()
    host = _ModalHost(modal)

    async with host.run_test(size=(120, 40)) as pilot:
        await pilot.click(modal, offset=(0, 0))
        await pilot.pause()
        assert host.result == [None]
        modal.action_cancel()

    assert host.result == [None]


async def test_stale_option_click_and_duplicate_dismissal_are_ignored() -> None:
    modal = StatisticsViewPickerModal()
    host = _ModalHost(modal)

    async with host.run_test(size=(120, 40)) as pilot:
        option_list = modal.query_one("#statistics-view-picker-list", OptionList)
        stale_option = option_list.get_option_at_index(0)
        picker_input = modal.query_one("#statistics-view-picker-filter", Input)
        picker_input.value = "latency"
        await pilot.pause()
        modal._accept_option(stale_option)
        assert host.result == []

        await pilot.press("enter", "enter")
        await pilot.pause()
        assert host.result == ["perf"]


async def test_burst_backspace_paste_navigation_and_click_enter_in_modal() -> None:
    modal = StatisticsViewPickerModal(
        current_view="overview", previous_view="providers"
    )
    host = _ModalHost(modal)
    async with host.run_test(size=(120, 40)) as pilot:
        await pilot.press("p", "backspace", "4")
        await pilot.pause()
    assert host.result == ["providers"]

    modal = StatisticsViewPickerModal(
        current_view="overview", previous_view="providers"
    )
    host = _ModalHost(modal)
    async with host.run_test(size=(120, 40)) as pilot:
        await pilot.press("p", "backspace", "'")
        await pilot.pause()
    assert host.result == ["providers"]

    modal = StatisticsViewPickerModal()
    host = _ModalHost(modal)
    async with host.run_test(size=(120, 40)) as pilot:
        picker_input = modal.query_one("#statistics-view-picker-filter", Input)
        picker_input.post_message(Paste("04"))
        await pilot.press("backspace", "backspace", "2")
        await pilot.pause()
    assert host.result == ["runners"]

    modal = StatisticsViewPickerModal()
    host = _ModalHost(modal)
    async with host.run_test(size=(120, 40)) as pilot:
        option_list = modal.query_one("#statistics-view-picker-list", OptionList)
        await pilot.click(option_list, offset=(10, 2))
        await pilot.press("enter")
        await pilot.pause()
    assert len(host.result) == 1


def _relative_luminance(rgb: tuple[int, int, int]) -> float:
    channels = []
    for value in rgb:
        srgb = value / 255.0
        channels.append(
            srgb / 12.92 if srgb <= 0.03928 else ((srgb + 0.055) / 1.055) ** 2.4
        )
    return 0.2126 * channels[0] + 0.7152 * channels[1] + 0.0722 * channels[2]


def _contrast_ratio(rgb1: tuple[int, int, int], rgb2: tuple[int, int, int]) -> float:
    l1 = _relative_luminance(rgb1)
    l2 = _relative_luminance(rgb2)
    lighter, darker = max(l1, l2), min(l1, l2)
    return (lighter + 0.05) / (darker + 0.05)


async def test_picker_selection_marker_filtering_contrast_and_layout_in_ace() -> None:
    # Fresh mount at a tight terminal size plus responsive resizes across every
    # height/width tier and the 72-cell container breakpoint (max-width: 92%).
    sizes = ((70, 17), (72, 18), (80, 19), (90, 24), (90, 30), (120, 40))
    async with AcePage(size=sizes[0]) as page:
        modal = StatisticsViewPickerModal(
            current_view="projects",
            previous_view="providers",
        )
        page.app.push_screen(modal)
        await page.expect_modal("StatisticsViewPickerModal")
        container = modal.query_one("#statistics-view-picker-container", Container)
        title = modal.query_one("#statistics-view-picker-title", Static)
        query_row = modal.query_one("#statistics-view-picker-query-row", Horizontal)
        option_list = modal.query_one("#statistics-view-picker-list", OptionList)
        legend = modal.query_one("#statistics-view-picker-legend", Static)

        for width, height in sizes:
            if page.app.size != (width, height):
                await page._pilot.resize_terminal(width, height)
                await page._pilot.pause()

            assert container.region.y >= 0
            assert container.region.bottom <= height
            assert container.region.x >= 0
            assert container.region.right <= width
            content = container.content_region
            for child in (title, query_row, option_list, legend):
                assert child.region.x >= content.x
                assert child.region.right <= content.right
                assert child.region.y >= content.y
                assert child.region.bottom <= content.bottom
            assert query_row.region.bottom <= option_list.region.y
            assert option_list.region.bottom <= legend.region.y

            legend_text = legend.render().plain
            assert legend_text.endswith("Esc cancel")
            assert "1–9 jump" in legend_text

            if height <= 24:
                await page._pilot.press(*("down",) * 10)
                await page._pilot.pause()
                assert option_list.scroll_y > 0
                assert (
                    modal._selected_option_id == f"view:{STATISTICS_VIEW_SPECS[-1].id}"
                )
                await page._pilot.press(*("up",) * 10)
                await page._pilot.pause()

        # Check the 72-cell container width breakpoint (max-width: 92%).
        for width, expect_descriptions in ((78, False), (79, True)):
            await page._pilot.resize_terminal(width, 25)
            await page._pilot.pause()
            assert modal._show_descriptions is expect_descriptions
            overview_entry = modal._results.entries[2]
            assert overview_entry.description
            overview_prompt = option_list.get_option_at_index(2).prompt
            assert isinstance(overview_prompt, Text)
            if expect_descriptions:
                assert container.region.width == 72
                assert overview_entry.description in overview_prompt.plain
            else:
                assert container.region.width < 72
                assert overview_entry.description not in overview_prompt.plain

    # Selection leading marker movement, shortcut gutter + jump hint suppression
    # while filtering, mouse acceptance, and resize state preservation.
    async with AcePage(size=(90, 24)) as page:
        outcomes: list[object] = []
        modal = StatisticsViewPickerModal(
            current_view="projects",
            previous_view="providers",
        )
        page.app.push_screen(modal, outcomes.append)
        await page.expect_modal("StatisticsViewPickerModal")
        option_list = modal.query_one("#statistics-view-picker-list", OptionList)
        picker_input = modal.query_one("#statistics-view-picker-filter", Input)
        legend = modal.query_one("#statistics-view-picker-legend", Static)

        last_prompt = option_list.get_option_at_index(0).prompt
        overview_prompt = option_list.get_option_at_index(2).prompt
        assert isinstance(last_prompt, Text) and last_prompt.plain.startswith("▌ ↩ ")
        assert isinstance(overview_prompt, Text) and overview_prompt.plain.startswith(
            "  1 "
        )

        await page._pilot.press("down")
        last_prompt = option_list.get_option_at_index(0).prompt
        overview_prompt = option_list.get_option_at_index(2).prompt
        assert isinstance(last_prompt, Text) and last_prompt.plain.startswith("  ↩ ")
        assert isinstance(overview_prompt, Text) and overview_prompt.plain.startswith(
            "▌ 1 "
        )

        await page._pilot.press("p", "r", "o")
        assert picker_input.value == "pro"
        assert "jump" not in legend.render().plain
        assert legend.render().plain.endswith("Esc cancel")
        filtered_0 = option_list.get_option_at_index(0).prompt
        filtered_1 = option_list.get_option_at_index(1).prompt
        assert isinstance(filtered_0, Text) and filtered_0.plain.startswith(
            "▌ ◈ Providers"
        )
        assert isinstance(filtered_1, Text) and filtered_1.plain.startswith(
            "  ◫ Projects"
        )

        await page._pilot.press("down")
        assert modal._selected_option_id == "view:projects"
        await page._pilot.resize_terminal(76, 18)
        await page._pilot.pause()
        assert picker_input.value == "pro"
        assert modal._selected_option_id == "view:projects"
        assert "jump" not in legend.render().plain
        container = modal.query_one("#statistics-view-picker-container", Container)
        assert legend.region.bottom <= container.content_region.bottom
        resized_1 = option_list.get_option_at_index(1).prompt
        assert isinstance(resized_1, Text) and resized_1.plain.startswith(
            "▌ ◫ Projects"
        )

        await page._pilot.resize_terminal(100, 30)
        await page._pilot.pause()
        assert modal._show_descriptions is True
        assert picker_input.value == "pro"
        assert modal._selected_option_id == "view:projects"

        await page._pilot.press("backspace", "backspace", "backspace")
        assert picker_input.value == ""
        assert "1–9 jump" in legend.render().plain

        # Mouse click directly accepts the clicked row inside ACE.
        await page._pilot.click(option_list, offset=(10, 3))
        await page._pilot.pause()
        assert outcomes == ["overview"]

    # Highlighted row background adapts across dark and light themes with high contrast.
    for theme, expect_light_bg in (("textual-dark", False), ("textual-light", True)):
        async with AcePage(size=(90, 24)) as page:
            page.app.theme = theme
            modal = StatisticsViewPickerModal(
                current_view="projects",
                previous_view="providers",
            )
            page.app.push_screen(modal)
            await page.expect_modal("StatisticsViewPickerModal")
            option_list = modal.query_one("#statistics-view-picker-list", OptionList)
            hl_style = option_list.get_component_rich_style(
                "option-list--option-highlighted"
            )
            assert hl_style.color is not None and hl_style.bgcolor is not None
            fg = hl_style.color.get_truecolor()
            bg = hl_style.bgcolor.get_truecolor()
            bg_rgb = (bg.red, bg.green, bg.blue)
            fg_rgb = (fg.red, fg.green, fg.blue)
            assert _contrast_ratio(fg_rgb, bg_rgb) >= 7.0
            if expect_light_bg:
                assert _relative_luminance(bg_rgb) > 0.5
            else:
                assert _relative_luminance(bg_rgb) < 0.2
