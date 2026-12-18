"""Picker-driven navigation coverage for Admin Center Statistics views."""

from __future__ import annotations

import threading
from types import SimpleNamespace

import pytest
from textual.widgets import Input, OptionList, Static

import sase.ace.tui.modals.statistics_pane as statistics_pane_module
import sase.ace.tui.modals.statistics_pane_footprint as statistics_footprint_module
from sase.ace.testing import AcePage
from sase.ace.tui.keymaps import load_keymap_registry
from sase.ace.tui.modals.config_center_modal import ConfigCenterModal
from sase.ace.tui.modals.config_center_session import StatisticsSessionState
from sase.ace.tui.modals.statistics_pane import StatisticsPane
from sase.ace.tui.modals.statistics_pane_data import (
    StatisticsView,
    VIEW_LABELS,
)
from sase.stats.ranges import StatsRange

from tests.ace.tui._statistics_pane_helpers import (
    open_statistics as _open_statistics,
    patch_center as _patch_center,
    result as _result,
    scope_plain as _scope_plain,
    wait_statistics_settled as _wait_statistics_settled,
)
from tests.ace.tui._terminal_input_helpers import press_terminal_sequence


async def _open_picker(page: AcePage, opener: str = "0"):
    await page.press(opener)
    await page.expect_modal("StatisticsViewPickerModal")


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


async def test_responsive_header_hides_arrows_then_brand_and_protects_view_and_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[tuple[StatisticsView, StatsRange, str | None, str | None]] = []
    _patch_center(monkeypatch, calls)

    async with AcePage() as page:
        _, pane = await _open_statistics(page)
        pane._set_view("plans_questions")
        await _wait_statistics_settled(page, pane)

        brand = pane.query_one("#statistics-brand", Static)
        trigger = pane.query_one("#statistics-view-trigger", Static)
        prev_arrow = pane.query_one("#statistics-view-prev", Static)
        count = pane.query_one("#statistics-view-count", Static)
        next_arrow = pane.query_one("#statistics-view-next", Static)
        status = pane.query_one("#statistics-status", Static)

        assert "Statistics" in brand.render().plain
        assert "▸" in brand.render().plain
        assert trigger.render().plain == " v  ? Plans & Questions ▾"
        assert prev_arrow.tooltip == "Previous view ([)"
        assert next_arrow.tooltip == "Next view (])"
        assert trigger.tooltip == "Open: v / 0 · Jump: ' · Cycle: [ / ]"
        assert count.tooltip == trigger.tooltip

        pane.on_resize(SimpleNamespace(size=SimpleNamespace(width=110)))  # type: ignore[arg-type]
        assert brand.display is True
        assert prev_arrow.display is True
        assert next_arrow.display is True
        assert count.display is True
        assert status.render().plain.startswith("updated ")

        # Below 80 cells hides only the arrows; count and brand stay visible.
        pane.on_resize(SimpleNamespace(size=SimpleNamespace(width=75)))  # type: ignore[arg-type]
        assert brand.display is True
        assert prev_arrow.display is False
        assert next_arrow.display is False
        assert count.display is True

        # Below 68 cells also hides the brand; count remains visible.
        pane.on_resize(SimpleNamespace(size=SimpleNamespace(width=60)))  # type: ignore[arg-type]
        assert brand.display is False
        assert prev_arrow.display is False
        assert next_arrow.display is False
        assert count.display is True

        # Tight widths shorten healthy timestamps first so the view name stays intact.
        pane.on_resize(SimpleNamespace(size=SimpleNamespace(width=38)))  # type: ignore[arg-type]
        tight_status = status.render().plain
        assert not tight_status.startswith("updated ")
        assert "Plans & Questions" in trigger.render().plain

        # Failure state stays protected even when tight.
        pane._stale_at = 1_700_000_000.0
        pane._last_error = "boom"
        pane.on_resize(SimpleNamespace(size=SimpleNamespace(width=38)))  # type: ignore[arg-type]
        assert "load failed" in status.render().plain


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


