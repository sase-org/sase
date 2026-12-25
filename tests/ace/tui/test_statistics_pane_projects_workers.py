"""Code-worker lifecycle, error retention, and ref-conflict coverage for Projects statistics."""

from __future__ import annotations

import threading
from dataclasses import replace
from types import SimpleNamespace

import pytest
from textual.worker import WorkerState

from sase.ace.testing import AcePage
from sase.ace.tui.modals import statistics_pane as sp
from sase.ace.tui.modals._statistics_pane_load import StatisticsLoadResult
from sase.ace.tui.modals.statistics_pane import StatisticsPane
from sase.stats.loader import StatisticsViewData

from tests.ace.tui._statistics_pane_helpers import (
    open_statistics,
    patch_center,
    render_plain,
    result as build_result,
)
from tests.stats._project_render_fixtures import all_projects_view


async def test_projects_paints_output_while_code_worker_is_blocked(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[tuple[str, object]] = []
    started = threading.Event()
    release = threading.Event()
    patch_center(monkeypatch, [])

    def load(
        view: str,
        selected_range: object,
        project_filter: str | None = None,
        macro_focus: str | None = None,
        **kwargs: object,
    ) -> StatisticsViewData:
        del macro_focus
        facets = kwargs.get("facets")
        calls.append((view, facets))
        return build_result(
            view,  # type: ignore[arg-type]
            selected_range,  # type: ignore[arg-type]
            project_filter=project_filter,
            facets=(
                set(facets)  # type: ignore[arg-type]
                if isinstance(facets, (set, frozenset))
                else {"output", "runs"}
            ),
        )

    def load_code(
        selected_range: object,
        project_filter: str | None = None,
        *,
        preset: str | None = None,
    ) -> object:
        del preset
        started.set()
        assert release.wait(timeout=5.0)
        result = build_result(
            "projects",
            selected_range,  # type: ignore[arg-type]
            project_filter=project_filter,
            facets={"code"},
        )
        assert result.project_stats is not None
        return result.project_stats

    monkeypatch.setattr(sp, "load_statistics_view", load)
    monkeypatch.setattr(sp, "_load_project_code_stats", load_code)

    try:
        async with AcePage() as page:
            _, pane = await open_statistics(page)
            pane._set_view("projects")
            await page.wait_for(lambda _state: started.is_set())
            assert pane._last_result is not None
            assert pane._last_result.project_stats is not None
            assert pane._code_complete is False
            rendered = render_plain(pane._projects_renderable(pane._last_result))
            assert "measuring code…" in rendered
            release.set()
            await page.wait_for(lambda _state: pane._code_complete)
            assert pane._last_result.project_stats is not None
            assert "code" in pane._last_result.project_stats.facets
            assert "measuring code…" not in render_plain(
                pane._projects_renderable(pane._last_result)
            )
    finally:
        release.set()


def test_late_code_result_from_an_old_generation_is_ignored() -> None:
    pane = StatisticsPane(auto_load=False)
    pane._view = "projects"
    pane._load_generation = 2
    pane._last_result = build_result("projects", pane._range, facets={"output", "runs"})
    pane._code_complete = False
    stale = StatisticsLoadResult(
        generation=1,
        kind="code",
        payload=all_projects_view(facets={"code"}),
    )
    worker = SimpleNamespace(result=stale, error=None)
    pane._code_worker = worker  # type: ignore[assignment]

    pane.on_worker_state_changed(
        SimpleNamespace(worker=worker, state=WorkerState.SUCCESS)  # type: ignore[arg-type]
    )

    assert pane._code_complete is False
    assert pane._last_result.project_stats is not None
    assert "code" not in pane._last_result.project_stats.facets


def test_code_failure_keeps_output_and_ends_measuring() -> None:
    pane = StatisticsPane(auto_load=False)
    pane._view = "projects"
    pane._last_result = build_result("projects", pane._range, facets={"output", "runs"})
    pane._code_complete = False
    worker = SimpleNamespace(result=None, error=RuntimeError("tokei missing"))
    pane._code_worker = worker  # type: ignore[assignment]

    pane.on_worker_state_changed(
        SimpleNamespace(worker=worker, state=WorkerState.ERROR)  # type: ignore[arg-type]
    )

    assert pane._code_complete is True
    assert pane._last_result is not None
    assert pane._last_result.project_stats is not None
    assert pane._last_result.project_stats.projects[0].output is not None
    assert "code" in pane._last_result.project_stats.facets
    assert "measuring code…" not in render_plain(
        pane._projects_renderable(pane._last_result)
    )
    assert "tokei missing" in pane._last_error


def test_failed_refresh_retains_the_last_good_projects_report() -> None:
    pane = StatisticsPane(auto_load=False)
    pane._view = "projects"
    good = build_result("projects", pane._range)
    pane._last_result = good
    pane._load_generation = 1
    worker = SimpleNamespace(
        result=StatisticsLoadResult(1, "primary", good),
        error=RuntimeError("store unavailable"),
    )
    pane._worker = worker  # type: ignore[assignment]

    pane.on_worker_state_changed(
        SimpleNamespace(worker=worker, state=WorkerState.ERROR)  # type: ignore[arg-type]
    )

    assert pane._last_result is good
    assert pane._stale_at is not None
    assert "stale ·" in pane._status_text().plain
    assert "load failed" in pane._status_text().plain


def test_load_project_code_stats_is_the_visual_seam() -> None:
    assert callable(sp._load_project_code_stats)


def _with_ref_commit(report: object, commit: str) -> object:
    projects = tuple(
        replace(
            project,
            repos=tuple(
                replace(repo, ref=replace(repo.ref, commit=commit))
                if repo.ref is not None
                else repo
                for repo in project.repos
            ),
        )
        for project in report.projects  # type: ignore[attr-defined]
    )
    return replace(report, projects=projects)  # type: ignore[arg-type]


def test_refs_conflict_keeps_painted_until_fresh_code(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    pane = StatisticsPane(auto_load=False)
    pane._view = "projects"
    old_range = pane._range
    settled_base = build_result("projects", old_range)
    assert settled_base.project_stats is not None
    settled_report = replace(settled_base.project_stats, fingerprint="primary-old")
    settled = replace(settled_base, project_stats=settled_report)
    pane._last_result = settled
    pane._painted_identity = pane._selection_identity()
    pane._primary_fingerprint = "primary-old"
    pane._code_fingerprint = "code-old"
    pane._code_complete = True
    pane._load_generation = 1

    new_range = old_range._replace(
        start_ts=old_range.start_ts + 30,
        end_ts=old_range.end_ts + 30,
    )
    pane._range = new_range
    fresh_base = build_result("projects", new_range, facets={"output", "runs"})
    assert fresh_base.project_stats is not None
    fresh_refs = _with_ref_commit(fresh_base.project_stats, "b" * 40)
    fresh_report = replace(fresh_refs, fingerprint="primary-new")  # type: ignore[arg-type]
    fresh = replace(fresh_base, project_stats=fresh_report)
    pane._load_generation = 2
    pane._inflight_identity = pane._selection_identity()

    paints: list[object] = []
    orig_paint = pane._paint_current_view
    monkeypatch.setattr(
        pane, "_paint_current_view", lambda: (paints.append(True), orig_paint())
    )
    monkeypatch.setattr(pane, "_cache_filter_options", lambda _result: None)
    monkeypatch.setattr(pane, "_update_heading", lambda: None)
    monkeypatch.setattr(pane, "_start_code_load", lambda _generation: None)
    monkeypatch.setattr(pane, "call_after_refresh", lambda _callback: None)

    pane._on_primary_success(StatisticsLoadResult(2, "primary", fresh))

    assert pane._last_result is settled
    assert pane._unmerged_primary is not None
    assert paints == []

    code_base = build_result("projects", new_range, facets={"code"})
    assert code_base.project_stats is not None
    code_refs = _with_ref_commit(code_base.project_stats, "b" * 40)
    code_report = replace(code_refs, fingerprint="code-new")  # type: ignore[arg-type]

    pane._apply_code_result(code_report)  # type: ignore[arg-type]

    assert len(paints) == 1
    assert pane._last_result is not None
    assert pane._last_result.selected_range == new_range  # type: ignore[attr-defined]
    assert pane._last_result.project_stats is not None  # type: ignore[attr-defined]
    assert pane._last_result.project_stats.fingerprint == "primary-new"  # type: ignore[attr-defined]
    assert "code" in pane._last_result.project_stats.facets  # type: ignore[attr-defined]
    assert pane._unmerged_primary is None
    assert pane._code_complete is True
