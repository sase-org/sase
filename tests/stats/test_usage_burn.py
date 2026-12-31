"""Wording, color, and layout of allowance burn in every Usage renderer."""

from __future__ import annotations

import re
from dataclasses import replace
from io import StringIO
from typing import Any

import pytest
from rich.console import Console

from sase.stats.render import render_usage_stats, render_usage_stats_markdown
from sase.stats.render.usage_burn import (
    burn_cell,
    burn_detail_lines,
    burn_rates_line,
    burn_verdict,
    burn_verdict_text,
    burned_text,
)
from sase.stats.render.usage_charts import usage_left_style
from tests.stats._usage_render_fixtures import (
    BURN_NOW,
    BURN_RATES,
    burn_view,
    past_usage_burn,
    render_context,
    usage_burn,
    usage_view,
)

_VERDICTS = {
    "used_up": "used up",
    "idle": "idle 8h",
    "runs_out": "empty in 3.4d",
    "lasts": "ends 43% left",
    "unknown": "—",
}


def _rate(hours: float, value: float | None, *, coarse: bool = False) -> dict[str, Any]:
    return {"burn": usage_burn(rates=((hours, value, coarse),))}


def _cell(burn: dict[str, Any] | None, *, unicode: bool = True) -> str:
    window = {} if burn is None else {"burn": burn}
    return burn_cell(
        window, now_ts=BURN_NOW, fallback="live only", unicode=unicode
    ).plain


def _details(burn: dict[str, Any]) -> list[str]:
    lines = burn_detail_lines(
        {"burn": burn}, now_ts=BURN_NOW, format_ts=lambda value: "<when>"
    )
    return [line.plain for line in lines]


def _render(view: Any, width: int, *, unicode: bool = True) -> str:
    output = StringIO()
    console = Console(file=output, width=width, color_system=None)
    console.print(render_usage_stats(view, render_context(width, unicode=unicode)))
    return output.getvalue()


@pytest.mark.parametrize(
    ("value", "coarse", "expected"),
    [
        (None, False, "—"),
        (0.0, False, "0%/day"),
        (0.04, False, "<0.1%/day"),
        (0.1, False, "0.1%/day"),
        (8.0, False, "8.0%/day"),
        (9.94, False, "9.9%/day"),
        (9.96, False, "10%/day"),
        (18.6, False, "19%/day"),
        (1234.4, False, "1,234%/day"),
        (0.6, True, "~<1%/day"),
        (3.7, True, "~4%/day"),
        (24.0, True, "~24%/day"),
    ],
)
def test_rate_text(value: float | None, coarse: bool, expected: str) -> None:
    line = burn_rates_line(_rate(1, value, coarse=coarse)).plain
    assert line == f"1h {expected}"


@pytest.mark.parametrize(
    ("hours", "expected"),
    [
        (0.75, "45m"),
        (0.999, "1h"),
        (1, "1h"),
        (25, "25h"),
        (48, "48h"),
        (81.6, "3.4d"),
        (96, "4d"),
        (720, "30d"),
        (721, "30d"),
    ],
)
def test_period_labels(hours: float, expected: str) -> None:
    assert burn_rates_line(_rate(hours, 10.0)).plain == f"{expected} 10%/day"


@pytest.mark.parametrize(
    ("hours", "expected"),
    [(0.001, "<1m"), (0.5, "30m"), (2.6, "2.6h"), (30, "30h"), (81.6, "3.4d")],
)
def test_time_left_keeps_a_decimal_in_the_last_hours(
    hours: float, expected: str
) -> None:
    burn = usage_burn("runs_out")
    burn["outlook"]["projected_exhaustion_ts"] = BURN_NOW + hours * 3600
    assert burn_verdict_text({"burn": burn}, now_ts=BURN_NOW) == f"empty in {expected}"


def test_burned_text() -> None:
    values = [None, 0.0, 0.4, 36.0, 249.6, 1234.0]
    expected = ["0%", "0%", "<1%", "36%", "250%", "1,234%"]
    assert [burned_text(value) for value in values] == expected


@pytest.mark.parametrize(
    ("used_at_reset", "coarse", "expected"),
    [
        (57.0, False, "ends 43% left"),
        (57.0, True, "ends ~43% left"),
        (99.5, False, "ends <1% left"),
        (100.0, False, "ends 0% left"),
        (0.1, True, "ends ~99% left"),
    ],
)
def test_lasts_verdict_formats_projected_balance(
    used_at_reset: float, coarse: bool, expected: str
) -> None:
    burn = usage_burn("lasts", rates=((24, 11.0, coarse),))
    burn["outlook"]["projected_used_at_reset"] = used_at_reset
    verdict = burn_verdict({"burn": burn}, now_ts=BURN_NOW)
    assert verdict.plain == expected
    assert verdict.style == usage_left_style(65.0)
    assert len(verdict.plain) <= 14