async def test_picker_cancel_and_commit_do_not_apply_late_projects_code(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _patch_center(monkeypatch, [])

    def load_without_project_code(
        view: StatisticsView,
        selected_range: StatsRange,
        project_filter: str | None = None,
        macro_focus: str | None = None,
        **_kwargs: object,
    ):
        if view == "projects":
            return _result(
                "projects",
                selected_range,
                project_filter=project_filter,
                macro_focus=macro_focus,
                facets={"output", "runs"},
            )
        return _result(
            view,
            selected_range,
            project_filter=project_filter,
            macro_focus=macro_focus,
        )

    monkeypatch.setattr(
        statistics_pane_module, "load_statistics_view", load_without_project_code
    )
    started = threading.Event()
    release = threading.Event()
    finished = threading.Event()

    def load_code(
        selected_range: object,
        project_filter: str | None = None,
        *,
        preset: str | None = None,
    ) -> object:
        del preset
        started.set()
        assert release.wait(timeout=10.0)
        finished.set()
        project_result = _result(
            "projects",
            selected_range,  # type: ignore[arg-type]
            project_filter=project_filter,
            facets={"code"},
        )
        assert project_result.project_stats is not None
        return project_result.project_stats

    monkeypatch.setattr(statistics_pane_module, "_load_project_code_stats", load_code)

    try:
        async with AcePage() as page:
            modal, pane = await _open_statistics(page)
            pane._set_view("projects")
            await page.wait_for(lambda _state: started.is_set())
            project_identity = pane._selection_identity()
            project_scope = _scope_plain(pane, "range")

            await press_terminal_sequence(page._pilot, "vpro")
            picker_input = page.app.screen.query_one(
                "#statistics-view-picker-filter", Input
            )
            picker_list = page.app.screen.query_one(
                "#statistics-view-picker-list", OptionList
            )
            assert picker_input.value == "pro"
            assert picker_list.highlighted == 0
            assert pane._selection_identity() == project_identity
            assert _scope_plain(pane, "range") == project_scope
            await page.press("escape")
            await page.wait_for(lambda _state: pane.has_focus)
            assert (
                "Projects"
                in pane.query_one("#statistics-view-trigger", Static).render().plain
            )
            assert pane._selection_identity() == project_identity

            # Keep the same code worker pending while a second picker commits Perf.
            await press_terminal_sequence(page._pilot, "vp95")
            picker_input = page.app.screen.query_one(
                "#statistics-view-picker-filter", Input
            )
            picker_list = page.app.screen.query_one(
                "#statistics-view-picker-list", OptionList
            )
            assert picker_input.value == "p95"
            assert picker_list.highlighted == 0
            await page.press("enter")
            await page.wait_for(lambda _state: pane._view == "perf")
            await _wait_statistics_settled(page, pane)
            perf_identity = pane._selection_identity()
            perf_scope = _scope_plain(pane, "range")
            assert pane._painted_identity == perf_identity
            assert pane._last_result is not None
            assert pane._last_result.view == "perf"
            assert (
                "Perf"
                in pane.query_one("#statistics-view-trigger", Static).render().plain
            )

            release.set()
            await page.wait_for(lambda _state: finished.is_set())
            await page.pause()
            assert pane._selection_identity() == perf_identity
            assert pane._painted_identity == perf_identity
            assert pane._last_result is not None
            assert pane._last_result.view == "perf"
            assert _scope_plain(pane, "range") == perf_scope
            assert modal._active_tab == "statistics"
    finally:
        release.set()


async def test_picker_commit_ignores_late_footprint_card_after_tab_change(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _patch_center(monkeypatch, [])
    started = threading.Event()
    release = threading.Event()
    finished = threading.Event()

    def load_card(target: tuple[str, str], **_kwargs: object) -> dict[str, object]:
        del target
        started.set()
        assert release.wait(timeout=10.0)
        finished.set()
        return {"stale": True}

    monkeypatch.setattr(statistics_footprint_module, "fetch_footprint_card", load_card)

    try:
        async with AcePage() as page:
            page.app.action_open_statistics_panel()
            await page.expect_modal("ConfigCenterModal")
            modal = page.app.screen
            assert isinstance(modal, ConfigCenterModal)
            await page.wait_for(lambda _state: bool(modal.query("#statistics")))
            pane = modal.query_one("#statistics", StatisticsPane)
            await _wait_statistics_settled(page, pane)
            pane._set_view("footprint")
            await page.wait_for(lambda _state: started.is_set())
            footprint_identity = pane._selection_identity()
            footprint_scope = _scope_plain(pane, "range")

            await press_terminal_sequence(page._pilot, "vcold")
            picker_input = page.app.screen.query_one(
                "#statistics-view-picker-filter", Input
            )
            assert picker_input.value == "cold"
            assert pane._selection_identity() == footprint_identity
            assert _scope_plain(pane, "range") == footprint_scope
            await page.press("escape")
            await page.wait_for(lambda _state: pane.has_focus)
            assert (
                "Footprint"
                in pane.query_one("#statistics-view-trigger", Static).render().plain
            )

            # Leave Footprint while its card worker is held, then release its callback.
            await press_terminal_sequence(page._pilot, "vp95")
            await page.press("enter")
            await page.wait_for(lambda _state: pane._view == "perf")
            await _wait_statistics_settled(page, pane)
            perf_identity = pane._selection_identity()
            assert pane._painted_identity == perf_identity
            assert pane._footprint_card is None

            release.set()
            await page.wait_for(lambda _state: finished.is_set())
            await page.pause()
            assert pane._selection_identity() == perf_identity
            assert pane._painted_identity == perf_identity
            assert pane._last_result is not None
            assert pane._last_result.view == "perf"
            assert pane._footprint_card is None
            assert _scope_plain(pane, "range") == footprint_scope
            assert modal._active_tab == "statistics"
    finally:
        release.set()


async def test_unmounted_footprint_worker_cannot_overwrite_reopened_pane(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _patch_center(monkeypatch, [])
    started = threading.Event()
    release = threading.Event()
    finished = threading.Event()
    call_lock = threading.Lock()
    call_count = 0

    def load_card(target: tuple[str, str], **_kwargs: object) -> dict[str, object]:
        nonlocal call_count
        del target
        with call_lock:
            call_count += 1
            invocation = call_count
        if invocation == 1:
            started.set()
            assert release.wait(timeout=10.0)
            finished.set()
            return {"stale": True}
        return {"fresh": True}

    monkeypatch.setattr(statistics_footprint_module, "fetch_footprint_card", load_card)

    try:
        async with AcePage() as page:
            page.app.action_open_statistics_panel()
            await page.expect_modal("ConfigCenterModal")
            modal = page.app.screen
            assert isinstance(modal, ConfigCenterModal)
            await page.wait_for(lambda _state: bool(modal.query("#statistics")))
            pane = modal.query_one("#statistics", StatisticsPane)
            await _wait_statistics_settled(page, pane)
            pane._set_view("footprint")
            await page.wait_for(lambda _state: started.is_set())

            # Unmount the first pane while its card worker remains blocked.
            await page.press("escape")
            await page.wait_for(
                lambda _state: not isinstance(page.app.screen, ConfigCenterModal)
            )

            # Reopen into the same view and let the new worker paint fresh evidence.
            page.app.action_open_statistics_panel()
            await page.expect_modal("ConfigCenterModal")
            reopened_modal = page.app.screen
            assert isinstance(reopened_modal, ConfigCenterModal)
            await page.wait_for(
                lambda _state: bool(reopened_modal.query("#statistics"))
            )
            reopened_pane = reopened_modal.query_one("#statistics", StatisticsPane)
            await _wait_statistics_settled(page, reopened_pane)
            await page.wait_for(
                lambda _state: reopened_pane._footprint_card is not None
            )
            assert reopened_pane._view == "footprint"
            assert reopened_pane._footprint_card == {"fresh": True}

            release.set()
            await page.wait_for(lambda _state: finished.is_set())
            await page.pause()
            assert reopened_pane._footprint_card == {"fresh": True}
            assert reopened_pane._view == "footprint"
            assert modal._active_tab == "statistics"
    finally:
        release.set()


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
