"""Remapped, unbound, literal, and burst keys around the Statistics view picker."""

from __future__ import annotations

import pytest
from textual.widgets import Input, Static

from sase.ace.testing import AcePage
from sase.ace.tui.keymaps import load_keymap_registry
from sase.ace.tui.modals.config_center_modal import ConfigCenterModal
from sase.ace.tui.modals.statistics_pane_data import (
    StatisticsView,
    VIEW_LABELS,
)
from sase.stats.ranges import StatsRange

from tests.ace.tui._statistics_pane_helpers import (
    open_statistics as _open_statistics,
    patch_center as _patch_center,
)
from tests.ace.tui._terminal_input_helpers import press_terminal_sequence


async def test_range_input_keeps_opener_keys_as_text(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[tuple[StatisticsView, StatsRange, str | None, str | None]] = []
    _patch_center(monkeypatch, calls)

    async with AcePage() as page:
        _, pane = await _open_statistics(page)

        await page.press("c")
        custom_input = pane.query_one("#statistics-custom-range", Input)
        assert custom_input.has_focus
        for key, expected in (("0", "0"), ("v", "v"), ("apostrophe", "'")):
            await page.press(key)
            await page.pause()
            assert custom_input.has_focus
            assert expected in custom_input.value
        # Picker never opened from the editor.
        assert pane._picker_open is False


async def test_remapped_unbound_and_other_pane_keys(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[tuple[StatisticsView, StatsRange, str | None, str | None]] = []
    _patch_center(monkeypatch, calls)
    registry = load_keymap_registry({"keymaps": {"statistics": {"select_view": "f4"}}})

    async with AcePage() as page:
        page.app._keymap_registry = registry
        modal, pane = await _open_statistics(page)

        await page.press("f4")
        await page.expect_modal("StatisticsViewPickerModal")
        await page.press("2")
        await page.wait_for(lambda _state: pane._view == "runners")
        assert modal._active_tab == "statistics"
        assert VIEW_LABELS[pane._view] == "Runners"

    # Unbound opener never opens the picker.
    calls.clear()
    _patch_center(monkeypatch, calls)
    unbound = load_keymap_registry(
        {"keymaps": {"statistics": {"select_view": "unbound"}}}
    )
    async with AcePage() as page:
        page.app._keymap_registry = unbound
        _, pane = await _open_statistics(page)
        await page.press("v")
        await page.pause()
        # v is unbound now, so no picker and no view change.
        assert pane._view == "overview"


async def test_unbound_openers_letter_repeat_and_other_pane_isolation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[tuple[StatisticsView, StatsRange, str | None, str | None]] = []
    _patch_center(monkeypatch, calls)

    both_unbound = load_keymap_registry(
        {
            "keymaps": {
                "statistics": {
                    "select_view": "unbound",
                    "jump_to_entry": "unbound",
                }
            }
        }
    )
    assert both_unbound.statistics.select_view == "unbound"
    assert both_unbound.statistics.jump_to_entry == "unbound"

    async with AcePage() as page:
        page.app._keymap_registry = both_unbound
        _, pane = await _open_statistics(page)

        trigger = pane.query_one("#statistics-view-trigger", Static)
        hints = pane.query_one("#statistics-hints", Static).render().plain
        assert trigger.render().plain == "◆ Overview ▾"
        assert hints.startswith("[ / ] cycle")
        assert "  view" not in hints
        assert trigger.tooltip == "Cycle: [ / ]"

        await page.press("v", "0", "apostrophe")
        await page.pause()
        assert isinstance(page.app.screen, ConfigCenterModal)
        assert pane._view == "overview"

        # Button stays clickable with no key bound.
        await page.click("#statistics-view-trigger")
        await page.expect_modal("StatisticsViewPickerModal")
        await page.press("escape")
        await page.expect_modal("ConfigCenterModal")

    # Remapped letter jump_to_entry opens the picker but stays literal inside it.
    calls.clear()
    _patch_center(monkeypatch, calls)
    letter_jump = load_keymap_registry(
        {"keymaps": {"statistics": {"jump_to_entry": "z"}}}
    )
    async with AcePage() as page:
        page.app._keymap_registry = letter_jump
        modal, pane = await _open_statistics(page)
        pane._set_view("providers")
        await page.pause()

        await page.press("z")
        await page.expect_modal("StatisticsViewPickerModal")
        await page.press("z")
        await page.pause()
        assert page.app.screen.__class__.__name__ == "StatisticsViewPickerModal"
        picker_input = page.app.screen.query_one(
            "#statistics-view-picker-filter", Input
        )
        assert picker_input.value == "z"
        await page.press("escape")
        await page.expect_modal("ConfigCenterModal")

        # Keys on other Admin Center tabs do not open Statistics picker or range input.
        await page.press("5")
        await page.wait_for(lambda _state: modal._active_tab == "projects")
        await page.press("v")
        await page.pause()
        assert isinstance(page.app.screen, ConfigCenterModal)
        assert pane._view == "providers"


async def test_burst_sequences_mount_picker_and_guard_custom_range(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[tuple[StatisticsView, StatsRange, str | None, str | None]] = []
    _patch_center(monkeypatch, calls)

    async with AcePage() as page:
        modal, pane = await _open_statistics(page)

        # 04 must hit the picker and stay on Statistics rather than opening Procs (4).
        await press_terminal_sequence(page._pilot, "04")
        await page.wait_for(lambda _state: pane._view == "providers")
        assert modal._active_tab == "statistics"

        # 0402 from Overview settles Providers as previous and ends on Runners.
        pane._set_view("overview")
        await page.pause()
        await press_terminal_sequence(page._pilot, "0402")
        await page.wait_for(lambda _state: pane._view == "runners")
        assert modal._active_tab == "statistics"
        assert pane._session_state.previous_view == "providers"
        assert pane._session_state.recent_views[:2] == ("runners", "providers")

        # Once the picker is open, the same digits remain searchable text.
        await press_terminal_sequence(page._pilot, "0p4")
        picker_input = page.app.screen.query_one(
            "#statistics-view-picker-filter", Input
        )
        assert picker_input.value == "p4"
        assert pane._view == "runners"
        assert modal._active_tab == "statistics"
        await page.press("escape")
        await page.wait_for(lambda _state: pane.has_focus)

        # The other opener also accepts a metric search before Enter commits it.
        await press_terminal_sequence(page._pilot, "vp95")
        picker_input = page.app.screen.query_one(
            "#statistics-view-picker-filter", Input
        )
        assert picker_input.value == "p95"
        await page.press("enter")
        await page.wait_for(lambda _state: pane._view == "perf")
        assert modal._active_tab == "statistics"
        assert pane._session_state.previous_view == "runners"

        # c0' and c0v' keep openers literal inside the inline custom-range editor.
        await press_terminal_sequence(page._pilot, "c0'")
        custom_input = pane.query_one("#statistics-custom-range", Input)
        assert custom_input.has_focus
        assert custom_input.value == "0'"
        assert pane._picker_open is False

        await page.press("escape")
        await page.wait_for(lambda _state: pane.has_focus)
        await press_terminal_sequence(page._pilot, "c0v'")
        assert custom_input.has_focus
        assert custom_input.value == "0v'"
        assert pane._picker_open is False