def test_lasts_verdict_separates_zero_use_from_missing_projection() -> None:
    zero_used = usage_burn("lasts", rates=((24, 0.0, False),))
    zero_used["outlook"]["projected_used_at_reset"] = 0.0
    zero_verdict = burn_verdict({"burn": zero_used}, now_ts=BURN_NOW)
    assert zero_verdict.plain == "ends 100% left"
    assert zero_verdict.style == usage_left_style(65.0)
    assert len(zero_verdict.plain) <= 14

    missing = usage_burn("lasts")
    missing["outlook"]["projected_used_at_reset"] = None
    for unicode, marker in ((True, "—"), (False, "-")):
        verdict = burn_verdict({"burn": missing}, now_ts=BURN_NOW, unicode=unicode)
        assert verdict.plain == marker
        assert verdict.style == "dim"
    assert _details(missing)[1] == "Outlook: —"


@pytest.mark.parametrize(
    ("basis_hours", "expected_label", "expected_balance"),
    [(1, "1h", "~43% left"), (24, "24h", "43% left")],
)
def test_basis_rate_controls_rough_projection_across_renderers(
    basis_hours: int, expected_label: str, expected_balance: str
) -> None:
    burn = usage_burn("lasts", rates=((1, 4.0, True), (24, 11.0, False)))
    burn["outlook"]["basis_period_seconds"] = basis_hours * 3_600.0
    burn["outlook"]["projected_used_at_reset"] = 57.0
    view = burn_view({"claude": burn})
    expected_verdict = f"ends {expected_balance}"

    wide = _render(view, 120)
    assert "Allowance" in wide
    assert expected_verdict in wide
    assert "ends: % left at the reset" in wide

    stacked = _render(view, 60)
    assert "Allowance" not in stacked
    assert expected_verdict in stacked

    markdown = render_usage_stats_markdown(
        view, command_line="sase", versions={}, ctx=render_context(120)
    )
    assert f"| {expected_verdict} |" in markdown
    assert "ends: % left at the reset" in markdown

    expected_outlook = (
        f"Outlook: at the {expected_label} rate, {expected_balance} at the reset"
    )
    assert _details(burn)[1] == f"{expected_outlook} (<when>)"
    drilldown = _render(replace(view, drilldown_provider="claude"), 120)
    assert expected_outlook in drilldown


@pytest.mark.parametrize("state", BURN_RATES)
def test_cell_leads_with_the_verdict_then_one_aligned_rate_per_period(
    state: str,
) -> None:
    lines = _cell(usage_burn(state)).splitlines()
    assert lines[0] == _VERDICTS[state]
    assert [line.split()[0] for line in lines[1:]] == ["1h", "6h", "24h", "4d"]
    assert {len(line) for line in lines[1:]} == {14}


def test_cell_matches_the_documented_layout() -> None:
    assert _cell(usage_burn("runs_out")).splitlines() == [
        "empty in 3.4d",
        "1h    ~24%/day",
        "6h     16%/day",
        "24h    19%/day",
        "4d    9.1%/day",
    ]


def test_cell_without_rates_names_the_data_source() -> None:
    assert _cell(usage_burn("unknown", rates=())) == "live only"
    assert _cell(usage_burn("used_up", rates=())) == "used up\nlive only"
    # An older core reports no burn at all.
    assert _cell(None) == "—"
    assert _cell(None, unicode=False) == "-"


def test_past_range_reports_its_average_without_an_outlook() -> None:
    burn = past_usage_burn()
    assert _cell(burn) == "30d    13%/day"
    assert _details(burn) == ["Burn rate: 30d 13%/day"]
    assert burn_verdict_text({"burn": burn}, now_ts=BURN_NOW) == "—"


def test_color_follows_the_budget_and_only_reinforces_the_text() -> None:
    def style(ratio: float | None, value: float | None = 10.0) -> str:
        burn = usage_burn(rates=((24, value, False),))
        burn["rates"][0]["budget_ratio"] = ratio
        return str(burn_rates_line({"burn": burn}).spans[-1].style)

    green, amber, red = style(0.5), style(1.2), style(1.6)
    assert len({green, amber, red, "dim"}) == 4
    assert style(1.0) == green
    assert style(1.5) == amber
    assert style(0.0, 0.0) == "dim"
    assert style(None, None) == "dim"
    burn = usage_burn(rates=((24, 10.0, False),))
    burn["rates"][0]["budget_ratio"] = None
    assert all(not span.style for span in burn_rates_line({"burn": burn}).spans)


