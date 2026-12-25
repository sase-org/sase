"""Late Statistics workers cannot overwrite the view a picker commit selected."""

from __future__ import annotations

import threading
from datetime import UTC, datetime
from functools import partial

import pytest
from textual.widgets import Input, OptionList, Static

import sase.ace.tui.modals.statistics_pane as statistics_pane_module
import sase.ace.tui.modals.statistics_pane_footprint as statistics_footprint_module
from sase.ace.testing import AcePage
from sase.ace.tui.modals.config_center_modal import ConfigCenterModal
from sase.ace.tui.modals.statistics_pane import StatisticsPane
from sase.ace.tui.modals.statistics_pane_data import StatisticsView
from sase.stats.ranges import StatsRange, resolve_preset

from tests.ace.tui._statistics_pane_helpers import (
    NOW,
    open_statistics as _open_statistics,
    patch_center as _patch_center,
    result as _result,
    scope_plain as _scope_plain,
    wait_statistics_settled as _wait_statistics_settled,
)
from tests.ace.tui._terminal_input_helpers import press_terminal_sequence


@pytest.fixture(autouse=True)
def _pin_range_clock(monkeypatch: pytest.MonkeyPatch) -> None:
    """Resolve every range at one fixed time.

    Each load resolves the preset again, and the range text shows the time to the
    minute. With the real clock, that text changes when a test crosses a minute.
    """
    monkeypatch.setattr(
        statistics_pane_module,
        "resolve_preset",
        partial(resolve_preset, now=datetime.fromtimestamp(NOW, UTC)),
    )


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
