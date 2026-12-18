"""Burst input, navigation, and isolation tests for the Statistics view picker."""

from __future__ import annotations

from typing import Any

import pytest
from textual import events
from textual.widgets import Input, OptionList

import sase.ace.tui.modals.statistics_pane_footprint as statistics_footprint_module
from sase.ace.testing import AcePage
from sase.ace.tui.modals.config_center_modal import ConfigCenterModal
from sase.ace.tui.modals.statistics_pane_data import StatisticsView
from sase.ace.tui.modals.statistics_view_picker_modal import StatisticsViewPickerModal
from sase.stats.ranges import StatsRange
from sase.tmux_driver import PasteSafeXTermParser

from tests.ace.tui._statistics_pane_helpers import (
    open_statistics as _open_statistics,
    patch_center as _patch_center,
    wait_statistics_settled as _wait_statistics_settled,
)


async def _drain_burst(pilot: Any) -> None:
    await pilot.pause(0)
    await pilot.pause(0)
    await pilot.pause(0)


async def _send_terminal_burst(pilot: Any, sequence: str) -> None:
    driver = pilot.app._driver
    assert driver is not None
    messages = list(PasteSafeXTermParser().feed(sequence))
    assert messages
    for message in messages:
        message.set_sender(pilot.app)
        driver.send_message(message)
    await _drain_burst(pilot)


async def _send_key_burst(pilot: Any, *keys: tuple[str, str | None]) -> None:
    driver = pilot.app._driver
    assert driver is not None
    for key, char in keys:
        msg = events.Key(key, char)
        msg.set_sender(pilot.app)
        driver.send_message(msg)
    await _drain_burst(pilot)


async def _send_escape(pilot: Any) -> None:
    await _send_key_burst(pilot, ("escape", "\x1b"))


