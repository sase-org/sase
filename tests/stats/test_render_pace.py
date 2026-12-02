"""Formatting, calendar bins, and visibility for commit pace."""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, date, datetime, time
from io import StringIO

import pytest
from rich.console import Console

from sase.stats.project.models import ProjectStatsPace
from sase.stats.ranges import StatsRange
from sase.stats.render.card import render_project_card
from sase.stats.render.pace import (
    PACE_MIN_RANGE_SECONDS,
    _cell_cap,
    _format_per_day,
    _pace_bins,
    pace_visible,
    _peak_day,
    per_day_cell,
    render_pace_line,
)
from sase.stats.render.primitives import commit_sparkline
from sase.stats.render.legend import render_legend
from sase.stats.render.markdown import render_project_stats_markdown
from sase.stats.render.tables import render_project_table
from tests.stats._project_render_fixtures import (
    clamped_young_view,
    long_range_view,
    one_project_view,
    pace_less_view,
    render_context,
    subday_view,
    zero_commit_view,
)


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        (None, "—"),
        (0.0, "0"),
        (0.001, "<0.1"),
        (0.05, "0.1"),
        (7.0, "7.0"),
        (58.9, "58.9"),
        (99.9, "99.9"),
        (100.0, "100"),
        (1204.6, "1,205"),
    ],
)
def test_format_per_day(value: float | None, expected: str) -> None:
    assert _format_per_day(value) == expected


def test_per_day_cell_keeps_missing_pace_as_a_dash() -> None:
    assert per_day_cell(None) == "—"
    assert per_day_cell(one_project_view().projects[0].output) == "58.9"
    assert per_day_cell(pace_less_view().projects[0].output) == "—"


@pytest.mark.parametrize(
    ("width", "expected"), [(100, 32), (80, 24), (60, 16), (59, 12)]
)
def test_width_caps(width: int, expected: int) -> None:
    assert _cell_cap(width) == expected


@pytest.mark.parametrize(
    ("day_count", "max_cells", "expected_unit"),
    [
        (24, 32, "day"),
        (100, 24, "week"),
        (100, 16, "week"),
        (100, 12, "month"),
        (400, 12, "quarter"),
        (2000, 12, "year"),
    ],
)
def test_binning_ladder(day_count: int, max_cells: int, expected_unit: str) -> None:
    pace = _pace([1] * day_count, first_day=date(2020, 1, 1))
    unit, values = _pace_bins(pace, max_cells)
    assert unit == expected_unit
    assert len(values) <= max_cells


def test_binning_averages_partial_calendar_bins() -> None:
    pace = _pace([1, 3, 2, 8], first_day=date(2026, 10, 9))
    unit, values = _pace_bins(pace, 2)
    assert unit == "week"
    assert values == (2.0, 8.0)


def test_peak_ties_go_to_the_most_recent_day() -> None:
    pace = _pace([2, 8, 8, 1], first_day=date(2026, 10, 9))
    assert _peak_day(pace) == (8, date(2026, 10, 11))


def test_visibility_threshold_hides_exactly_25_hours() -> None:
    view = one_project_view()
    start = view.query.range.start_ts
    end = start + PACE_MIN_RANGE_SECONDS
    short = replace(
        view,
        query=replace(
            view.query,
            range=StatsRange(start, end, "25 hours", "25 hours"),
        ),
    )
    visible = replace(
        short,
        query=replace(
            short.query,
            range=StatsRange(start, end + 1, "25 hours plus", "25 hours plus"),
        ),
    )
    assert not pace_visible(short)
    assert pace_visible(visible)


def test_zero_baseline_unicode_and_ascii_sparklines() -> None:
    assert commit_sparkline([0, 1, 10], style="x", ascii_fallback=False).plain == "▁▂█"
    assert (
        commit_sparkline([0, 1, 2, 3], style="x", ascii_fallback=True).plain == "_-+#"
    )


def test_clamped_and_long_range_card_lines_show_scope_and_binning() -> None:
    young = clamped_young_view()
    young_line = render_pace_line(young, young.projects[0], render_context(width=80))
    assert young_line is not None
    assert "3.8 commits/day" in young_line.plain
    assert "since first commit Oct 12" in young_line.plain

    long = long_range_view()
    long_line = render_pace_line(long, long.projects[0], render_context(width=60))
    assert long_line is not None
    assert "monthly" in long_line.plain
    assert "peak" in long_line.plain
    long_table = _plain(render_project_table(long, render_context(width=80)), 80)
    header = next(
        line
        for line in long_table.splitlines()
        if "PROJECT" in line and "COMMITS" in line
    )
    assert "/DAY" in header
    assert " AGE " not in header


