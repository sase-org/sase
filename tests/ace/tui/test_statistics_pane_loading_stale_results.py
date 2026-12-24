"""Stale-result rejection coverage for the Statistics pane."""

from __future__ import annotations

from types import SimpleNamespace

import pytest
from textual.worker import WorkerState

from sase.ace.tui.modals.statistics_pane import StatisticsPane

from tests.ace.tui._statistics_pane_helpers import result as _result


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
