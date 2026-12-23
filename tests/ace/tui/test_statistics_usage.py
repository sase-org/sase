"""End-to-end TUI coverage for Admin Center Statistics -> Usage."""

from __future__ import annotations

from dataclasses import replace
from typing import Any

import pytest
from rich.cells import cell_len
from rich.console import Console
from textual.containers import VerticalScroll
from textual.widgets import Input, Static

from sase._project_display_snapshot import ProjectDisplaySnapshot
from sase.ace.testing import AcePage
from sase.ace.tui.keymaps import load_keymap_registry
from sase.ace.tui.modals import statistics_pane as sp
from sase.ace.tui.modals.statistics_pane import StatisticsPane
from sase.ace.tui.modals.statistics_pane_data import StatisticsView, StatisticsViewData
from sase.stats.ranges import StatsRange
from sase.stats.usage.models import UsageStatsQuery, UsageStatsView
from tests.ace.tui._plugins_browser_pane_helpers import (
    _catalog,
    _patch_catalog,
    _patch_other_panes,
)
from tests.stats._usage_history_fixtures import WEEK, history_window
from tests.stats._usage_render_fixtures import BURN_NOW, usage_burn
from tests.ace.tui._statistics_pane_helpers import (
    NOW as _NOW,
    open_statistics as _open_statistics,
    render_plain as _render_plain,
    result as _result,
    scope_plain as _scope_plain,
    wait_statistics_settled as _wait_statistics_settled,
)


def _window(
    key: str,
    label: str,
    *,
    remaining: float,
    low_remaining: float,
    period_kind: str = "weekly",
    weekly_all: bool = False,
    headline: bool = False,
) -> dict[str, Any]:
    # Burn down to the low, reset, then burn to the live reading.
    window = history_window(
        (
            ((-100.0, 0.0), (-50.0, 100.0 - low_remaining)),
            ((-49.0, 0.0), (0.0, 100.0 - remaining)),
        ),
        key=key,
        label=label,
        period_kind=period_kind,
        now_ts=BURN_NOW,
    )
    window["burn"] = usage_burn("lasts" if period_kind == "weekly" else "runs_out")
    return {**window, "weekly_all": weekly_all, "headline": headline}


