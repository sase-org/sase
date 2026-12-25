"""Selection identity, revalidation, and range-change coverage for Projects statistics."""

from __future__ import annotations

import threading
from dataclasses import replace

import pytest
from textual.widgets import Static

from sase.ace.testing import AcePage
from sase.ace.tui.modals import statistics_pane as sp
from sase.ace.tui.modals.statistics_pane import StatisticsPane
from sase.stats.loader import StatisticsViewData
from sase.stats.ranges import StatsRange

from tests.ace.tui._statistics_pane_helpers import (
    open_statistics,
    patch_center,
    render_plain,
    result as build_result,
    wait_statistics_settled,
)


def test_selection_identity_excludes_resolved_bounds() -> None:
    pane = StatisticsPane(auto_load=False)
    pane._view = "projects"
    before = pane._selection_identity()
    pane._range = pane._range._replace(
        start_ts=pane._range.start_ts + 30,
        end_ts=pane._range.end_ts + 30,
    )
    assert pane._selection_identity() == before
    pane._preset_key = "30d"
    assert pane._selection_identity() != before


def test_failed_refresh_after_bounds_moved_keeps_report() -> None:
    pane = StatisticsPane(auto_load=False)
    pane._view = "projects"
    old_range = pane._range
    good = build_result("projects", old_range)
    pane._last_result = good
    pane._painted_identity = pane._selection_identity()
    new_range = old_range._replace(
        start_ts=old_range.start_ts + 30,
        end_ts=old_range.end_ts + 30,
    )
    pane._range = new_range
    assert pane._painted_identity == pane._selection_identity()

    pane._paint_error("store unavailable")

    assert pane._last_result is good
    assert pane._stale_at is not None
    assert "stale ·" in pane._status_text().plain
    painted: list[str] = []
    pane._set_tiles_visible = lambda _visible: None  # type: ignore[method-assign]
    pane._update_heading = lambda: None  # type: ignore[method-assign]
    pane._update_static = (  # type: ignore[method-assign]
        lambda _selector, _content: painted.append("body")
    )
    pane._paint_loading = lambda: painted.append("loading")  # type: ignore[method-assign]
    pane._paint_current_view()
    assert "loading" not in painted
    assert "body" in painted


