"""Statistics view history, telemetry, and session state across picker use and reopen."""

from __future__ import annotations

import pytest
from textual.widgets import Input, OptionList

from sase.ace.testing import AcePage
from sase.ace.tui.modals.config_center_modal import ConfigCenterModal
from sase.ace.tui.modals.config_center_session import StatisticsSessionState
from sase.ace.tui.modals.statistics_pane import StatisticsPane
from sase.ace.tui.modals.statistics_pane_data import StatisticsView
from sase.stats.ranges import StatsRange

from tests.ace.tui._statistics_pane_helpers import (
    open_statistics as _open_statistics,
    patch_center as _patch_center,
    wait_statistics_settled as _wait_statistics_settled,
)


async def test_browsing_picker_leaves_telemetry_and_load_count_unchanged(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[tuple[StatisticsView, StatsRange, str | None, str | None]] = []
    _patch_center(monkeypatch, calls)

    async with AcePage() as page:
        recorded_views: list[str] = []
        monkeypatch.setattr(
            page.app,
            "_footprint_record_stats_view",
            lambda view: recorded_views.append(str(view)),
            raising=False,
        )
        _, pane = await _open_statistics(page)
        await _wait_statistics_settled(page, pane)
        before_calls = len(calls)
        before_view = pane._view
        before_previous = pane._session_state.previous_view

        await page.press("0")
        await page.expect_modal("StatisticsViewPickerModal")
        # Browse: type, move, then cancel.
        await page.press("p", "r", "o")
        await page.pause()
        await page.press("down")
        await page.pause()
        await page.press("escape")
        await page.expect_modal("ConfigCenterModal")
        await page.pause()

        assert pane._view == before_view
        assert pane._session_state.previous_view == before_previous
        assert len(calls) == before_calls
        assert recorded_views == []
        # Scheduled background work is still armed.
        assert pane._refresh_timer is not None

        # Committing a real switch records exactly one view transition.
        await page.press("v")
        await page.expect_modal("StatisticsViewPickerModal")
        await page.press("4")
        await page.wait_for(lambda _state: pane._view == "providers")
        assert recorded_views == ["providers"]


async def test_reopen_through_app_action_preserves_navigation_and_resets_scope(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[tuple[StatisticsView, StatsRange, str | None, str | None]] = []
    _patch_center(monkeypatch, calls)

    async with AcePage() as page:
        page.app.action_open_statistics_panel()
        await page.expect_modal("ConfigCenterModal")
        modal = page.app.screen
        assert isinstance(modal, ConfigCenterModal)
        await page.wait_for(lambda _state: bool(modal.query("#statistics")))
        pane = modal.query_one("#statistics", StatisticsPane)
        await _wait_statistics_settled(page, pane)

        # Navigate and mutate non-navigation scope state.
        await page.press("v")
        await page.expect_modal("StatisticsViewPickerModal")
        await page.press("4")
        await page.wait_for(lambda _state: pane._view == "providers")

        await page.press("t")
        await page.press("p")
        await _wait_statistics_settled(page, pane)

        await page.press("0")
        await page.expect_modal("StatisticsViewPickerModal")
        await page.press("3")
        await page.wait_for(lambda _state: pane._view == "projects")
        await _wait_statistics_settled(page, pane)

        await page.press("g")
        await page.pause()
        assert pane._preset_key == "30d"
        assert pane._projects_group_by == "patch"
        assert pane._project_filter is not None

        # Browse picker and cancel to ensure query resets on reopen.
        await page.press("v")
        await page.expect_modal("StatisticsViewPickerModal")
        await page.press("l", "a", "t")
        await page.press("escape")
        await page.expect_modal("ConfigCenterModal")

        # Close Admin Center and reopen through the app action.
        await page.press("escape")
        await page.wait_for(
            lambda _state: not isinstance(page.app.screen, ConfigCenterModal)
        )

        page.app.action_open_statistics_panel()
        await page.expect_modal("ConfigCenterModal")
        reopened_modal = page.app.screen
        assert isinstance(reopened_modal, ConfigCenterModal)
        await page.wait_for(lambda _state: bool(reopened_modal.query("#statistics")))
        reopened_pane = reopened_modal.query_one("#statistics", StatisticsPane)
        await _wait_statistics_settled(page, reopened_pane)

        assert reopened_pane._view == "projects"
        assert reopened_pane._session_state.previous_view == "providers"
        assert reopened_pane._session_state.recent_views == (
            "projects",
            "providers",
            "overview",
        )
        assert reopened_pane._preset_key == "7d"
        assert reopened_pane._projects_group_by == "project"
        assert reopened_pane._project_filter is None

        # Opening picker starts with empty query and Last highlighted.
        await page.press("v")
        await page.expect_modal("StatisticsViewPickerModal")
        picker_input = page.app.screen.query_one(
            "#statistics-view-picker-filter", Input
        )
        picker_list = page.app.screen.query_one(
            "#statistics-view-picker-list", OptionList
        )
        assert picker_input.value == ""
        assert picker_list.highlighted == 0
        assert picker_list.get_option_at_index(0).id == "last:providers"

        await page.press("enter")
        await page.wait_for(lambda _state: reopened_pane._view == "providers")


def test_session_state_normalizes_and_bounds_recency() -> None:
    legacy_macros = "x" + "prompts"
    state = StatisticsSessionState(
        active_view="missing",
        previous_view="overview",
        recent_views=("providers", "missing", "providers", legacy_macros, "overview"),
    )
    normalized = state.normalized()
    assert normalized.active_view == "overview"
    assert normalized.previous_view is None
    assert normalized.recent_views == ("providers", "macros", "overview")
    # In-place normalization updates the instance directly.
    state.normalize()
    assert state.active_view == "overview"
    assert state.previous_view is None
    assert state.recent_views == ("providers", "macros", "overview")

    state = StatisticsSessionState()
    for target in ("runners", "projects", "providers", "activity"):
        state.record_transition(state.active_view, target)
    assert state.active_view == "activity"
    assert state.previous_view == "providers"
    assert state.recent_views == (
        "activity",
        "providers",
        "projects",
        "runners",
        "overview",
    )
    assert len(state.recent_views) <= 9
    assert len(set(state.recent_views)) == len(state.recent_views)