def _multi_provider_usage_view(
    selected_range: StatsRange,
    *,
    drilldown_provider: str | None = None,
    cold_start: bool = False,
) -> UsageStatsView:
    agy = {
        "provider": "agy",
        "headline_window_key": "gemini-weekly",
        "windows": [
            _window(
                "gemini-weekly",
                "Gemini weekly",
                remaining=80.0,
                low_remaining=55.0,
                period_kind="weekly",
                weekly_all=True,
                headline=True,
            ),
            _window(
                "gemini-5h",
                "Gemini 5h",
                remaining=15.0,
                low_remaining=10.0,
                period_kind="session",
            ),
        ],
        "events": [],
    }
    claude = {
        "provider": "claude",
        "headline_window_key": "weekly",
        "windows": [
            _window(
                "weekly",
                "Weekly all-model",
                remaining=60.0,
                low_remaining=10.0,
                period_kind="weekly",
                weekly_all=True,
                headline=True,
            ),
            _window(
                "session",
                "5-hour session",
                remaining=5.0,
                low_remaining=0.0,
                period_kind="session",
            ),
        ],
        "events": [],
    }
    codex = {
        "provider": "codex",
        "headline_window_key": "weekly",
        "windows": [
            _window(
                "weekly",
                "Weekly all-model",
                remaining=40.0,
                low_remaining=40.0,
                period_kind="weekly",
                weekly_all=True,
                headline=True,
            ),
            _window(
                "session",
                "5-hour session",
                remaining=40.0,
                low_remaining=40.0,
                period_kind="session",
            ),
        ],
        "events": [],
    }
    providers = (agy, claude, codex)
    local_activity = (
        {
            "machine": "athena",
            "totals": {"runs": 3, "completed": 2, "failed": 1},
            "projects": [
                {
                    "key": "gh_acme__widgets",
                    "label": "widgets",
                    "runs": 3,
                    "completed": 2,
                    "failed": 1,
                }
            ],
            "tokens": {"sase_llm_input_tokens_total": 1000},
        }
        if drilldown_provider
        else None
    )
    # The report's clock is pinned, so its range has to end there too.
    pinned_range = selected_range._replace(
        start_ts=int(BURN_NOW - WEEK), end_ts=int(BURN_NOW)
    )
    return UsageStatsView(
        query=UsageStatsQuery(
            range=pinned_range,
            providers=(drilldown_provider,) if drilldown_provider else (),
            group_by="weekly",
            drilldown_provider=drilldown_provider,
        ),
        providers=providers,
        range_info={},
        coverage={
            "store_exists": not cold_start,
            "history_days": 90,
            "history_started_ts": None if cold_start else 1_699_000_000,
        },
        summary={
            "tightest_now": {
                "provider": "claude",
                "window_key": "session",
                "remaining_percent": 5.0,
            },
            "lowest_in_range": {
                "provider": "claude",
                "window_key": "session",
                "low_remaining_percent": 0.0,
            },
            "fastest_burn": {
                "provider": "claude",
                "window_key": "session",
                "burned_pp": 30.0,
                "window_equivalents": 0.3,
            },
            "event_counts": {"cap_hits": 1, "anomalies": 0, "resets": 3},
            "coverage_and_events": {"history_days": 90, "cold_start": cold_start},
        },
        machine="athena",
        generated_at="2026-01-01T00:00:00+00:00",
        timezone="UTC",
        group_by="weekly",
        drilldown_provider=drilldown_provider,
        local_activity=local_activity,
        disables={
            "claude": {"provider": "claude", "mode": "hard", "expires_at": "12:00"}
        },
        eligible_providers=("agy", "claude", "codex"),
        history_only_providers=(),
        display_snapshot=ProjectDisplaySnapshot({"gh_acme__widgets": "widgets"}),
        data={},
    )


def _patch_usage_center(
    monkeypatch: pytest.MonkeyPatch,
    calls: list[tuple[StatisticsView, str | None, str | None]],
    *,
    cold_start: bool = False,
) -> None:
    _patch_other_panes(monkeypatch)
    _patch_catalog(monkeypatch, catalog=_catalog())

    def load(
        view: StatisticsView,
        selected_range: StatsRange,
        project_filter: str | None = None,
        macro_focus: str | None = None,
        perf_group_by: str = "subsystem",
        **kwargs: Any,
    ) -> StatisticsViewData:
        del perf_group_by
        drilldown = kwargs.get("usage_drilldown_provider")
        calls.append((view, project_filter, drilldown))
        if view == "usage":
            usage = _multi_provider_usage_view(
                selected_range,
                drilldown_provider=drilldown,
                cold_start=cold_start,
            )
            return StatisticsViewData(
                view="usage",
                selected_range=selected_range,
                generated_at=_NOW,
                views=None,
                project_filter=None,
                macro_focus=macro_focus,
                project_display_snapshot=usage.display_snapshot,
                usage_stats=usage,
            )
        return _result(
            view,
            selected_range,
            project_filter=project_filter,
            macro_focus=macro_focus,
            project_display_snapshot=ProjectDisplaySnapshot(
                {"gh_acme__widgets": "widgets", "sase": "SASE", "core": "Core"}
            ),
            footprint_lens=str(kwargs.get("footprint_lens", "map")),
            footprint_actor=str(kwargs.get("footprint_actor", "you")),
            footprint_area=kwargs.get("footprint_area"),
        )

    monkeypatch.setattr(sp, "load_statistics_view", load)


