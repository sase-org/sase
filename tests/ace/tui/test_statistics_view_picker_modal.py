"""Keyboard, rendering, and selection coverage for the Statistics picker modal."""

from __future__ import annotations

from dataclasses import replace
from typing import cast

from rich.text import Text
from textual.app import App, ComposeResult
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
        assert _plain(modal, "#statistics-view-picker-count") == "9 / 9"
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
        assert option_list.styles.max_height.value == 4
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