def test_drilldown_tells_the_whole_story_for_each_verdict() -> None:
    assert _details(usage_burn("runs_out")) == [
        "Burn rate: 1h ~24%/day · 6h 16%/day · 24h 19%/day · 4d 9.1%/day",
        "Outlook: at the 24h rate, empty in 3.4d (<when>), before the reset (<when>)",
        "Sustainable: up to 14%/day lasts until the reset",
    ]
    assert _details(usage_burn("lasts"))[1] == (
        "Outlook: at the 24h rate, 43% left at the reset (<when>)"
    )
    assert _details(usage_burn("idle"))[1] == (
        "Outlook: idle for 8h; if the 24h rate resumes, empty in 2.6h (<when>), "
        "before the reset (<when>)"
    )
    # Nothing is left to sustain, so the limit line would be noise.
    assert _details(usage_burn("used_up"))[1:] == ["Outlook: used up; resets <when>"]
    assert _details(usage_burn("unknown"))[1:] == ["Outlook: —"]


def test_drilldown_edge_sentences() -> None:
    idle = usage_burn("idle", rates=((24, 0.0, False),))
    assert _details(idle)[1] == "Outlook: idle for 8h"
    no_reset = usage_burn("runs_out")
    no_reset["outlook"]["reset_ts"] = None
    no_reset["sustainable_percent_per_day"] = None
    assert _details(no_reset)[1:] == [
        "Outlook: at the 24h rate, empty in 3.4d (<when>)"
    ]
    used_up = usage_burn("used_up")
    used_up["outlook"]["reset_ts"] = None
    assert _details(used_up)[1:] == ["Outlook: used up"]


@pytest.mark.parametrize(
    ("limit", "expected"),
    [(14.97, "14%"), (9.99, "9.9%"), (0.19, "0.1%"), (0.04, "0%"), (1500.9, "1,500%")],
)
def test_sustainable_limit_rounds_down_to_stay_safe(
    limit: float, expected: str
) -> None:
    burn = usage_burn("lasts")
    burn["sustainable_percent_per_day"] = limit
    assert _details(burn)[2] == (
        f"Sustainable: up to {expected}/day lasts until the reset"
    )


@pytest.mark.parametrize("unicode", [True, False])
@pytest.mark.parametrize("width", [80, 106, 120, 160])
def test_overview_never_wraps_or_cuts_a_ladder_line(width: int, unicode: bool) -> None:
    burns: dict[str, Any] = {state: usage_burn(state) for state in BURN_RATES}
    burns["huge"] = usage_burn(rates=((1, 1234.0, False), (81.6, 12345.0, False)))
    burns["past"] = past_usage_burn()
    burns["old"] = None
    rendered = _render(burn_view(burns), width, unicode=unicode)
    header = next(line for line in rendered.splitlines() if "Burn rate" in line)
    column = header.index("Burn rate")
    # Burn rate is the last column, so it runs to the end of each line.
    cells = [line[column:].strip() for line in rendered.splitlines()]
    for burn in burns.values():
        expected = _cell(burn, unicode=unicode).splitlines()
        assert any(
            cells[start : start + len(expected)] == expected
            for start in range(len(cells))
        ), (width, expected, cells)


def test_ascii_burn_text_is_ascii() -> None:
    for state in BURN_RATES:
        window = {"burn": usage_burn(state)}
        lines = burn_detail_lines(window, now_ts=BURN_NOW, format_ts=str, unicode=False)
        text = _cell(window["burn"], unicode=False) + "".join(
            line.plain for line in lines
        )
        assert text.isascii(), text


def test_no_usage_output_says_pp() -> None:
    from sase.stats.registry import USAGE_REPORT_LEGENDS
    from tests.main.parser_help_helpers import parser_for

    views = (
        usage_view(),
        usage_view(drilldown=True),
        burn_view({state: usage_burn(state) for state in BURN_RATES}),
    )
    outputs = [parser_for(("sase", "stats", "usage")).format_help()]
    outputs.extend(f"{item.term} {item.meaning}" for item in USAGE_REPORT_LEGENDS)
    for view in views:
        outputs.append(_render(view, 120))
        outputs.append(
            render_usage_stats_markdown(
                view, command_line="sase", versions={}, ctx=render_context(120)
            )
        )
    for output in outputs:
        assert re.search(r"\bpp\b", output) is None
        assert "percentage point" not in output
        assert "depleting" not in output
