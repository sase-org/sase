"""Usage Rich, chart, and Markdown renderer coverage."""

from __future__ import annotations

from io import StringIO

from rich.console import Console

from sase.stats.render import render_usage_stats, render_usage_stats_markdown
from sase.stats.render.usage_charts import (
    usage_band_chart,
    usage_left_text,
    usage_sparkline,
)
from tests.stats._usage_render_fixtures import render_context, usage_view, usage_window


def test_prebinned_variant_breakpoints() -> None:
    window = usage_window()
    window["bin_variants"] = {
        "120": [{"peak_used_percent": 20.0}] * 4,
        "60": [{"peak_used_percent": 20.0}] * 3,
        "30": [{"peak_used_percent": 20.0}] * 2,
        "15": [{"peak_used_percent": 20.0}],
    }
    assert len(usage_sparkline(window, render_context(120)).plain) == 4
    assert len(usage_sparkline(window, render_context(80)).plain) == 3
    assert len(usage_sparkline(window, render_context(56)).plain) == 1


def test_chart_preserves_gaps_zero_cap_hit_and_reset_tick() -> None:
    window = usage_window()
    chart = usage_band_chart(window, render_context(56), rows=3).plain
    assert "·" in chart
    assert "│" in chart
    assert "┄" in chart
    _assert_firacode_safe(chart)


def test_ascii_chart_fallback_is_ascii() -> None:
    window = usage_window()
    sparkline = usage_sparkline(window, render_context(56, unicode=False)).plain
    chart = usage_band_chart(window, render_context(56, unicode=False)).plain
    assert sparkline == ":.#-"
    assert all(ord(char) < 128 for char in chart)


def test_remaining_capacity_distinguishes_subpercent_zero_and_full() -> None:
    assert usage_left_text(99.5) == "<1% left"
    assert usage_left_text(100.0) == "0% left"
    assert usage_left_text(0.0) == "100% left"


def test_rich_overview_and_drilldown_render_at_width_breakpoints() -> None:
    for width in (120, 80, 56):
        for view in (usage_view(), usage_view(drilldown=True)):
            output = StringIO()
            console = Console(
                file=output, width=width, force_terminal=False, color_system=None
            )
            console.print(render_usage_stats(view, render_context(width)))
            rendered = output.getvalue()
            assert "claude" in rendered
            _assert_firacode_safe(rendered)
    assert "Local Activity" in output.getvalue()


def test_markdown_has_tables_trend_fence_and_drilldown_context() -> None:
    context = render_context(80)
    common = {
        "command_line": "sase stats usage -p claude",
        "versions": {"sase": "0.19.0", "sase_core": "0.44.2"},
        "ctx": context,
    }
    overview = render_usage_stats_markdown(usage_view(), **common)
    assert "| Provider | Window |" in overview
    assert "```text" in overview
    assert "overlapping windows are independent" in overview
    drilldown = render_usage_stats_markdown(usage_view(drilldown=True), **common)
    assert "Local activity (correlation, not billing)" in drilldown
    assert "Reset cycles and low incidents" in drilldown
    assert "SASE" in drilldown


def _assert_firacode_safe(text: str) -> None:
    assert "↻" not in text
    assert all(not 0x2800 <= ord(char) < 0x2900 for char in text)