async def test_burst_edits_backspace_repeats_navigation_and_isolation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[tuple[StatisticsView, StatsRange, str | None, str | None]] = []
    _patch_center(monkeypatch, calls)

    monkeypatch.setattr(
        statistics_footprint_module,
        "fetch_footprint_card",
        lambda _target, **_kwargs: {"ok": True},
    )

    async with AcePage() as page:
        recorded_views: list[str] = []
        monkeypatch.setattr(
            page.app,
            "_footprint_record_stats_view",
            lambda view: recorded_views.append(str(view)),
            raising=False,
        )
        dismissals: list[object] = []
        orig_dismiss_once = StatisticsViewPickerModal._dismiss_once

        def track_dismiss(
            self: StatisticsViewPickerModal, result: StatisticsView | None
        ) -> None:
            dismissals.append(result)
            orig_dismiss_once(self, result)

        monkeypatch.setattr(StatisticsViewPickerModal, "_dismiss_once", track_dismiss)

        modal, pane = await _open_statistics(page)
        initial_app_tab = page.app.current_tab

        # vp\x7f4 and 0p\x7f4 must clear the filter via Backspace then jump to Providers.
        for seq in ("vp\x7f4", "0p\x7f4"):
            pane._set_view("overview")
            await page._pilot.pause(0)
            recorded_views.clear()
            dismissals.clear()
            await _send_terminal_burst(page._pilot, seq)
            await page.wait_for(lambda _state: pane._view == "providers")
            assert modal._active_tab == "statistics"
            assert page.app.current_tab == initial_app_tab
            assert dismissals == ["providers"]
            assert recorded_views == ["providers"]

        # Backspace followed by repeat punctuation returns to Last when history exists,
        # and cancels when there is no history.
        pane._set_view("overview")
        await page._pilot.pause(0)
        recorded_views.clear()
        dismissals.clear()
        assert pane._session_state.previous_view == "providers"
        await _send_terminal_burst(page._pilot, "vp\x7f'")
        await page.wait_for(lambda _state: pane._view == "providers")
        assert modal._active_tab == "statistics"
        assert page.app.current_tab == initial_app_tab
        assert dismissals == ["providers"]
        assert recorded_views == ["providers"]

        pane._session_state.previous_view = None
        recorded_views.clear()
        dismissals.clear()
        await _send_terminal_burst(page._pilot, "vp\x7f'")
        await page.expect_modal("ConfigCenterModal")
        assert pane._view == "providers"
        assert modal._active_tab == "statistics"
        assert page.app.current_tab == initial_app_tab
        assert dismissals == [None]
        assert recorded_views == []

        # Literal digits after text or bracketed paste stay in the filter, and
        # unassigned zero keeps the picker open.
        recorded_views.clear()
        dismissals.clear()
        await _send_terminal_burst(page._pilot, "vp4")
        picker_input = page.app.screen.query_one(
            "#statistics-view-picker-filter", Input
        )
        assert picker_input.value == "p4"
        assert dismissals == []
        await _send_escape(page._pilot)
        await page.expect_modal("ConfigCenterModal")
        assert dismissals == [None]
        assert recorded_views == []

        dismissals.clear()
        await _send_terminal_burst(page._pilot, "v\x1b[200~04\x1b[201~2")
        picker_input = page.app.screen.query_one(
            "#statistics-view-picker-filter", Input
        )
        assert picker_input.value == "042"
        assert dismissals == []
        await _send_escape(page._pilot)
        await page.expect_modal("ConfigCenterModal")
        assert dismissals == [None]

        dismissals.clear()
        await _send_terminal_burst(page._pilot, "v0")
        picker_input = page.app.screen.query_one(
            "#statistics-view-picker-filter", Input
        )
        assert picker_input.value == ""
        assert dismissals == []
        await _send_escape(page._pilot)
        await page.expect_modal("ConfigCenterModal")
        assert dismissals == [None]

        # Navigation + Enter together (arrows, Tab, Shift+Tab) without tab changes.
        for seq, expected in (
            ("v\x1b[B\r", "runners"),
            ("v\t\r", "runners"),
            ("v\t\t\r", "projects"),
            ("v\x1b[Z\r", "footprint"),
        ):
            pane._set_view("overview")
            pane._session_state.previous_view = None
            await page._pilot.pause(0)
            recorded_views.clear()
            dismissals.clear()
            await _send_terminal_burst(page._pilot, seq)
            await page.wait_for(lambda _state, exp=expected: pane._view == exp)
            assert modal._active_tab == "statistics"
            assert page.app.current_tab == initial_app_tab
            assert dismissals == [expected]
            assert recorded_views == [expected]

        # Double Enter, click + Enter, and single Esc each dismiss once with no
        # parent action or tab change.
        pane._set_view("overview")
        pane._session_state.previous_view = None
        await page._pilot.pause(0)
        recorded_views.clear()
        dismissals.clear()
        await _send_terminal_burst(page._pilot, "vp95\r\r")
        await page.wait_for(lambda _state: pane._view == "perf")
        assert modal._active_tab == "statistics"
        assert page.app.current_tab == initial_app_tab
        assert dismissals == ["perf"]
        assert recorded_views == ["perf"]

        pane._set_view("overview")
        await page._pilot.pause(0)
        recorded_views.clear()
        dismissals.clear()
        await page.press("v")
        await page.expect_modal("StatisticsViewPickerModal")
        option_list = page.app.screen.query_one(
            "#statistics-view-picker-list", OptionList
        )
        driver = page._pilot.app._driver
        assert driver is not None
        click_task = page._pilot.click(option_list, offset=(10, 2))
        enter_msg = events.Key("enter", "\r")
        enter_msg.set_sender(page.app)
        driver.send_message(enter_msg)
        await click_task
        await page._pilot.pause(0)
        assert isinstance(page.app.screen, ConfigCenterModal)
        assert modal._active_tab == "statistics"
        assert page.app.current_tab == initial_app_tab
        assert len(dismissals) == 1
        assert len(recorded_views) <= 1

        recorded_views.clear()
        dismissals.clear()
        before_view = pane._view
        await _send_key_burst(page._pilot, ("v", "v"), ("escape", "\x1b"))
        assert isinstance(page.app.screen, ConfigCenterModal)
        assert modal._active_tab == "statistics"
        assert page.app.current_tab == initial_app_tab
        assert pane._view == before_view
        assert dismissals == [None]
        assert recorded_views == []

        # Literal brackets and Footprint review letters/slash stay inside the picker
        # without invoking parent actions on Footprint.
        pane._set_view("footprint")
        pane._start_load()
        await _wait_statistics_settled(page, pane)
        for burst, expected_text in (("v[]", "[]"), ("vklxu/", "klxu/")):
            dismissals.clear()
            recorded_views.clear()
            await _send_terminal_burst(page._pilot, burst)
            assert page.app.screen.__class__.__name__ == "StatisticsViewPickerModal"
            picker_input = page.app.screen.query_one(
                "#statistics-view-picker-filter", Input
            )
            assert picker_input.value == expected_text
            assert pane._view == "footprint"
            assert pane._footprint_decision_worker is None
            assert modal._active_tab == "statistics"
            assert page.app.current_tab == initial_app_tab
            await _send_escape(page._pilot)
            await page.expect_modal("ConfigCenterModal")
            assert dismissals == [None]
            assert recorded_views == []