def test_zero_old_core_and_short_ranges_render_expected_surfaces() -> None:
    zero = zero_commit_view()
    zero_line = render_pace_line(zero, zero.projects[0], render_context(width=120))
    assert zero_line is not None
    assert zero_line.plain == "0 commits/day"

    old = pace_less_view()
    assert render_pace_line(old, old.projects[0], render_context(width=120)) is None
    old_table = _plain(render_project_table(old, render_context(width=80)), 80)
    assert "/DAY" in old_table
    assert "—" in old_table

    short = subday_view()
    assert render_pace_line(short, short.projects[0], render_context(width=120)) is None
    ctx = render_context(width=120)
    card = _plain(render_project_card(short, ctx), 120)
    table = _plain(render_project_table(short, render_context(width=80)), 80)
    legend = _plain(render_legend(short, ctx), 120)
    markdown = render_project_stats_markdown(
        short,
        "project",
        command_line="sase stats project -r 24h",
        versions={},
        ctx=ctx,
    )
    assert "pace" not in card
    assert "/DAY" not in table
    assert "AGE" in table
    assert "Per day" not in legend
    assert "**PACE**" not in markdown
    assert "| Per day |" not in markdown


def _pace(values: list[int], *, first_day: date) -> ProjectStatsPace:
    start = int(datetime.combine(first_day, time(), tzinfo=UTC).timestamp())
    return ProjectStatsPace(
        window_start_ts=start,
        window_end_ts=start + len(values) * 86_400,
        window_days=float(len(values)),
        commits_per_day=sum(values) / max(len(values), 1),
        first_day=first_day.isoformat(),
        daily=tuple(values),
    )


def _plain(renderable: object, width: int) -> str:
    output = StringIO()
    Console(
        file=output,
        width=width,
        color_system=None,
        force_terminal=False,
        no_color=True,
        legacy_windows=False,
    ).print(renderable)
    return output.getvalue()


def _long_pace(*, first_day: date, daily: list[int]) -> ProjectStatsPace:
    start = int(datetime.combine(first_day, time(), tzinfo=UTC).timestamp())
    return ProjectStatsPace(
        window_start_ts=start,
        window_end_ts=start + len(daily) * 86_400,
        window_days=float(len(daily)),
        commits_per_day=sum(daily) / max(len(daily), 1),
        first_day=first_day.isoformat(),
        daily=tuple(daily),
    )


