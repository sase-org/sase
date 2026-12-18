"""Loading and refresh coverage for the Statistics pane."""

from __future__ import annotations

import asyncio
import threading
from pathlib import Path
from types import SimpleNamespace

import pytest
from textual.containers import VerticalScroll
from textual.widgets import Static
from textual.worker import WorkerState

from sase.ace.testing import AcePage
from sase.ace.tui.modals import statistics_pane as sp
from sase.ace.tui.modals.config_center_modal import ConfigCenterModal
from sase.ace.tui.modals.statistics_pane import StatisticsPane
from sase.ace.tui.modals.statistics_pane_data import StatisticsView, StatisticsViewData
from sase.project_display_names import ProjectDisplaySnapshot
from sase.stats.ranges import StatsRange

from tests.ace.tui._statistics_pane_helpers import (
    activity_payload as _activity_payload,
    assert_range_scope_matches_selection as _assert_range_scope_matches_selection,
    open_statistics as _open_statistics,
    patch_center as _patch_center,
    render_plain as _render_plain,
    result as _result,
    run_payload as _run_payload,
    wait_statistics_settled as _wait_statistics_settled,
)
from tests._project_display_case import ProjectDisplayCase
from tests._sched_clock import SchedulerAdjustedClock


async def test_statistics_loads_only_after_its_tab_becomes_active(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[tuple[StatisticsView, StatsRange, str | None, str | None]] = []
    _patch_center(monkeypatch, calls)

    async with AcePage() as page:
        modal = ConfigCenterModal(initial_tab="config")
        page.app.push_screen(modal)
        await page.expect_modal("ConfigCenterModal")
        await page.wait_for(lambda _state: modal._active_tab == "config")
        await page.pause()

        assert calls == []
        assert not modal.query("#statistics")

        await page.press("6")
        await page.wait_for(lambda _state: bool(modal.query("#statistics")))
        pane = modal.query_one("#statistics", StatisticsPane)
        await page.wait_for(lambda _state: pane._loaded_once and not pane._loading)

        assert len(calls) == 1
        assert calls[0][0] == "overview"
        _assert_range_scope_matches_selection(pane)
        assert pane._range.display_label == "Last 7 days"
        trigger = pane.query_one("#statistics-view-trigger", Static).render().plain
        status = pane.query_one("#statistics-status", Static).render().plain
        assert "Overview" in trigger
        assert pane._range.label not in trigger
        assert status.startswith("updated ")


def test_stale_project_filter_result_is_discarded_and_rescheduled(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    pane = StatisticsPane(auto_load=False)
    pane._project_filter = "core"
    result = _result(
        pane._view,
        pane._range,
        project_filter="sase",
    )
    worker = SimpleNamespace(result=result, error=None)
    pane._worker = worker  # type: ignore[assignment]
    scheduled: list[bool] = []
    monkeypatch.setattr(pane, "_schedule_load", lambda: scheduled.append(True))

    pane.on_worker_state_changed(
        SimpleNamespace(worker=worker, state=WorkerState.SUCCESS)  # type: ignore[arg-type]
    )

    assert scheduled == [True]
    assert pane._last_result is None
    assert pane._loading is True


def test_stale_macro_focus_result_is_discarded_and_rescheduled(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    pane = StatisticsPane(auto_load=False)
    pane._view = "macros"
    pane._macro_focus = "split_file"
    result = _result(
        pane._view,
        pane._range,
        macro_focus="gh",
    )
    worker = SimpleNamespace(result=result, error=None)
    pane._worker = worker  # type: ignore[assignment]
    scheduled: list[bool] = []
    monkeypatch.setattr(pane, "_schedule_load", lambda: scheduled.append(True))

    pane.on_worker_state_changed(
        SimpleNamespace(worker=worker, state=WorkerState.SUCCESS)  # type: ignore[arg-type]
    )

    assert scheduled == [True]
    assert pane._last_result is None
    assert pane._loading is True


def test_stale_perf_group_result_is_discarded_and_rescheduled(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    pane = StatisticsPane(auto_load=False)
    pane._view = "perf"
    pane._perf_group_by = "provider"
    result = _result(
        pane._view,
        pane._range,
        perf_group_by="subsystem",
    )
    worker = SimpleNamespace(result=result, error=None)
    pane._worker = worker  # type: ignore[assignment]
    scheduled: list[bool] = []
    monkeypatch.setattr(pane, "_schedule_load", lambda: scheduled.append(True))

    pane.on_worker_state_changed(
        SimpleNamespace(worker=worker, state=WorkerState.SUCCESS)  # type: ignore[arg-type]
    )

    assert scheduled == [True]
    assert pane._last_result is None
    assert pane._loading is True


async def test_refresh_preserves_selection_and_hidden_tick_is_inert(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[tuple[StatisticsView, StatsRange, str | None, str | None]] = []
    _patch_center(monkeypatch, calls)

    async with AcePage() as page:
        modal, pane = await _open_statistics(page)
        pane._set_view("projects")
        await _wait_statistics_settled(page, pane)
        pane.action_cycle_group()
        await page.pause()
        await page.press("r")
        await page.wait_for(lambda _state: len(calls) == 3 and not pane._loading)

        assert calls[-1][0] == "projects"
        assert pane._projects_group_by == "repo"
        _assert_range_scope_matches_selection(pane)
        await modal._switch_to("config")
        pane._on_refresh_tick()
        await page.pause()
        assert len(calls) == 3
        assert pane._load_debouncer is not None
        assert not pane._load_debouncer.is_pending


async def test_auto_refresh_soak_keeps_event_loop_and_message_pump_responsive(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    project_display_case: ProjectDisplayCase,
) -> None:
    stall_log = tmp_path / "tui_stalls.jsonl"
    perf_log = tmp_path / "tui_jk.jsonl"
    monkeypatch.setenv("SASE_TUI_STALL_PATH", str(stall_log))
    monkeypatch.setenv("SASE_TUI_PERF", "1")
    monkeypatch.setenv("SASE_TUI_PERF_PATH", str(perf_log))
    monkeypatch.setenv("SASE_TUI_HITCH_THRESHOLD_SECONDS", "0.5")
    monkeypatch.setenv("SASE_TUI_PUMP_HITCH_THRESHOLD_SECONDS", "0.5")
    monkeypatch.setenv("SASE_TUI_STALL_THRESHOLD_SECONDS", "1.0")
    monkeypatch.setenv("SASE_TUI_PUMP_STALL_THRESHOLD_SECONDS", "1.0")
    monkeypatch.setenv("SASE_TUI_STALL_POLL_INTERVAL", "0.02")
    monkeypatch.setenv("SASE_TUI_PUMP_STALL_POLL_INTERVAL", "0.02")
    monkeypatch.setattr(sp, "_REFRESH_INTERVAL_SECONDS", 0.2)

    calls: list[tuple[StatisticsView, StatsRange, str | None, str | None]] = []
    _patch_center(
        monkeypatch,
        calls,
        project_display_case=project_display_case,
    )

    async with AcePage() as page:
        _, pane = await _open_statistics(page)
        await asyncio.sleep(1.1)  # sase-test-wait: auto-refresh soak window
        # Soak for a fixed window, then wait on the observed refresh count
        # rather than assuming the window produced it. A loaded CI runner can
        # starve the 0.2s refresh timer enough that 1.1s of wall clock yields
        # only three refreshes, which is scheduling pressure and not the
        # unresponsiveness this test guards against.
        await page.wait_for(lambda _state: len(calls) >= 4, timeout=30.0)
        await page.wait_for(lambda _state: not pane._loading)

        assert len(calls) >= 4
        assert all(call[0] == "overview" for call in calls)
        assert pane._last_result is not None
        rendered = _render_plain(
            pane._overview_renderable(pane._last_result.views.overview)
        )
        assert project_display_case.project_label in rendered
        assert project_display_case.project_key not in rendered

        pane._set_view("projects")
        await page.wait_for(
            lambda _state: (
                pane._view == "projects"
                and pane._last_result is not None
                and pane._last_result.project_stats is not None
                and pane._code_complete
            ),
            timeout=30.0,
        )
        projects_calls = len(calls)
        await asyncio.sleep(1.1)  # sase-test-wait: projects auto-refresh soak window
        await page.wait_for(
            lambda _state: len(calls) >= projects_calls + 3, timeout=30.0
        )
        await page.wait_for(
            lambda _state: (
                pane._last_result is not None
                and pane._last_result.project_stats is not None
                and pane._code_complete
            ),
            timeout=30.0,
        )
        assert pane._last_result is not None
        assert pane._last_result.project_stats is not None
        assert pane._code_complete is True
        assert all(call[0] == "projects" for call in calls[projects_calls:])

        # The one-frame bound is about the handler's own work and blocking, so
        # leave out time the event-loop thread spent waiting for a CPU: on the
        # contention lane that wait alone exceeds a frame.
        samples: list[float] = []
        for _ in range(20):
            clock = SchedulerAdjustedClock()
            pane.action_cycle_group()
            samples.append(clock.elapsed() * 1000.0)
        samples.sort()
        group_p95 = samples[max(0, int(round(0.95 * (len(samples) - 1))))]
        assert group_p95 < 16.0

        scroll = pane.query_one("#statistics-body-scroll", VerticalScroll)
        await page.wait_for(lambda _state: scroll.max_scroll_y >= 0)
        if scroll.max_scroll_y > 0:
            await page.press("ctrl+d")
            await page.wait_for(lambda _state: scroll.scroll_y > 0)
            await page.press("ctrl+u")

    assert not stall_log.exists() or not stall_log.read_text().strip()


def test_loader_queries_current_activity_and_previous_equal_window(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[tuple[str, int, int, str | None, str | None, str | None]] = []
    selected_range = StatsRange(10, 20, "absolute", "Last 10 seconds")
    display_snapshot = ProjectDisplaySnapshot({"sase": "SASE Display"})
    snapshot_loads = 0

    def load_snapshot() -> ProjectDisplaySnapshot:
        nonlocal snapshot_loads
        snapshot_loads += 1
        return display_snapshot

    def run_query(**kwargs: int | str | None) -> dict:
        calls.append(
            (
                "runs",
                int(kwargs["start_ts"]),  # type: ignore[arg-type]
                int(kwargs["end_ts"]),  # type: ignore[arg-type]
                kwargs.get("runtime_group_by"),  # type: ignore[arg-type]
                kwargs.get("project"),  # type: ignore[arg-type]
                kwargs.get("macro_focus"),  # type: ignore[arg-type]
            )
        )
        return _run_payload(selected_range, "tribe")

    def activity_query(**kwargs: int | str | None) -> dict:
        calls.append(
            (
                "activity",
                int(kwargs["start_ts"]),  # type: ignore[arg-type]
                int(kwargs["end_ts"]),  # type: ignore[arg-type]
                kwargs.get("runtime_group_by"),  # type: ignore[arg-type]
                kwargs.get("project"),  # type: ignore[arg-type]
                kwargs.get("macro_focus"),  # type: ignore[arg-type]
            )
        )
        return _activity_payload()

    monkeypatch.setattr("sase.stats.loader.query_run_stats", run_query)
    monkeypatch.setattr(
        "sase.stats.loader.query_activity_stats",
        activity_query,
    )
    monkeypatch.setattr(
        "sase.stats.loader.load_project_display_snapshot",
        load_snapshot,
    )
    monkeypatch.setattr("sase.config.core.get_max_running_agents", lambda: 9)

    result = sp.load_statistics_view(
        "overview",
        selected_range,
        "sase",
        "split_file",
    )

    assert calls == [
        ("runs", 10, 20, "tribe", "sase", "split_file"),
        ("activity", 10, 20, None, "sase", None),
        ("runs", 0, 10, "tribe", "sase", None),
    ]
    assert result.views is not None
    assert result.views.overview.agents_run == 6
    assert result.project_filter == "sase"
    assert result.macro_focus == "split_file"
    assert snapshot_loads == 1
    assert result.project_display_snapshot is display_snapshot
    assert result.views.projects.projects[0].project_label == "SASE Display"
    # The current global runner limit is captured off-thread and carried on the
    # immutable result so rendering performs no configuration I/O.
    assert result.views.runners.current_limit == 9


def test_projects_loader_skips_legacy_queries_and_returns_project_stats(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from tests.stats._project_render_fixtures import all_projects_view

    selected_range = StatsRange(10, 20, "absolute", "Last 10 seconds")
    report = all_projects_view()
    run_calls: list[str] = []
    activity_calls: list[str] = []
    project_calls: list[object] = []

    def run_query(**_kwargs: object) -> dict:
        run_calls.append("runs")
        return {}

    def activity_query(**_kwargs: object) -> dict:
        activity_calls.append("activity")
        return {}

    def load_project_stats(query: object, *, facets: object) -> object:
        project_calls.append((query, frozenset(facets)))  # type: ignore[arg-type]
        return report

    monkeypatch.setattr("sase.stats.loader.query_run_stats", run_query)
    monkeypatch.setattr("sase.stats.loader.query_activity_stats", activity_query)
    monkeypatch.setattr("sase.stats.loader.load_project_stats", load_project_stats)

    result = sp.load_statistics_view("projects", selected_range, "sase")

    assert run_calls == []
    assert activity_calls == []
    assert len(project_calls) == 1
    query, facets = project_calls[0]
    assert facets == frozenset({"output", "runs"})
    assert query.fetch is False
    assert query.project_refs == ("sase",)
    assert result.views is None
    assert result.project_stats is report
    assert result.view == "projects"


async def test_overview_revalidation_tick_never_paints_loading(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[tuple[StatisticsView, StatsRange, str | None, str | None]] = []
    _patch_center(monkeypatch, calls)

    async with AcePage() as page:
        _modal, pane = await _open_statistics(page)
        assert pane._view == "overview"
        old_range = pane._range
        old_end = old_range.end_ts
        new_range = old_range._replace(
            start_ts=old_range.start_ts + 30,
            end_ts=old_range.end_ts + 30,
        )

        def fake_resolve(key: object, *, now: object = None) -> object:
            del key, now
            return new_range

        monkeypatch.setattr(sp, "resolve_preset", fake_resolve)

        loading_calls: list[bool] = []
        orig_loading = pane._paint_loading
        monkeypatch.setattr(
            pane, "_paint_loading", lambda: (loading_calls.append(True), orig_loading())
        )

        pane._start_load()
        await _wait_statistics_settled(page, pane)

        assert loading_calls == []
        assert pane._last_result is not None
        assert pane._last_result.selected_range.end_ts == old_end + 30


def _stub_paint_surfaces(pane: StatisticsPane) -> list[str]:
    painted: list[str] = []
    pane._set_tiles_visible = lambda _visible: None  # type: ignore[method-assign]
    pane._update_heading = lambda: None  # type: ignore[method-assign]
    pane._update_static = lambda _selector, _content: None  # type: ignore[method-assign]
    pane._paint_loading = lambda: painted.append("loading")  # type: ignore[method-assign]
    pane._paint_overview_tiles = lambda _result: None  # type: ignore[method-assign]
    pane._current_view_is_empty = lambda _result: False  # type: ignore[method-assign]
    pane._view_renderable = (  # type: ignore[method-assign]
        lambda _result: painted.append("body") or "body"
    )
    return painted


def test_paint_current_view_rejects_mismatched_range() -> None:
    pane = StatisticsPane(auto_load=False)
    pane._last_result = _result("overview", pane._range)
    pane._painted_identity = pane._selection_identity()
    pane._preset_key = "30d"
    pane._range = pane._range._replace(
        start_ts=pane._range.start_ts - 1_000,
        end_ts=pane._range.end_ts,
        label="30d span",
        display_label="Last 30 days",
    )
    painted = _stub_paint_surfaces(pane)

    pane._paint_current_view()

    assert painted == ["loading"]


def test_paint_current_view_keeps_report_when_only_resolved_bounds_moved() -> None:
    pane = StatisticsPane(auto_load=False)
    result = _result("overview", pane._range)
    pane._last_result = result
    pane._painted_identity = pane._selection_identity()
    pane._range = pane._range._replace(
        start_ts=pane._range.start_ts + 30,
        end_ts=pane._range.end_ts + 30,
    )
    assert pane._painted_matches_current()
    assert pane._result_matches_selection(result) is False
    painted = _stub_paint_surfaces(pane)

    pane._paint_current_view()

    assert painted == ["body"]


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
