"""Grouping, scope, merge, and rendering coverage for Projects statistics."""

from __future__ import annotations

from dataclasses import replace

import pytest

from sase.ace.tui.modals.statistics_pane import StatisticsPane
from sase.ace.tui.modals.statistics_pane_project_merge import merge_project_code_stats
from sase.stats.loader import StatisticsViewData
from sase.stats.registry import PROJECTS_GROUP_ORDER
from sase.stats.render.compose import render_project_stats
from sase.stats.render.context import RenderContext

from tests.ace.tui._statistics_pane_helpers import (
    render_plain,
    result as build_result,
)
from tests.stats._project_render_fixtures import (
    MACHINE,
    NOW,
    TZ,
    all_projects_view,
    one_project_view,
    with_freshness,
)


def test_one_project_scope_defaults_to_model_and_skips_project_when_cycling() -> None:
    pane = StatisticsPane(auto_load=False)
    pane._view = "projects"
    pane._project_filter = "sase"
    pane._last_result = build_result("projects", pane._range, project_filter="sase")
    pane._projects_group_by = "project"

    assert pane._effective_projects_group_by() == "model"
    assert pane._projects_group_cycle_order() == ("repo", "language", "model", "patch")

    pane.action_cycle_group()
    assert pane._projects_group_by == "patch"
    pane.action_cycle_group()
    assert pane._projects_group_by == "repo"
    pane.action_cycle_group()
    assert pane._projects_group_by == "language"
    pane.action_cycle_group()
    assert pane._projects_group_by == "model"


def test_several_projects_cycle_every_grouping_without_loading(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    pane = StatisticsPane(auto_load=False)
    pane._view = "projects"
    pane._last_result = build_result("projects", pane._range)
    scheduled: list[bool] = []
    monkeypatch.setattr(pane, "_schedule_load", lambda: scheduled.append(True))
    monkeypatch.setattr(pane, "_paint_current_view", lambda: None)

    seen: list[str] = []
    for _ in PROJECTS_GROUP_ORDER:
        pane.action_cycle_group()
        seen.append(pane._projects_group_by)

    assert seen == ["repo", "language", "model", "patch", "project"]
    assert scheduled == []


def test_zero_run_project_is_not_an_empty_state() -> None:
    pane = StatisticsPane(auto_load=False)
    pane._view = "projects"
    report = all_projects_view()
    project = report.projects[0]
    assert project.runs is not None
    zeroed = replace(
        report,
        projects=(
            replace(
                project,
                runs=replace(project.runs, runs=0, completed=0, failed=0),
            ),
        ),
    )
    result = StatisticsViewData(
        view="projects",
        selected_range=pane._range,
        generated_at=NOW.timestamp(),
        project_stats=zeroed,
    )
    pane._last_result = result

    assert pane._current_view_is_empty(result) is False


def test_merge_keeps_output_and_matches_projects_by_key() -> None:
    primary = all_projects_view(facets={"output", "runs"})
    code = all_projects_view(facets={"code"})
    reordered = replace(code, projects=tuple(reversed(code.projects)))

    merged = merge_project_code_stats(primary, reordered)

    assert merged is not None
    assert [project.key for project in merged.projects] == [
        project.key for project in primary.projects
    ]
    assert merged.projects[0].output == primary.projects[0].output
    assert merged.projects[0].code == reordered.projects[-1].code
    assert "code" in merged.facets
    assert "output" in merged.facets
    assert merged.repo_checks == primary.repo_checks != ()
    assert merged.freshness is None

    checked = with_freshness(primary, "confirmed")
    remerged = merge_project_code_stats(checked, reordered)
    assert remerged is not None
    assert remerged.freshness == checked.freshness


def test_compact_and_stacked_projects_renders_match_shared_compose() -> None:
    pane = StatisticsPane(auto_load=False)
    report = one_project_view()
    result = StatisticsViewData(
        view="projects",
        selected_range=pane._range,
        generated_at=NOW.timestamp(),
        project_filter="sase",
        project_stats=report,
    )
    pane._last_result = result
    pane._project_filter = "sase"
    pane._projects_group_by = "model"
    for width in (50, 80, 120):
        pane._projects_body_width = lambda width=width: width  # type: ignore[method-assign]
        ctx = RenderContext(
            width=width,
            color=True,
            unicode=True,
            now=NOW,
            timezone=TZ,
            machine=MACHINE,
        )
        rendered = render_plain(pane._projects_renderable(result))
        assert rendered == render_plain(render_project_stats(report, "model", ctx))
        assert "by repo" in rendered
        assert "sase-core" in rendered


def test_projects_pane_renders_by_language_with_repo_names() -> None:
    pane = StatisticsPane(auto_load=False)
    report = one_project_view()
    result = StatisticsViewData(
        view="projects",
        selected_range=pane._range,
        generated_at=NOW.timestamp(),
        project_filter="sase",
        project_stats=report,
    )
    pane._last_result = result
    pane._project_filter = "sase"
    pane._projects_group_by = "language"
    pane._projects_body_width = lambda: 120  # type: ignore[method-assign]
    rendered = render_plain(pane._projects_renderable(result))
    assert "BY LANGUAGE" in rendered
    for name in ("sase", "sase-core", "sase-telegram", "sase-nvim"):
        assert name in rendered


def test_language_grouping_while_pending_shows_measuring_without_reload(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    pane = StatisticsPane(auto_load=False)
    pane._view = "projects"
    pane._project_filter = "sase"
    pane._last_result = build_result(
        "projects", pane._range, project_filter="sase", facets={"output", "runs"}
    )
    pane._projects_group_by = "model"
    scheduled: list[bool] = []
    monkeypatch.setattr(pane, "_schedule_load", lambda: scheduled.append(True))
    monkeypatch.setattr(pane, "_paint_current_view", lambda: None)
    pane._projects_group_by = "language"
    pane.action_cycle_group()
    # Cycling groupings never reloads; the worker seam stays on facets.
    assert scheduled == []
    assert pane._projects_group_by != "language"
    pane._projects_group_by = "language"
    rendered = render_plain(pane._projects_renderable(pane._last_result))
    assert "measuring code…" in rendered


def test_merged_code_report_produces_language_rows() -> None:
    primary = one_project_view(facets={"output", "runs"})
    code = one_project_view(facets={"code"})
    merged = merge_project_code_stats(primary, code)
    assert merged is not None
    pane = StatisticsPane(auto_load=False)
    result = StatisticsViewData(
        view="projects",
        selected_range=pane._range,
        generated_at=NOW.timestamp(),
        project_filter="sase",
        project_stats=merged,
    )
    pane._last_result = result
    pane._project_filter = "sase"
    pane._projects_group_by = "language"
    pane._projects_body_width = lambda: 120  # type: ignore[method-assign]
    rendered = render_plain(pane._projects_renderable(result))
    assert "BY LANGUAGE" in rendered
    assert "Python" in rendered
    assert "sase-core" in rendered