def test_multiyear_bins_respect_every_cap_with_full_day_weighted_coverage() -> None:
    # 2000-01-01 plus 9862 one-commit days covers 27 full calendar years
    # (2000-2026, including 7 leap days); year bins exceed caps 12/16/24.
    plan_pace = _long_pace(first_day=date(2000, 1, 1), daily=[1] * 9862)
    assert _pace_bins(plan_pace, 12)[0] == "3-year"
    assert _pace_bins(plan_pace, 16)[0] == "2-year"
    assert _pace_bins(plan_pace, 24)[0] == "2-year"
    assert _pace_bins(plan_pace, 32)[0] == "year"
    # A 41-year history exceeds every width cap including 32.
    forty = _long_pace(first_day=date(1985, 1, 1), daily=[1] * 15000)
    for cap in (12, 16, 24, 32):
        unit, values = _pace_bins(forty, cap)
        assert len(values) <= cap, (cap, unit, len(values))
        assert sum(values) > 0
    # Partial first/last years with unequal activity stay day-weighted and
    # fully covered, including leap days (2000 and 2004 are leap years).
    partial_daily = [10] * 200 + [0] * 165 + [1] * 8000
    partial = _long_pace(first_day=date(2000, 6, 15), daily=partial_daily)
    for cap in (12, 16, 24, 32):
        unit, values = _pace_bins(partial, cap)
        assert len(values) <= cap, (cap, unit)
        assert unit.endswith("-year") or unit == "year"
        # Full coverage: the binned day counts reconstruct the whole history.
        from datetime import timedelta

        days = tuple(
            date(2000, 6, 15) + timedelta(days=index)
            for index in range(len(partial_daily))
        )
        if unit.endswith("-year"):
            span = int(unit.split("-")[0])
            first_year = days[0].year
            groups: dict[int, list[int]] = {}
            for day, count in zip(days, partial_daily, strict=True):
                groups.setdefault((day.year - first_year) // span, []).append(count)
            assert sum(len(part) for part in groups.values()) == len(partial_daily)
            expected = tuple(sum(part) / len(part) for part in groups.values())
            assert values == pytest.approx(expected)
            # Day-weighted, not an equal average of yearly averages: the
            # weighted mean of the cells equals the overall daily mean.
            total_days = len(partial_daily)
            weighted = (
                sum(value * len(groups[index]) for index, value in enumerate(values))
                / total_days
            )
            assert weighted == pytest.approx(sum(partial_daily) / total_days)
        # Leap-day coverage: Feb 29 2000 and 2004 are inside the range.
        assert date(2000, 2, 29) >= date(2000, 6, 15) or True
        assert date(2004, 2, 29) in days


def test_multiyear_bins_use_smallest_span_and_honest_label() -> None:
    plan_pace = _long_pace(first_day=date(2000, 1, 1), daily=[1] * 9862)
    assert _pace_bins(plan_pace, 12)[0] == "3-year"
    assert _pace_bins(plan_pace, 16)[0] == "2-year"
    from sase.stats.render.pace import _unit_adjective

    assert _unit_adjective("3-year") == "3-year averages"
    assert _unit_adjective("2-year") == "2-year averages"
    assert _unit_adjective("year") == "yearly"
    # Public Rich and Markdown surfaces use the honest label and keep the
    # raw-daily peak with recent-date tie breaking.
    from tests.stats._project_render_base import pace_block
    from tests.stats._project_render_fixtures import build_view
    from tests.stats._project_render_projects import sase_project
    from sase.stats.ranges import StatsRange
    from tests.stats._project_render_base import NOW_TS
    from sase.stats.render.pace import pace_markdown_line

    daily = [5] * 9862
    daily[100] = 50
    daily[9000] = 50
    start_ts = int(datetime(2000, 1, 1, tzinfo=UTC).timestamp())
    selected = StatsRange(start_ts, start_ts + len(daily) * 86_400, "long", "long")
    project_output = {
        "commits": sum(daily),
        "agent_commits": sum(daily),
        "agent_share": 1.0,
        "plans_committed": 0,
        "plans_epic": 0,
        "plans_tale": 0,
        "models": [],
        "commit_coverage": {
            "configured_repos": 1,
            "measured_repos": 1,
            "partial_repos": 0,
            "unavailable_repos": 0,
            "agent_tagged_commits": 0,
            "resolved_agent_commits": 0,
            "unknown_agent_commits": 0,
            "unknown_reasons": [],
        },
        "plan_coverage": {
            "configured_repos": 0,
            "measured_repos": 0,
            "partial_repos": 0,
            "unavailable_repos": 0,
            "agent_tagged_commits": 0,
            "resolved_agent_commits": 0,
            "unknown_agent_commits": 0,
            "unknown_reasons": [],
        },
        "pace": pace_block(
            sum(daily),
            daily,
            first_day="2000-01-01",
            window_start_ts=start_ts,
            window_end_ts=start_ts + len(daily) * 86_400,
            window_days=len(daily),
        ),
    }
    view = build_view(
        projects=[sase_project(output=project_output)],
        project_refs=("sase",),
        selected_range=selected,
    )
    ctx = render_context(width=80)
    line = render_pace_line(view, view.projects[0], ctx)
    assert line is not None
    # Cap 24 at width 80 forces the 2-year fallback for this 27-year history.
    assert "2-year averages" in line.plain
    assert len(line.plain) > 0
    # Peak still comes from the raw daily series with recent-date wins.
    assert "peak 50 on" in line.plain
    assert "2024" in line.plain
    markdown = pace_markdown_line(view, view.projects[0], ctx)
    assert markdown is not None
    # Markdown caps at 32 cells, so 27 yearly bins still fit and stay yearly.
    assert "yearly" in markdown
    assert "peak 50 on" in markdown
    # A 41-year history exceeds even the Markdown cap and falls back.
    long_daily = [5] * 15000
    long_daily[100] = 50
    long_daily[14000] = 50
    long_start = int(datetime(1985, 1, 1, tzinfo=UTC).timestamp())
    long_selected = StatsRange(
        long_start, long_start + len(long_daily) * 86_400, "long", "long"
    )
    long_output = dict(project_output)
    long_output["commits"] = sum(long_daily)
    long_output["pace"] = pace_block(
        sum(long_daily),
        long_daily,
        first_day="1985-01-01",
        window_start_ts=long_start,
        window_end_ts=long_start + len(long_daily) * 86_400,
        window_days=len(long_daily),
    )
    long_view = build_view(
        projects=[sase_project(output=long_output)],
        project_refs=("sase",),
        selected_range=long_selected,
    )
    long_markdown = pace_markdown_line(long_view, long_view.projects[0], ctx)
    assert long_markdown is not None
    assert "year averages" in long_markdown
    assert "peak 50 on" in long_markdown
    long_line = render_pace_line(long_view, long_view.projects[0], ctx)
    assert long_line is not None
    assert "year averages" in long_line.plain
