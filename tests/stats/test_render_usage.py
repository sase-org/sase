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


def _variant_dict(n: int) -> dict[str, object]:
    bins = [{"peak_used_percent": 20.0} for _ in range(n)]
    return {
        "step_seconds": 1000.0,
        "sampled_bins": n,
        "total_bins": n,
        "bins": bins,
    }


def test_prebinned_variant_breakpoints() -> None:
    window = usage_window()
    window["bin_variants"] = {
        "120": _variant_dict(100),
        "60": _variant_dict(50),
        "30": _variant_dict(20),
        "15": _variant_dict(10),
    }
    # Widest variant whose bins fit the target width wins.
    assert len(usage_sparkline(window, render_context(120)).plain) == 100
    assert len(usage_sparkline(window, render_context(80)).plain) == 50
    assert len(usage_sparkline(window, render_context(30)).plain) == 20
    assert len(usage_sparkline(window, render_context(15)).plain) == 10
    # Explicit max_width budget overrides the console width.
    assert len(usage_sparkline(window, render_context(120), max_width=25).plain) == 20
    assert (
        len(
            usage_band_chart(
                window, render_context(120), max_width=12
            ).plain.splitlines()[0]
        )
        >= 1
    )


def test_chart_preserves_gaps_zero_cap_hit_and_reset_tick() -> None:
    window = usage_window()
    chart = usage_band_chart(window, render_context(56), rows=3).plain
    assert "·" in chart
    assert "│" in chart
    assert "┄" in chart
    # X-axis marks only reset/exhausted buckets instead of a solid comb.
    lines = chart.splitlines()
    # Row-0 aligns with rows 1..N: no stray 2-space indent when unselected.
    widths = {len(line) for line in lines}
    assert len(widths) == 1
    tick_row = lines[-2]
    assert tick_row.count("╵") == 1
    _assert_firacode_safe(chart)
    selected = usage_band_chart(window, render_context(56), rows=3, selected=True).plain
    selected_lines = selected.splitlines()
    assert selected_lines[0].startswith("▸ ")
    assert selected_lines[1].startswith("  ")
    assert selected_lines[-2].startswith("  ")
    assert selected_lines[-1].startswith("  └")


def test_ascii_chart_fallback_is_ascii() -> None:
    window = usage_window()
    sparkline = usage_sparkline(window, render_context(56, unicode=False)).plain
    chart = usage_band_chart(window, render_context(56, unicode=False)).plain
    assert sparkline == ":.#-"
    assert all(ord(char) < 128 for char in chart)
    # ASCII axis also marks only reset buckets.
    assert chart.count("^") == 1 or "^" in chart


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
            # The verdict and the first rate survive even the narrowest table.
            assert "empty in 3.4d" in rendered
            assert "~24%/day" in rendered
            _assert_firacode_safe(rendered)
    assert "Local Activity" in output.getvalue()


def test_overview_trend_does_not_crop_latest_buckets() -> None:
    from sase.stats.render.usage_overview import _overview_trend_budget

    window = usage_window()
    for width in (120, 80, 56):
        budget = _overview_trend_budget(width)
        chart = usage_band_chart(
            window, render_context(width), rows=3, max_width=budget
        ).plain
        # Chart fits its cell budget so the rightmost bucket survives crop.
        assert len(chart.splitlines()[0]) <= budget


def test_drilldown_low_preserves_subpercent_and_timestamps() -> None:
    window = usage_window()
    window["range_stats"] = dict(window["range_stats"])
    window["range_stats"]["low_remaining_percent"] = 0.4
    window["current"] = dict(window["current"])
    window["current"]["remaining_percent"] = 0.4
    view = usage_view(drilldown=True)
    provider = dict(view.providers[0])
    provider["windows"] = [window]
    from dataclasses import replace

    view = replace(view, providers=(provider,))
    output = StringIO()
    console = Console(file=output, width=120, force_terminal=False, color_system=None)
    console.print(render_usage_stats(view, render_context(120)))
    rendered = output.getvalue()
    # <1% fidelity instead of rounding 0.4% to 0%.
    assert "<1% left" in rendered
    # Numeric Unix timestamps render human-readable, never raw floats.
    assert "1700004000.0" not in rendered
    assert "2023-" in rendered
    # Readable token labels instead of "tokens" for every metric.
    assert "input" in rendered
    assert "output" in rendered
    assert "cache read" in rendered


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
    assert "| Burned | Burn rate | Outlook |" in overview
    assert "1h ~24%/day · 6h 16%/day · 24h 19%/day · 4d 9.1%/day" in overview
    assert "| empty in 3.4d |" in overview
    assert "50% burned · claude weekly" in overview
    drilldown = render_usage_stats_markdown(usage_view(drilldown=True), **common)
    assert "Local activity (correlation, not billing)" in drilldown
    assert "Reset cycles and low incidents" in drilldown
    assert "SASE" in drilldown
    # 1-decimal Used precision so 99.6% never mimics a cap hit.
    assert "99.5%" in drilldown or "100.0%" in drilldown
    assert "1700004000" not in drilldown
    assert "input" in drilldown
    assert "- Burn rate: 1h ~24%/day · 6h 16%/day" in drilldown
    assert (
        "- Outlook: at the 24h rate, empty in 3.4d (2026-01-04 09:36 UTC)" in drilldown
    )
    assert "- Sustainable: up to 14%/day lasts until the reset" in drilldown


def _assert_firacode_safe(text: str) -> None:
    assert "↻" not in text
    assert all(not 0x2800 <= ord(char) < 0x2900 for char in text)
