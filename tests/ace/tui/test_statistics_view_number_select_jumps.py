"""Opener, digit, Enter, and click navigation through the Statistics view picker."""

from __future__ import annotations

import pytest

from sase.ace.testing import AcePage
from sase.ace.tui.modals.statistics_pane_data import StatisticsView
from sase.stats.ranges import StatsRange

from tests.ace.tui._statistics_pane_helpers import (
    open_statistics as _open_statistics,
    patch_center as _patch_center,
    wait_statistics_settled as _wait_statistics_settled,
)


async def test_openers_open_picker_and_digits_jump(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[tuple[StatisticsView, StatsRange, str | None, str | None]] = []
    _patch_center(monkeypatch, calls)

    async with AcePage() as page:
        modal, pane = await _open_statistics(page)

        for opener, digit, target in (
            ("v", "4", "providers"),
            ("0", "2", "runners"),
            ("apostrophe", "3", "projects"),
        ):
            await page.press(opener)
            await page.expect_modal("StatisticsViewPickerModal")
            await page.press(digit)
            await page.wait_for(lambda _state, t=target: pane._view == t)
            assert modal._active_tab == "statistics"

        assert pane._session_state.previous_view is not None


async def test_zero_four_and_v_four_jump_immediately(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[tuple[StatisticsView, StatsRange, str | None, str | None]] = []
    _patch_center(monkeypatch, calls)

    async with AcePage() as page:
        _, pane = await _open_statistics(page)

        await page.press("0")
        await page.expect_modal("StatisticsViewPickerModal")
        await page.press("4")
        await page.wait_for(lambda _state: pane._view == "providers")

        pane._set_view("overview")
        await page.pause()
        await page.press("v")
        await page.expect_modal("StatisticsViewPickerModal")
        await page.press("4")
        await page.wait_for(lambda _state: pane._view == "providers")

        pane._set_view("overview")
        await page.pause()
        await page.press("apostrophe")
        await page.expect_modal("StatisticsViewPickerModal")
        await page.press("4")
        await page.wait_for(lambda _state: pane._view == "providers")


async def test_unassigned_zero_keeps_picker_open_and_double_zero_prefix(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[tuple[StatisticsView, StatsRange, str | None, str | None]] = []
    _patch_center(monkeypatch, calls)

    async with AcePage() as page:
        _, pane = await _open_statistics(page)

        await page.press("0")
        await page.expect_modal("StatisticsViewPickerModal")
        await page.press("0")
        await page.pause()
        # Still open, still overview, empty query.
        assert pane._view == "overview"
        await page.expect_modal("StatisticsViewPickerModal")

        await page.press("0")
        await page.pause()
        await page.expect_modal("StatisticsViewPickerModal")
        await page.press("2")
        await page.wait_for(lambda _state: pane._view == "runners")


async def test_bare_digit_keeps_switching_admin_center_tabs(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[tuple[StatisticsView, StatsRange, str | None, str | None]] = []
    _patch_center(monkeypatch, calls)

    async with AcePage() as page:
        modal, pane = await _open_statistics(page)

        await page.press("5")
        await page.wait_for(lambda _state: modal._active_tab == "projects")

        assert pane._view == "overview"


async def test_cancel_leaves_view_history_and_load_count_unchanged(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[tuple[StatisticsView, StatsRange, str | None, str | None]] = []
    _patch_center(monkeypatch, calls)

    async with AcePage() as page:
        modal, pane = await _open_statistics(page)
        before_calls = len(calls)
        before_previous = pane._session_state.previous_view
        before_recent = tuple(pane._session_state.recent_views)

        await page.press("0")
        await page.expect_modal("StatisticsViewPickerModal")
        await page.press("escape")
        await page.expect_modal("ConfigCenterModal")
        await page.pause()

        assert pane._view == "overview"
        assert modal._active_tab == "statistics"
        assert pane._session_state.previous_view == before_previous
        assert tuple(pane._session_state.recent_views) == before_recent
        assert len(calls) == before_calls

        # Typing filters, then cancelling, also leaves everything unchanged.
        await page.press("0")
        await page.expect_modal("StatisticsViewPickerModal")
        await page.press("q")
        await page.pause()
        await page.expect_modal("StatisticsViewPickerModal")
        await page.press("escape")
        await page.expect_modal("ConfigCenterModal")
        await page.pause()

        assert pane._view == "overview"
        assert len(calls) == before_calls


async def test_enter_selects_highlighted_last_or_current(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[tuple[StatisticsView, StatsRange, str | None, str | None]] = []
    _patch_center(monkeypatch, calls)

    async with AcePage() as page:
        _, pane = await _open_statistics(page)

        # First open: no history, Enter keeps the current view.
        await page.press("v")
        await page.expect_modal("StatisticsViewPickerModal")
        await page.press("enter")
        await page.expect_modal("ConfigCenterModal")
        await page.pause()
        assert pane._view == "overview"

        # Build history, then Enter should return to Last.
        pane._set_view("providers")
        await page.pause()
        assert pane._session_state.previous_view == "overview"
        await page.press("0")
        await page.expect_modal("StatisticsViewPickerModal")
        await page.press("enter")
        await page.wait_for(lambda _state: pane._view == "overview")

        # v Enter with history also returns to Last.
        pane._set_view("providers")
        await page.pause()
        await page.press("v")
        await page.expect_modal("StatisticsViewPickerModal")
        await page.press("enter")
        await page.wait_for(lambda _state: pane._view == "overview")


async def test_repeat_jump_returns_to_previous_or_cancels(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[tuple[StatisticsView, StatsRange, str | None, str | None]] = []
    _patch_center(monkeypatch, calls)

    async with AcePage() as page:
        _, pane = await _open_statistics(page)

        # No history: '' opens then cancels.
        await page.press("apostrophe")
        await page.expect_modal("StatisticsViewPickerModal")
        await page.press("apostrophe")
        await page.expect_modal("ConfigCenterModal")
        await page.pause()
        assert pane._view == "overview"

        # With history: '' returns to previous.
        pane._set_view("providers")
        await page.pause()
        await page.press("apostrophe")
        await page.expect_modal("StatisticsViewPickerModal")
        await page.press("apostrophe")
        await page.wait_for(lambda _state: pane._view == "overview")


async def test_cycling_tile_and_pager_clicks_share_selection_path(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[tuple[StatisticsView, StatsRange, str | None, str | None]] = []
    _patch_center(monkeypatch, calls)

    async with AcePage() as page:
        _, pane = await _open_statistics(page)

        await page.press("right_square_bracket")
        await page.wait_for(lambda _state: pane._view == "runners")
        await page.press("left_square_bracket")
        await page.wait_for(lambda _state: pane._view == "overview")

        await page.click("#statistics-tile-0")
        await page.wait_for(lambda _state: pane._view == "projects")
        await _wait_statistics_settled(page, pane)

        await page.click("#statistics-view-prev")
        await page.wait_for(lambda _state: pane._view == "runners")
        await page.click("#statistics-view-next")
        await page.wait_for(lambda _state: pane._view == "projects")

        await page.click("#statistics-view-trigger")
        await page.expect_modal("StatisticsViewPickerModal")
        await page.press("escape")
        await page.expect_modal("ConfigCenterModal")

        await page.click("#statistics-view-count")
        await page.expect_modal("StatisticsViewPickerModal")
        await page.press("escape")
        await page.expect_modal("ConfigCenterModal")