async def test_projects_revalidation_tick_never_paints_loading_or_codeless(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[tuple[str, object]] = []
    patch_center(monkeypatch, calls)

    async with AcePage() as page:
        _modal, pane = await open_statistics(page)
        pane._set_view("projects")
        await wait_statistics_settled(page, pane)
        assert pane._last_result is not None
        assert pane._last_result.project_stats is not None
        assert pane._code_complete is True
        old_range = pane._range
        old_end = old_range.end_ts

        def varying_load(
            view: str,
            selected_range: object,
            project_filter: str | None = None,
            macro_focus: str | None = None,
            **kwargs: object,
        ) -> StatisticsViewData:
            assert isinstance(selected_range, StatsRange)
            end_ts = selected_range.end_ts
            if view == "projects":
                facets = kwargs.get("facets")
                facet_set = (
                    frozenset(facets)  # type: ignore[arg-type]
                    if isinstance(facets, (set, frozenset))
                    else frozenset({"output", "runs"})
                )
                if facet_set == frozenset({"code"}):
                    base = build_result(
                        "projects",
                        selected_range,
                        project_filter=project_filter,
                        facets={"code"},
                    )
                    assert base.project_stats is not None
                    varied = replace(base.project_stats, fingerprint=f"code-{end_ts}")
                    return replace(base, project_stats=varied)
                base = build_result(
                    "projects",
                    selected_range,
                    project_filter=project_filter,
                    facets={"output", "runs"},
                )
                assert base.project_stats is not None
                varied = replace(base.project_stats, fingerprint=f"primary-{end_ts}")
                return replace(base, project_stats=varied)
            return build_result(
                view,  # type: ignore[arg-type]
                selected_range,
                project_filter=project_filter,
                macro_focus=macro_focus,
            )

        def varying_code(
            selected_range: object,
            project_filter: str | None = None,
            *,
            preset: str | None = None,
        ) -> object:
            del preset
            assert isinstance(selected_range, StatsRange)
            base = build_result(
                "projects",
                selected_range,
                project_filter=project_filter,
                facets={"code"},
            )
            assert base.project_stats is not None
            return replace(
                base.project_stats, fingerprint=f"code-{selected_range.end_ts}"
            )

        monkeypatch.setattr(sp, "load_statistics_view", varying_load)
        monkeypatch.setattr(sp, "_load_project_code_stats", varying_code)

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
        painted_facets: list[frozenset[str]] = []
        orig_paint_view = pane._paint_current_view

        def recording_paint() -> None:
            result = pane._last_result
            if result is not None and result.project_stats is not None:
                painted_facets.append(result.project_stats.facets)
            orig_paint_view()

        monkeypatch.setattr(pane, "_paint_current_view", recording_paint)

        pane._start_load()
        await wait_statistics_settled(page, pane)

        assert loading_calls == []
        assert painted_facets, "expected at least one repaint on revalidation"
        for facets in painted_facets:
            assert "code" in facets
        assert pane._last_result is not None
        assert pane._last_result.selected_range.end_ts == old_end + 30  # type: ignore[attr-defined]
        assert pane._last_result.project_stats is not None  # type: ignore[attr-defined]
        assert pane._last_result.project_stats.fingerprint == f"primary-{old_end + 30}"  # type: ignore[attr-defined]
        assert pane._code_complete is True


async def test_user_range_change_still_paints_loading(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    patch_center(monkeypatch, [])

    async with AcePage() as page:
        _modal, pane = await open_statistics(page)
        pane._set_view("projects")
        await wait_statistics_settled(page, pane)

        loading_calls: list[bool] = []
        orig_loading = pane._paint_loading
        monkeypatch.setattr(
            pane, "_paint_loading", lambda: (loading_calls.append(True), orig_loading())
        )
        monkeypatch.setattr(pane, "_schedule_load", pane._start_load)

        pane.action_cycle_range()
        await page.wait_for(lambda _state: not pane._loading, timeout=30.0)
        assert loading_calls, "user range change must paint loading"


async def test_blocked_projects_range_change_does_not_paint_stale_body(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[tuple[str, object]] = []
    patch_center(monkeypatch, calls)
    started = threading.Event()
    release = threading.Event()

    def load(
        view: str,
        selected_range: object,
        project_filter: str | None = None,
        macro_focus: str | None = None,
        **kwargs: object,
    ) -> StatisticsViewData:
        del kwargs
        assert isinstance(selected_range, StatsRange)
        calls.append((view, selected_range))
        if selected_range.display_label == "Last 30 days":
            started.set()
            assert release.wait(timeout=5.0)
        loaded = build_result(
            view,  # type: ignore[arg-type]
            selected_range,
            project_filter=project_filter,
            macro_focus=macro_focus,
        )
        if loaded.project_stats is None:
            return loaded
        return replace(
            loaded,
            project_stats=replace(
                loaded.project_stats,
                fingerprint=f"primary-{selected_range.end_ts}",
            ),
        )

    try:
        async with AcePage() as page:
            _modal, pane = await open_statistics(page)
            pane._set_view("projects")
            await wait_statistics_settled(page, pane)
            seven_day_identity = pane._selection_identity()
            monkeypatch.setattr(sp, "load_statistics_view", load)

            pane.action_cycle_range()
            pane._paint_current_view()
            pane._repaint_loaded_view_after_layout()

            body = render_plain(pane.query_one("#statistics-body", Static).content)
            assert "Loading statistics" in body
            assert pane._range.display_label == "Last 30 days"
            assert pane._painted_identity == seven_day_identity
            assert pane._painted_identity != pane._selection_identity()
            assert pane._last_result is not None
            assert pane._last_result.selected_range.display_label == "Last 7 days"

            await page.wait_for(lambda _state: started.is_set())
            release.set()
            await wait_statistics_settled(page, pane)

            assert pane._last_result is not None
            assert pane._last_result.selected_range.display_label == "Last 30 days"
            assert pane._painted_identity == pane._selection_identity()
            pane._paint_current_view()
            assert pane._last_result.selected_range.display_label == "Last 30 days"
    finally:
        release.set()
