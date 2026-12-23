"""Which windows each Usage surface lists, and which one a Drilldown opens."""

from __future__ import annotations

from dataclasses import replace
from io import StringIO
from typing import Any

import pytest
from rich.console import Console

from sase.stats.registry import USAGE_GROUP_ORDER, UsageGroupBy
from sase.stats.render import render_usage_stats, render_usage_stats_markdown
from sase.stats.render.usage_windows import (
    usage_focused_window,
    usage_group_windows,
    usage_low_window_notes,
    usage_provider_windows,
)
from sase.stats.usage.models import UsageStatsView
from tests.stats._usage_history_fixtures import (
    history_context,
    history_view,
    history_window,
    session_periods,
)


def _window(
    key: str,
    *,
    kind: str = "session",
    left: float | None = 60.0,
    low: float | None = 60.0,
) -> dict[str, Any]:
    return {
        "key": key,
        "label": key.title(),
        "period_kind": kind,
        "current": {"remaining_percent": left},
        "range_stats": {"low_remaining_percent": low},
    }


def _provider(*windows: dict[str, Any], headline: str | None = None) -> dict[str, Any]:
    return {
        "provider": "claude",
        "headline_window_key": headline,
        "windows": list(windows),
    }


def _keys(provider: dict[str, Any], group: UsageGroupBy) -> list[str]:
    return [window["key"] for window in usage_group_windows(provider, group)]


def test_each_group_lists_its_windows() -> None:
    provider = _provider(
        _window("one", kind="weekly"),
        _window("two", kind="weekly"),
        _window("short"),
        _window("long"),
        _window("monthly", kind="monthly"),
    )
    assert _keys(provider, "weekly") == ["one"]
    assert _keys(provider, "session") == ["short", "long"]
    assert _keys(provider, "all") == ["one", "two", "short", "long", "monthly"]


def test_a_provider_outside_the_group_shows_its_headline_window() -> None:
    windows = (_window("a", kind="weekly"), _window("b", kind="weekly"))
    assert _keys(_provider(*windows, headline="b"), "session") == ["b"]
    assert _keys(_provider(*windows, headline="gone"), "session") == ["a"]
    assert _keys(_provider(*windows), "session") == ["a"]
    assert _keys(_provider(), "session") == []


@pytest.mark.parametrize(
    ("window", "group"),
    [
        ({"key": "x", "weekly_all": True}, "weekly"),
        ({"key": "x", "label": "Weekly Fable"}, "weekly"),
        ({"key": "included_weekly"}, "weekly"),
        ({"key": "gemini-5h"}, "session"),
        ({"key": "x", "period_kind": "five_hour"}, "session"),
    ],
)
def test_windows_without_a_plain_period_are_still_grouped(
    window: dict[str, Any], group: UsageGroupBy
) -> None:
    provider = _provider({"key": "other", "period_kind": "monthly"}, window)
    assert usage_group_windows(provider, group) == [window]


def test_low_notes_name_only_the_low_windows_that_weekly_hides() -> None:
    listed = _window("weekly", kind="weekly", left=5.0, low=5.0)
    provider = _provider(
        listed,
        _window("fine"),
        _window("now", left=10.0, low=10.0),
        _window("recovered", left=90.0, low=0.4),
        _window("unread", left=None, low=3.0),
    )
    assert usage_low_window_notes(provider, listed, "weekly") == (
        "Now: 10% left",
        "Recovered: 90% left (low <1% left)",
        "Unread: — (low 3% left)",
    )
    ascii_notes = usage_low_window_notes(provider, listed, "weekly", unicode=False)
    assert ascii_notes[-1] == "Unread: - (low 3% left)"
    for group in ("session", "all"):
        assert usage_low_window_notes(provider, listed, group) == ()


def test_drilldown_opens_the_lowest_window_unless_one_is_chosen() -> None:
    provider = _provider(
        _window("a", low=30.0),
        _window("b", low=10.0),
        _window("c", low=None),
        headline="a",
    )

    def opened(**choice: Any) -> str:
        window = usage_focused_window(provider, **choice)
        assert window is not None
        return str(window["key"])

    assert opened() == "b"
    assert opened(requested=("c", "a")) == "a"
    assert opened(selected="c", requested=("a",)) == "c"
    assert opened(selected="gone", requested=("gone",)) == "b"


def test_ties_and_missing_readings_open_the_headline_window() -> None:
    tied = (_window("a", low=10.0), _window("b", low=10.0))
    unread = (_window("a", low=None), _window("b", low=None))
    for windows in (tied, unread):
        assert usage_focused_window(_provider(*windows, headline="b")) == windows[1]
        assert usage_focused_window(_provider(*windows)) == windows[0]
    assert usage_focused_window(_provider()) is None
    assert usage_focused_window({}) is None


def test_malformed_windows_are_ignored() -> None:
    window = _window("a")
    assert usage_provider_windows({"windows": [None, window, "x"]}) == [window]
    assert usage_provider_windows({"windows": None}) == []


def _fleet(group: UsageGroupBy) -> UsageStatsView:
    def window(key: str, kind: str, used: float) -> dict[str, Any]:
        return history_window(
            session_periods(1, used=used), key=key, label=key, period_kind=kind
        )

    return history_view(
        {
            "agy": [
                window("Gemini weekly", "weekly", 40.0),
                window("GPT weekly", "weekly", 95.0),
                window("Gemini 5h", "session", 10.0),
                window("GPT 5h", "session", 85.0),
            ],
            "codex": [window("Codex all", "weekly", 30.0)],
        },
        group_by=group,
    )


@pytest.mark.parametrize("group", USAGE_GROUP_ORDER)
def test_markdown_lists_the_same_windows_as_the_terminal(group: UsageGroupBy) -> None:
    view = _fleet(group)
    ctx = history_context(200, color=False)
    console = Console(file=StringIO(), width=200, color_system=None, _environ={})
    console.print(render_usage_stats(view, ctx))
    output = console.file
    assert isinstance(output, StringIO)
    terminal = output.getvalue()
    markdown = render_usage_stats_markdown(
        view, command_line="sase", versions={}, ctx=ctx
    )
    names = [window["key"] for item in view.providers for window in item["windows"]]
    listed = [name for name in names if name in terminal]
    assert listed == [name for name in names if name in markdown]
    rows = [name for name in names if f"| {name} |" in markdown]
    assert (
        rows
        == {
            "weekly": ["Gemini weekly", "Codex all"],
            "session": ["Gemini 5h", "GPT 5h", "Codex all"],
            "all": names,
        }[group]
    )
    # The weekly grouping still names what runs low, in both places.
    for note in ("GPT weekly: 5% left", "GPT 5h: 15% left"):
        assert (note in terminal) == (note in markdown) == (group == "weekly")


def test_every_drilldown_opens_the_same_window() -> None:
    view = replace(_fleet("weekly"), drilldown_provider="agy")
    ctx = history_context(120, color=False)
    console = Console(file=StringIO(), width=120, color_system=None, _environ={})
    console.print(render_usage_stats(view, ctx))
    output = console.file
    assert isinstance(output, StringIO)
    assert "▸ GPT weekly" in output.getvalue()
    markdown = render_usage_stats_markdown(
        view, command_line="sase", versions={}, ctx=ctx
    )
    assert "| ▸ GPT weekly |" in markdown
    assert "## GPT weekly · % left" in markdown