async def test_picker_brackets_and_digit_shortcuts_for_usage(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[tuple[StatisticsView, str | None, str | None]] = []
    _patch_usage_center(monkeypatch, calls)

    async with AcePage() as page:
        _, pane = await _open_statistics(page)

        # v u Enter opens the 10th view (Usage).
        await page.press("v")
        await page.expect_modal("StatisticsViewPickerModal")
        await page.press("u", "enter")
        await page.wait_for(lambda _state: pane._view == "usage")
        await _wait_statistics_settled(page, pane)
        assert pane._view_position_text().plain == "10/10"

        # ] wraps Usage -> Overview, and [ wraps Overview -> Usage.
        await page.press("right_square_bracket")
        await page.wait_for(lambda _state: pane._view == "overview")
        await _wait_statistics_settled(page, pane)
        await page.press("left_square_bracket")
        await page.wait_for(lambda _state: pane._view == "usage")
        await _wait_statistics_settled(page, pane)

        # v0 / 0 remains a no-op in the empty picker; 1-9 stay intact.
        await page.press("v")
        await page.expect_modal("StatisticsViewPickerModal")
        await page.press("0")
        await page.pause()
        await page.expect_modal("StatisticsViewPickerModal")
        await page.press("4")
        await page.wait_for(lambda _state: pane._view == "providers")


async def test_usage_in_memory_navigation_drilldown_click_and_resize(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[tuple[StatisticsView, str | None, str | None]] = []
    _patch_usage_center(monkeypatch, calls)

    async with AcePage(size=(120, 40)) as page:
        _, pane = await _open_statistics(page)
        pane._set_view("usage")
        await _wait_statistics_settled(page, pane)
        overview_calls = len(calls)

        # Default lens is weekly; initial selected provider is the first one ("agy").
        assert pane._usage_group_by == "weekly"
        assert pane._effective_usage_selected_provider() == "agy"
        assert "Usage · Weekly Windows" in _scope_plain(pane, "group")

        # g cycles weekly -> session -> all -> weekly with zero SQLite reloads.
        await page.press("g")
        assert pane._usage_group_by == "session"
        assert "Usage · Session Windows" in _scope_plain(pane, "group")
        await page.press("g")
        assert pane._usage_group_by == "all"
        assert "Usage · All Windows" in _scope_plain(pane, "group")
        await page.press("g")
        assert pane._usage_group_by == "weekly"
        assert len(calls) == overview_calls

        # j/k move selection by stable provider ID with zero loader calls.
        await page.press("j")
        assert pane._usage_selected_provider == "claude"
        await page.press("j")
        assert pane._usage_selected_provider == "codex"
        await page.press("k")
        assert pane._usage_selected_provider == "claude"
        assert len(calls) == overview_calls

        # Resize repaints in-memory without reloading.
        await page._pilot.resize_terminal(56, 30)
        await page._pilot.pause()
        assert pane._usage_last_painted_width is not None
        assert pane._usage_last_painted_width < 60
        assert len(calls) == overview_calls
        await page._pilot.resize_terminal(120, 40)
        await page._pilot.pause()
        assert len(calls) == overview_calls

        # Scroll down, then Enter drills into claude and selects lowest Low ("session").
        scroll = pane.query_one("#statistics-body-scroll", VerticalScroll)
        scroll.scroll_to(y=2.0, animate=False)
        await page._pilot.pause()
        saved_scroll = float(scroll.scroll_y)
        assert saved_scroll > 0.0
        await page.press("enter")
        await page.wait_for(
            lambda _state: (
                pane._usage_drilldown_provider == "claude"
                and pane._last_result is not None
                and pane._last_result.usage_stats is not None
                and pane._last_result.usage_stats.drilldown_provider == "claude"
                and not pane._loading
            )
        )
        assert len(calls) == overview_calls + 1
        assert calls[-1][2] == "claude"
        assert pane._usage_focused_window == "session"
        assert "backspace  Provider 🎭 claude" in _scope_plain(pane, "group")
        drill_calls = len(calls)
        drill_plain = _render_plain(pane._usage_renderable(pane._last_result))
        assert "Local activity on athena (correlation, not billing)" in drill_plain
        assert "widgets" in drill_plain

        # j/k in Drilldown switches focused window in-memory with zero reloads,
        # and the burn story follows the focused window.
        assert "24h 19%/day" in drill_plain
        assert "empty in 3.4d" in drill_plain
        await page.press("j")
        assert pane._usage_focused_window == "weekly"
        weekly_plain = _render_plain(pane._usage_renderable(pane._last_result))
        assert "24h 11%/day" in weekly_plain
        assert "24h 19%/day" not in weekly_plain
        assert "43% left at the reset" in weekly_plain
        await page.press("k")
        assert pane._usage_focused_window == "session"
        assert len(calls) == drill_calls

        # Backspace returns to Overview with zero extra loader calls and restores state.
        await page.press("backspace")
        await page.pause()
        assert pane._usage_drilldown_provider is None
        assert pane._usage_selected_provider == "claude"
        assert len(calls) == drill_calls
        assert float(scroll.scroll_y) == pytest.approx(saved_scroll)

        # Clicking a provider row (codex) opens Drilldown, defaulting ties to headline ("weekly").
        scroll.scroll_to(y=0.0, animate=False)
        await page._pilot.pause()
        body = pane.query_one("#statistics-body", Static)
        body_lines = _widget_plain(body).splitlines()
        codex_row_y = next(
            idx for idx, line in enumerate(body_lines) if "codex" in line
        )
        codex_row_x = cell_len(body_lines[codex_row_y].split("codex", 1)[0]) + 1
        scroll.scroll_to(y=max(0, codex_row_y - 4), animate=False)
        await page._pilot.pause()
        await page._pilot.click(body, offset=(codex_row_x, codex_row_y))
        await page.wait_for(
            lambda _state: (
                pane._usage_drilldown_provider == "codex"
                and pane._last_result is not None
                and pane._last_result.usage_stats is not None
                and pane._last_result.usage_stats.drilldown_provider == "codex"
                and not pane._loading
            )
        )
        assert pane._usage_focused_window == "weekly"

        # Clicking a window row ("5-hour session") focuses it in-memory.
        drill_lines = _widget_plain(body).splitlines()
        session_row_y = next(
            idx for idx, line in enumerate(drill_lines) if "5-hour session" in line
        )
        session_row_x = (
            cell_len(drill_lines[session_row_y].split("5-hour session", 1)[0]) + 1
        )
        scroll.scroll_to(y=max(0, session_row_y - 4), animate=False)
        await page._pilot.pause()
        before_click_calls = len(calls)
        await page._pilot.click(body, offset=(session_row_x, session_row_y))
        await page.pause()
        assert pane._usage_focused_window == "session"
        assert len(calls) == before_click_calls


def _widget_plain(widget: Static) -> str:
    width = max(1, int(widget.size.width or 120))
    console = Console(width=width, color_system=None)
    lines = console.render_lines(
        widget.content, console.options.update_width(width), pad=False
    )
    return "\n".join("".join(seg.text for seg in line) for line in lines)


async def test_clicking_a_chart_opens_its_provider(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[tuple[StatisticsView, str | None, str | None]] = []
    _patch_usage_center(monkeypatch, calls)

    async with AcePage(size=(120, 40)) as page:
        _, pane = await _open_statistics(page)
        pane._set_view("usage")
        await _wait_statistics_settled(page, pane)
        assert pane._effective_usage_selected_provider() == "agy"

        body = pane.query_one("#statistics-body", Static)
        lines = _widget_plain(body).splitlines()
        name_row = next(idx for idx, line in enumerate(lines) if "claude" in line)
        # The chart's floor row has no text of its own to click.
        chart_row = name_row + 3
        chart_x = cell_len(lines[chart_row].split("█", 1)[0]) + 1
        assert not lines[chart_row][:chart_x].strip("█ ")

        scroll = pane.query_one("#statistics-body-scroll", VerticalScroll)
        scroll.scroll_to(y=max(0, chart_row - 4), animate=False)
        await page._pilot.pause()
        await page._pilot.click(body, offset=(chart_x, chart_row))
        await page.wait_for(
            lambda _state: (
                pane._usage_drilldown_provider == "claude"
                and pane._last_result is not None
                and pane._last_result.usage_stats is not None
                and pane._last_result.usage_stats.drilldown_provider == "claude"
                and not pane._loading
            )
        )
        assert calls[-1][2] == "claude"


async def test_usage_project_not_applied_disabled_badge_and_cold_start(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[tuple[StatisticsView, str | None, str | None]] = []
    _patch_usage_center(monkeypatch, calls, cold_start=True)

    async with AcePage(size=(120, 40)) as page:
        _, pane = await _open_statistics(page)
        pane.action_cycle_project_filter()
        await page.wait_for(
            lambda _state: pane._project_filter == "sase" and not pane._loading
        )

        pane._set_view("usage")
        await _wait_statistics_settled(page, pane)
        assert "not applied" in _scope_plain(pane, "project")
        assert pane._project_filter == "sase"

        assert pane._last_result is not None
        rendered = _render_plain(pane._usage_renderable(pane._last_result))
        assert "History starts with the next observation" in rendered
        assert "[disabled]" in rendered
        assert "60% left" in rendered

        # Pressing p cycles _project_filter without triggering a Usage reload.
        usage_calls = len(calls)
        await page.press("p")
        await page.pause()
        assert pane._project_filter == "core"
        assert len(calls) == usage_calls

        # Preserved project filter takes effect when switching to Projects.
        pane._set_view("projects")
        await page.wait_for(
            lambda _state: (
                pane._view == "projects"
                and pane._last_result is not None
                and pane._last_result.project_filter == "core"
            )
        )


async def test_usage_k_routing_respects_custom_rebinds_and_footprint(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[tuple[StatisticsView, str | None, str | None]] = []
    _patch_usage_center(monkeypatch, calls)
    registry = load_keymap_registry(
        {"keymaps": {"statistics": {"keep_feature": "f10", "refresh": "k"}}}
    )

    async with AcePage() as page:
        page.app._keymap_registry = registry
        _, pane = await _open_statistics(page)
        pane._set_view("usage")
        await _wait_statistics_settled(page, pane)

        before = len(calls)
        pane._usage_selected_provider = "claude"
        await page.press("k")
        await page.wait_for(
            lambda _state: len(calls) == before + 1 and not pane._loading
        )
        assert pane._usage_selected_provider == "claude"

        # When custom range input is focused, k types into the editor instead.
        await page.press("c")
        custom_input = pane.query_one("#statistics-custom-range", Input)
        assert custom_input.has_focus
        await page.press("k")
        assert custom_input.value == "k"
        await page.press("escape")
        await page.pause()

    # Default keymap keeps Footprint's k -> keep_feature intact.
    default_calls: list[tuple[StatisticsView, str | None, str | None]] = []
    _patch_usage_center(monkeypatch, default_calls)
    keep_opened: list[bool] = []
    monkeypatch.setattr(
        StatisticsPane,
        "action_keep_feature",
        lambda _self: keep_opened.append(True),
    )
    async with AcePage() as page:
        _, footprint_pane = await _open_statistics(page)
        footprint_pane._set_view("footprint")
        await _wait_statistics_settled(page, footprint_pane)
        await page.press("g")
        await page.wait_for(
            lambda _state: (
                footprint_pane._footprint_lens == "cold"
                and footprint_pane._last_result is not None
                and footprint_pane._last_result.footprint_lens == "cold"
                and not footprint_pane._loading
            )
        )
        await page.press("k")
        await page.pause()
        assert keep_opened == [True]
