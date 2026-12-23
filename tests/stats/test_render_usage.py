"""Usage Rich, chart, and Markdown renderer coverage."""

from __future__ import annotations

import re
from dataclasses import replace
from io import StringIO

from rich.console import Console

from sase.stats.render import render_usage_stats, render_usage_stats_markdown
from sase.stats.render.usage_charts import (
    usage_left_text,
    usage_sparkline,
)
from sase.stats.usage.models import UsageStatsView
from tests.stats._usage_history_fixtures import (
    CLAUDE_WEEKLY,
    history_context,
    history_view,
    history_window,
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


def _strip(*buckets: dict[str, object], unicode: bool = True) -> str:
    window = {"bins": list(buckets)}
    return usage_sparkline(window, render_context(unicode=unicode), max_width=120)


def test_strip_uses_the_finest_buckets_that_fit() -> None:
    window = usage_window()
    window["bins"] = _variant_dict(100)["bins"]
    window["bin_variants"] = {
        "120": _variant_dict(100),
        "60": _variant_dict(50),
        "30": _variant_dict(20),
        "15": _variant_dict(10),
    }
    ctx = render_context(120)
    for max_width, buckets in ((120, 100), (80, 50), (30, 20), (15, 10), (5, 10)):
        assert len(usage_sparkline(window, ctx, max_width=max_width)) == buckets
    # Without coarser grids, the full resolution is all there is.
    del window["bin_variants"]
    assert len(usage_sparkline(window, ctx, max_width=30)) == 100


def test_strip_shows_what_is_left_and_keeps_empty_visible() -> None:
    used = (0.0, 25.0, 50.0, 75.0, 99.6, 100.0)
    buckets = [{"peak_used_percent": value} for value in used]
    # Almost empty still has a bar; only a real lockout is hatched.
    assert _strip(*buckets) == "█▆▄▂▁░"
    assert _strip(*buckets, unicode=False) == "#*=-_x"
    assert _strip({"peak_used_percent": 99.9, "exhausted": True}) == "░"


def test_strip_tells_missing_samples_from_time_before_the_first_one() -> None:
    before = {"peak_used_percent": None, "pre_history": True}
    missing = {"peak_used_percent": None, "pre_history": False}
    level = {"peak_used_percent": 50.0}
    assert _strip(before, before, level, missing, level) == "  ▄·▄"
    assert _strip(before, before, level, missing, level, unicode=False) == "  =.="
    assert _strip(before, missing) == ""
    assert usage_sparkline({}, render_context(), max_width=120) == ""


def test_ascii_strip_heights_are_not_marks() -> None:
    heights = _strip(
        *({"peak_used_percent": 100.0 - 12.5 * step} for step in range(1, 9)),
        unicode=False,
    )
    assert len(set(heights)) == 8
    assert heights.isascii()
    assert not set(heights) & set(".:x| ")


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


def test_drilldown_low_preserves_subpercent_and_timestamps() -> None:
    window = usage_window()
    window["range_stats"] = dict(window["range_stats"])
    window["range_stats"]["low_remaining_percent"] = 0.4
    window["current"] = dict(window["current"])
    window["current"]["remaining_percent"] = 0.4
    view = usage_view(drilldown=True)
    provider = dict(view.providers[0])
    provider["windows"] = [window]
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


def _markdown(view: UsageStatsView, *, unicode: bool = True) -> str:
    return render_usage_stats_markdown(
        view, command_line="sase", versions={}, ctx=history_context(unicode=unicode)
    )


def _fenced(markdown: str) -> list[str]:
    return markdown.split("```text\n")[1].split("\n```")[0].split("\n")


def test_markdown_strips_line_up_and_start_at_the_first_reading() -> None:
    young = history_window((((-12.0, 0.0), (0.0, 40.0)),), label="Young")
    unread = history_window((), label="Unread")
    view = history_view(
        {"claude": [history_window(CLAUDE_WEEKLY), young], "codex": [unread]}
    )
    claude, late, none = _fenced(_markdown(view))
    start = claude.index("░")
    # Locked out, then a reset, then burning; no blank time before it all.
    assert claude[:start] == "claude · Claude weekly all models  "
    assert set(claude[start:]) >= {"░", "█", "▄"}
    # The younger window ends at the same instant and is blank before it began.
    assert len(late) == len(claude)
    assert late[:start].rstrip() == "claude · Young"
    assert late[start:].startswith("      ")
    assert none[start:] == "no readings in this range"


def test_markdown_says_left_and_explains_its_marks() -> None:
    view = history_view({"claude": [history_window(CLAUDE_WEEKLY)]})
    drilldown = replace(view, drilldown_provider="claude")
    for unicode, marks in (
        (True, "`░` empty, `·` no samples"),
        (False, "`x` empty, `.` no samples"),
    ):
        for report in (view, drilldown):
            text = _markdown(report, unicode=unicode)
            assert "Lowest % left in each time bucket" in text
            assert marks in text
            assert "peak % used" not in text.lower()
            assert all(line.isascii() or unicode for line in _strips(text))
    assert "## Claude weekly all models · % left" in _markdown(drilldown)


def _strips(markdown: str) -> list[str]:
    """Return the strips without their labels, which may hold a bullet."""
    return [line.rpartition("  ")[2] for line in _fenced(markdown)]


def test_markdown_names_the_active_period_from_the_core() -> None:
    view = history_view({"claude": [history_window(CLAUDE_WEEKLY)]})
    text = _markdown(replace(view, drilldown_provider="claude"))
    assert re.search(r"^\| active \|.*48\.0%", text, re.MULTILINE)
    assert re.search(r"^\| scheduled \|.*100\.0%", text, re.MULTILINE)


def _assert_firacode_safe(text: str) -> None:
    assert "↻" not in text
    assert all(not 0x2800 <= ord(char) < 0x2900 for char in text)
