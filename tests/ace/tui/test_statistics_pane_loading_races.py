"""In-flight load races with Statistics pane view, range, and tab switches."""

from __future__ import annotations

import threading

import pytest
from textual.widgets import Static

from sase.ace.testing import AcePage
from sase.ace.tui.modals import statistics_pane as sp
from sase.ace.tui.modals.statistics_pane_data import StatisticsView, StatisticsViewData
from sase.stats.ranges import StatsRange

from tests.ace.tui._statistics_pane_helpers import (
    assert_range_scope_matches_selection as _assert_range_scope_matches_selection,
    open_statistics as _open_statistics,
    patch_center as _patch_center,
    render_plain as _render_plain,
    result as _result,
    wait_statistics_settled as _wait_statistics_settled,
)


async def test_blocked_range_then_view_switch_does_not_paint_stale_body(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[tuple[StatisticsView, StatsRange, str | None, str | None]] = []
    _patch_center(monkeypatch, calls)
    started = threading.Event()
    release = threading.Event()

    def load(
        view: StatisticsView,
        selected_range: StatsRange,
        project_filter: str | None = None,
        macro_focus: str | None = None,
        perf_group_by: str = "subsystem",
        **kwargs: object,
    ) -> StatisticsViewData:
        del kwargs
        calls.append((view, selected_range, project_filter, macro_focus))
        if selected_range.display_label == "Last 30 days":
            started.set()
            assert release.wait(timeout=5.0)
        return _result(
            view,
            selected_range,
            project_filter=project_filter,
            macro_focus=macro_focus,
            perf_group_by=perf_group_by,
        )

    try:
        async with AcePage() as page:
            _, pane = await _open_statistics(page)
            seven_day_identity = pane._selection_identity()
            monkeypatch.setattr(sp, "load_statistics_view", load)

            pane.action_cycle_range()
            pane._set_view("providers")
            pane._paint_current_view()
            pane._repaint_loaded_view_after_layout()

            body = _render_plain(pane.query_one("#statistics-body", Static).content)
            trigger = pane.query_one("#statistics-view-trigger", Static).render().plain
            assert "Loading statistics" in body
            assert "Provider → model → effort" not in body
            assert "Providers" in trigger
            assert pane._range.display_label == "Last 30 days"
            assert (
                "Last 30 days"
                in pane.query_one("#statistics-scope-range", Static).render().plain
            )
            assert pane._painted_identity == seven_day_identity
            assert pane._painted_identity != pane._selection_identity()

            await page.wait_for(lambda _state: started.is_set())
            release.set()
            await _wait_statistics_settled(page, pane)

            body = _render_plain(pane.query_one("#statistics-body", Static).content)
            assert "Provider → model → effort" in body
            assert pane._last_result is not None
            assert pane._last_result.selected_range.display_label == "Last 30 days"
            assert pane._painted_identity == pane._selection_identity()
            pane._paint_current_view()
            body = _render_plain(pane.query_one("#statistics-body", Static).content)
            assert "Provider → model → effort" in body
            assert pane._last_result.selected_range.display_label == "Last 30 days"
    finally:
        release.set()


async def test_switching_tabs_during_debounced_view_change_resumes_single_load(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(sp, "_REFRESH_INTERVAL_SECONDS", 3600.0)
    calls: list[tuple[StatisticsView, StatsRange, str | None, str | None]] = []
    _patch_center(monkeypatch, calls)

    async with AcePage() as page:
        modal, pane = await _open_statistics(page)
        assert len(calls) == 1

        # Warm the Projects Admin Center tab first and confirm returning to a
        # settled Statistics view does not trigger an extra reload.
        await modal._switch_to("projects")
        await page.wait_for(lambda _state: modal._active_tab == "projects")
        await modal._switch_to("statistics")
        await page.wait_for(lambda _state: modal._active_tab == "statistics")
        await page._pilot.pause()
        assert len(calls) == 1
        assert pane._load_debouncer is not None
        monkeypatch.setattr(pane._load_debouncer, "_delay_s", 5.0)

        pane._set_view("perf")
        body = _render_plain(pane.query_one("#statistics-body", Static).content)
        assert "Loading statistics" in body
        assert pane._status_text().plain == "refreshing…"
        assert pane._pending_load is True
        assert pane._load_debouncer is not None
        assert pane._load_debouncer.is_pending
        assert len(calls) == 1

        # Switch away before the debounce fires; the hidden tab stays idle.
        await modal._switch_to("projects")
        await page.wait_for(lambda _state: modal._active_tab == "projects")
        assert not pane._load_debouncer.is_pending
        pane._on_refresh_tick()
        await page._pilot.pause()
        assert len(calls) == 1
        assert pane._pending_load is True

        # Reactivating runs both visibility + focus callbacks, yet loads once.
        await modal._switch_to("statistics")
        await _wait_statistics_settled(page, pane)

        assert len(calls) == 2
        assert calls[1][0] == "perf"
        assert pane._view == "perf"
        assert pane._pending_load is False
        assert pane._painted_identity == pane._selection_identity()
        _assert_range_scope_matches_selection(pane)
        trigger = pane.query_one("#statistics-view-trigger", Static).render().plain
        assert "Perf" in trigger
        body = _render_plain(pane.query_one("#statistics-body", Static).content)
        assert "Loading statistics" not in body
        assert pane._status_text().plain.startswith("updated ")


async def test_stale_worker_completion_while_hidden_does_not_suppress_reload(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(sp, "_REFRESH_INTERVAL_SECONDS", 3600.0)
    calls: list[tuple[StatisticsView, StatsRange, str | None, str | None]] = []
    _patch_center(monkeypatch, calls)
    started = threading.Event()
    release = threading.Event()

    def gated_load(
        view: StatisticsView,
        selected_range: StatsRange,
        project_filter: str | None = None,
        macro_focus: str | None = None,
        perf_group_by: str = "subsystem",
        **kwargs: object,
    ) -> StatisticsViewData:
        del kwargs
        calls.append((view, selected_range, project_filter, macro_focus))
        if view == "overview" and selected_range.display_label == "Last 30 days":
            started.set()
            assert release.wait(timeout=5.0)
        return _result(
            view,
            selected_range,
            project_filter=project_filter,
            macro_focus=macro_focus,
            perf_group_by=perf_group_by,
        )

    try:
        async with AcePage() as page:
            modal, pane = await _open_statistics(page)
            assert len(calls) == 1
            await modal._switch_to("projects")
            await page.wait_for(lambda _state: modal._active_tab == "projects")
            await modal._switch_to("statistics")
            await page.wait_for(lambda _state: modal._active_tab == "statistics")
            await page._pilot.pause()
            assert pane._load_debouncer is not None
            monkeypatch.setattr(pane._load_debouncer, "_delay_s", 5.0)
            monkeypatch.setattr(sp, "load_statistics_view", gated_load)

            pane.action_cycle_range()
            await page.wait_for(lambda _state: started.is_set())
            assert calls[-1][0] == "overview"
            assert calls[-1][1].display_label == "Last 30 days"

            # Move to a view the in-flight Overview snapshot cannot satisfy,
            # switch tabs while the worker is running, then let it finish.
            pane._set_view("projects")
            await modal._switch_to("projects")
            await page.wait_for(lambda _state: modal._active_tab == "projects")
            release.set()
            await page.wait_for(lambda _state: not pane._loading)

            assert pane._pending_load is True
            assert pane._status_text().plain == "refreshing…"
            assert len(calls) == 2

            await modal._switch_to("statistics")
            await _wait_statistics_settled(page, pane)

            assert len(calls) == 3
            assert calls[-1][0] == "projects"
            assert calls[-1][1].display_label == "Last 30 days"
            assert pane._view == "projects"
            assert pane._painted_identity == pane._selection_identity()
            assert pane._status_text().plain.startswith("updated ")

            # A stale worker error while hidden must not poison the pending
            # selection or block reloading on return either.
            err_started = threading.Event()
            err_release = threading.Event()
            fail_calls = 0

            def failing_load(
                view: StatisticsView,
                selected_range: StatsRange,
                project_filter: str | None = None,
                macro_focus: str | None = None,
                perf_group_by: str = "subsystem",
                **kwargs: object,
            ) -> StatisticsViewData:
                nonlocal fail_calls
                del kwargs
                fail_calls += 1
                if view == "projects":
                    err_started.set()
                    assert err_release.wait(timeout=5.0)
                    raise RuntimeError("stale worker error")
                return _result(
                    view,
                    selected_range,
                    project_filter=project_filter,
                    macro_focus=macro_focus,
                    perf_group_by=perf_group_by,
                )

            try:
                monkeypatch.setattr(sp, "load_statistics_view", failing_load)
                pane.action_refresh()
                await page.wait_for(lambda _state: err_started.is_set())

                pane._set_view("perf")
                await modal._switch_to("projects")
                await page.wait_for(lambda _state: modal._active_tab == "projects")
                err_release.set()
                await page.wait_for(lambda _state: not pane._loading)

                assert pane._loading is False
                assert pane._pending_load is True
                assert pane._last_error == ""
                assert pane._status_text().plain == "refreshing…"
                assert fail_calls == 1

                await modal._switch_to("statistics")
                await _wait_statistics_settled(page, pane)
                assert fail_calls == 2
                assert pane._view == "perf"
                assert pane._painted_identity == pane._selection_identity()
                assert pane._status_text().plain.startswith("updated ")
            finally:
                err_release.set()
    finally:
        release.set()


async def test_barrier_before_switching_overview_to_providers_during_range_reload(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(sp, "_REFRESH_INTERVAL_SECONDS", 3600.0)
    calls: list[tuple[StatisticsView, StatsRange, str | None, str | None]] = []
    _patch_center(monkeypatch, calls)
    started = threading.Event()
    release = threading.Event()

    def load(
        view: StatisticsView,
        selected_range: StatsRange,
        project_filter: str | None = None,
        macro_focus: str | None = None,
        perf_group_by: str = "subsystem",
        **kwargs: object,
    ) -> StatisticsViewData:
        del kwargs
        calls.append((view, selected_range, project_filter, macro_focus))
        if selected_range.display_label == "Last 30 days":
            started.set()
            assert release.wait(timeout=5.0)
        return _result(
            view,
            selected_range,
            project_filter=project_filter,
            macro_focus=macro_focus,
            perf_group_by=perf_group_by,
        )

    try:
        async with AcePage() as page:
            _, pane = await _open_statistics(page)
            seven_day_identity = pane._selection_identity()
            monkeypatch.setattr(sp, "load_statistics_view", load)

            # Start 7d -> 30d while still on Overview and wait for the worker
            # barrier before switching to Providers.
            pane.action_cycle_range()
            await page.wait_for(lambda _state: started.is_set())
            assert calls[-1][0] == "overview"
            assert calls[-1][1].display_label == "Last 30 days"

            overview_paints: list[bool] = []
            orig_paint_overview = pane._paint_overview_tiles

            def track_overview(result: StatisticsViewData) -> None:
                overview_paints.append(True)
                orig_paint_overview(result)

            monkeypatch.setattr(pane, "_paint_overview_tiles", track_overview)

            pane._set_view("providers")
            body = _render_plain(pane.query_one("#statistics-body", Static).content)
            trigger = pane.query_one("#statistics-view-trigger", Static).render().plain
            assert "Loading statistics" in body
            assert "Provider → model → effort" not in body
            assert "Providers" in trigger
            assert pane._status_text().plain == "refreshing…"
            assert (
                "Last 30 days"
                in pane.query_one("#statistics-scope-range", Static).render().plain
            )
            assert pane._painted_identity == seven_day_identity
            assert pane._painted_identity != pane._selection_identity()

            release.set()
            await _wait_statistics_settled(page, pane)

            assert overview_paints == []
            body = _render_plain(pane.query_one("#statistics-body", Static).content)
            assert "Provider → model → effort" in body
            assert pane._view == "providers"
            assert pane._pending_load is False
            assert pane._last_result is not None
            assert pane._last_result.selected_range.display_label == "Last 30 days"
            assert pane._painted_identity == pane._selection_identity()
            assert pane._status_text().plain.startswith("updated ")
            pane._paint_current_view()
            assert overview_paints == []
            body = _render_plain(pane.query_one("#statistics-body", Static).content)
            assert "Provider → model → effort" in body
    finally:
        release.set()
