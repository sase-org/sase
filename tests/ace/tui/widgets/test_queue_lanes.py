"""The queued count's budget breakdown in the Agents header and cap tooltip."""

from __future__ import annotations

import re
from dataclasses import replace
from unittest.mock import patch

import pytest
from rich.text import Text

from sase.ace.tui.agent_count_chip import AGENT_COUNT_CHIP_QUEUED_STYLE
from sase.ace.tui.modals.capacity_inspector_options import _queued_summary
from sase.ace.tui.widgets import _queue_lanes as queue_lanes_module
from sase.ace.tui.widgets._queue_lanes import append_queue_lanes, fold_queue_lanes
from sase.ace.tui.widgets._queue_weight_badge import (
    QUEUE_CAPACITY_BADGE_NUMBER_STYLE,
    QUEUE_CAPACITY_BADGE_OVER_LIMIT_STYLE,
    append_queue_capacity_badge,
)
from sase.ace.tui.widgets.agent_info_panel import AgentInfoPanel
from sase.ace.tui.widgets.agent_load_indicator import _agent_load_tooltip
from sase.core.runner_slots import (
    CapacityQueueLane,
    capacity_queue_lanes,
    capacity_view,
)
from tests._runner_slots_helpers import _record
from tests.ace.tui.widgets._agent_info_panel_helpers import (
    collect_rich_text,
    stable_state_kwargs,
    style_at_plain_index,
)
from tests.test_machine_capacity_report import _report_from_records

_DEFAULT = CapacityQueueLane(None, 1, limit=8.0)
_MULTIPLIER = CapacityQueueLane("1.5x", 1, True)
_NINE = CapacityQueueLane("9", 4, True)
_EIGHT = CapacityQueueLane("8", 1)
_SEVEN = CapacityQueueLane("7", 1)
_SIX = CapacityQueueLane("6", 3)
_FIVE = CapacityQueueLane("5", 2)
_FOUR = CapacityQueueLane("4", 1)
_SCALED = {"queue_capacity_multiplier": 0.6, "queue_capacity_explicit": True}
_AUTHORED = (_NINE, _MULTIPLIER, _SIX, _FIVE, _FOUR)


def _panel(count: int, *lanes: CapacityQueueLane) -> AgentInfoPanel:
    panel = AgentInfoPanel()
    with patch.object(panel, "update"):
        panel.update_state(
            **stable_state_kwargs(runner_queue_count=count, queue_lanes=lanes)  # type: ignore[arg-type]
        )
    return panel


def _plain(lanes: tuple[CapacityQueueLane, ...]) -> str:
    text = Text()
    append_queue_lanes(text, lanes)
    return text.plain


def _pair_sum(rendered: str) -> int:
    start = rendered.index("(")
    end = rendered.index(")", start)
    return sum(int(match) for match in re.findall(r"(\d+) c", rendered[start:end]))


@pytest.mark.parametrize(
    ("size", "roomy", "tight"),
    [
        (0, "", ""),
        (1, "4 c9", "4 c9"),
        (2, "4 c9, 1 c1.5x", "5 c*"),
        (3, "4 c9, 1 c1.5x, 3 c6", "8 c*"),
        (4, "4 c9, 1 c1.5x, 3 c6, 2 c5", "10 c*"),
        (5, "4 c9, 1 c1.5x, 3 c6, 3 c*", "11 c*"),
    ],
)
def test_folding_pools_two_or_more_authored_budgets(
    size: int, roomy: str, tight: str
) -> None:
    lanes = (_DEFAULT, *_AUTHORED[:size])
    assert _plain(fold_queue_lanes(lanes, named=3)) == roomy
    assert _plain(fold_queue_lanes(lanes, named=0)) == tight


def test_a_pool_is_gold_when_any_pooled_budget_is() -> None:
    assert fold_queue_lanes((_NINE, _SIX), named=0) == (
        CapacityQueueLane("*", 7, True),
    )
    assert fold_queue_lanes(_AUTHORED, named=3)[-1] == CapacityQueueLane("*", 3, False)


@pytest.mark.parametrize(
    ("count", "lanes", "full", "folded"),
    [
        (6, (CapacityQueueLane(None, 6, limit=8.0),), "6 queued", None),
        (5, (_SIX, _FIVE), "5 queued (3 c6, 2 c5)", "5 queued (5 c*)"),
        (
            8,
            (CapacityQueueLane(None, 2, limit=8.0), _SEVEN, _SIX, _FIVE),
            "8 queued (2 c8, 1 c7, 3 c6, 2 c5)",
            "8 queued (2 c8, 6 c*)",
        ),
        (
            3,
            (CapacityQueueLane(None, 2, limit=8.0), _EIGHT),
            "3 queued (3 c8)",
            "3 queued (3 c8)",
        ),
        (
            9,
            (_DEFAULT, _MULTIPLIER, _SIX, _FIVE, _FOUR, CapacityQueueLane("0", 1)),
            "9 queued (1 c8, 1 c1.5x, 3 c6, 2 c5, 2 c*)",
            "9 queued (1 c8, 8 c*)",
        ),
        (
            9,
            (CapacityQueueLane(None, 2, limit=8.0), _NINE, _SIX),
            "9 queued (2 c8, 4 c9, 3 c6)",
            "9 queued (2 c8, 7 c*)",
        ),
        (
            3,
            (CapacityQueueLane(None, 2, limit=8.0), CapacityQueueLane("1x", 1)),
            "3 queued (2 c8, 1 c1x)",
            "3 queued (2 c8, 1 c1x)",
        ),
    ],
)
def test_header_text(
    count: int,
    lanes: tuple[CapacityQueueLane, ...],
    full: str,
    folded: str | None,
) -> None:
    panel = _panel(count, *lanes)
    text = collect_rich_text(panel)
    assert text.plain.startswith(f"5 [2 running · {full}]")
    start = text.plain.index(full)
    assert panel._queued_click_span == (start, start + len(full))
    if folded is not None:
        assert _pair_sum(full) == count
        with patch.object(panel, "update"):
            panel.set_queue_breakdown_mode("folded")
        folded_text = collect_rich_text(panel).plain
        assert folded_text.startswith(f"5 [2 running · {folded}]")
        assert _pair_sum(folded) == count


def test_header_omits_default_pair_when_limit_is_unknown() -> None:
    panel = _panel(8, CapacityQueueLane(None, 2, limit=None), _SEVEN, _SIX, _FIVE)
    assert collect_rich_text(panel).plain.startswith(
        "5 [2 running · 8 queued (1 c7, 3 c6, 2 c5)]"
    )
    with patch.object(panel, "update"):
        panel.set_queue_breakdown_mode("folded")
    assert collect_rich_text(panel).plain.startswith("5 [2 running · 8 queued (6 c*)]")


def test_header_folds_and_hides_without_losing_the_total() -> None:
    panel = _panel(6, _DEFAULT, _SIX, _FIVE)
    with patch.object(panel, "update") as update:
        assert panel.set_queue_breakdown_mode("folded")
        assert "6 queued (1 c8, 5 c*)]" in update.call_args.args[0].plain
        assert panel.set_queue_breakdown_mode("hidden")
        assert "6 queued]" in update.call_args.args[0].plain
        assert not panel.set_queue_breakdown_mode("hidden")
    assert update.call_count == 2


def test_header_styles_match_the_total_and_row_badges() -> None:
    text = collect_rich_text(_panel(5, _DEFAULT, _MULTIPLIER, _SIX))
    start = text.plain.index("(")

    def style(segment: str, offset: int = 0) -> str:
        return style_at_plain_index(text, text.plain.index(segment, start) + offset)

    assert (
        style("(") == style(", ") == style(")") == style("c8") == style("c6") == "dim"
    )
    assert (
        style("1 c8")
        == style("3 c6")
        == style("1 c1.5x")
        == AGENT_COUNT_CHIP_QUEUED_STYLE
    )
    assert style("c8", 1) == style("c6", 1) == QUEUE_CAPACITY_BADGE_NUMBER_STYLE
    assert style("c1.5x", 1) == QUEUE_CAPACITY_BADGE_OVER_LIMIT_STYLE
    # At most one span per cell: an enclosing dim span would wash the colors out.
    for index in range(start, text.plain.index(")") + 1):
        assert sum(span.start <= index < span.end for span in text.spans) <= 1


@pytest.mark.parametrize(
    ("capacity", "multiplier"), [(6, None), (None, 1.5), (0, None)]
)
@pytest.mark.parametrize("limit", [5.0, 6.0, 8.0])
def test_lane_labels_match_row_badges(
    capacity: int | None, multiplier: float | None, limit: float
) -> None:
    """The header and a row must agree on label and gold as the limit moves."""
    lanes = capacity_queue_lanes(
        [
            {
                "queue_capacity_explicit": True,
                "queue_capacity": capacity,
                "queue_capacity_multiplier": multiplier,
                "admission_limit": 1.0,
            }
        ],
        effective_limit=limit,
    )
    row = Text()
    append_queue_capacity_badge(
        row,
        capacity,
        explicit=capacity is not None,
        effective_limit=limit,
        multiplier=multiplier,
    )
    header = Text()
    append_queue_lanes(header, lanes)
    assert header.plain == f"1{row.plain}"
    assert header.spans[-1].style == row.spans[-1].style


def test_multiplier_units_redraw_when_only_the_machine_limit_changes() -> None:
    panel = _panel(3, CapacityQueueLane("0.6x", 2, units=12.0), _FOUR)
    assert "3 queued (2 c0.6x=12, 1 c4)" in collect_rich_text(panel).plain
    kwargs = stable_state_kwargs(
        runner_queue_count=3,
        queue_lanes=(CapacityQueueLane("0.6x", 2, units=6.0), _FOUR),
    )
    with patch.object(panel, "update") as update:
        panel.update_state(**kwargs)  # type: ignore[arg-type]
        panel.update_state(**kwargs)  # type: ignore[arg-type]
    update.assert_called_once()
    assert "3 queued (2 c0.6x=6, 1 c4)" in update.call_args.args[0].plain


def test_tooltip_and_inspector_heading_name_multiplier_units() -> None:
    records = [
        _record("/w0", requested_at="2026-07-12T12:00:00Z", wait_runners=3),
        *(
            replace(record, waiting=replace(record.waiting, **_SCALED))
            for name in ("/w1", "/w2")
            for record in [_record(name, requested_at="2026-07-12T12:00:00Z")]
            if record.waiting is not None
        ),
    ]
    report = _report_from_records(records, override=20)
    tooltip = _agent_load_tooltip(20.0, 0.0, source="authoritative", report=report)
    assert "3 queued: 2 c0.6x=12, 1 c3" in tooltip.split("\n")
    heading = _queued_summary(capacity_view(report), 100)
    assert heading.plain == "3 waiting · 2 c0.6x=12, 1 c3"


@pytest.mark.parametrize("changed", [_FIVE, CapacityQueueLane("6", 3, True)])
def test_budget_or_color_change_redraws_with_the_same_total(
    changed: CapacityQueueLane,
) -> None:
    panel = _panel(3, _SIX)
    kwargs = stable_state_kwargs(runner_queue_count=3, queue_lanes=(changed,))
    with patch.object(panel, "update") as update:
        panel.update_state(**kwargs)  # type: ignore[arg-type]
        panel.update_state(**kwargs)  # type: ignore[arg-type]
    update.assert_called_once()
    assert f"c{changed.label}" in update.call_args.args[0].plain


def test_machine_limit_change_redraws_the_default_pair() -> None:
    panel = _panel(4, CapacityQueueLane(None, 1, limit=8.0), _SIX)
    assert "4 queued (1 c8, 3 c6)" in collect_rich_text(panel).plain
    kwargs = stable_state_kwargs(
        runner_queue_count=4,
        queue_lanes=(CapacityQueueLane(None, 1, limit=10.0), _SIX),
    )
    with patch.object(panel, "update") as update:
        panel.update_state(**kwargs)  # type: ignore[arg-type]
        panel.update_state(**kwargs)  # type: ignore[arg-type]
    update.assert_called_once()
    assert "4 queued (1 c10, 3 c6)" in update.call_args.args[0].plain


def test_countdown_tick_keeps_the_breakdown_without_regrouping() -> None:
    panel = _panel(6, _DEFAULT, _SIX, _FIVE)
    collect_rich_text(panel)
    with (
        patch.object(panel, "update") as update,
        patch.object(panel, "_build_display_text") as rebuild,
        patch.object(queue_lanes_module, "fold_queue_lanes") as fold,
    ):
        panel.update_countdown_only(4, 5)
    rebuild.assert_not_called()
    fold.assert_not_called()
    assert "6 queued (1 c8, 3 c6, 2 c5)" in update.call_args.args[0].plain
    assert "refresh: 4s" in update.call_args.args[0].plain


def test_queue_count_update_clears_omitted_lanes() -> None:
    panel = AgentInfoPanel()
    with patch.object(panel, "update"):
        panel.update_runner_queue_count(3, (_SIX,))
        assert "3 queued (3 c6)" in panel._build_display_text().plain
        panel.update_runner_queue_count(3)
        assert "3 queued]" in panel._build_display_text().plain


@pytest.mark.parametrize("view", ["loading", "archive"])
def test_loading_and_archive_drop_queue_and_countdown_state(view: str) -> None:
    panel = _panel(3, _SIX)
    collect_rich_text(panel)
    with patch.object(panel, "update") as update:
        if view == "loading":
            panel.set_loading(True)
        else:
            panel.set_archive_info(active=True)
        panel.update_countdown_only(4, 5)
    assert panel._queued_click_span is None
    assert not panel.has_queue_breakdown
    assert "refresh:" not in update.call_args.args[0].plain


def _tooltip(*capacities: int | None) -> str:
    report = _report_from_records(
        [
            _record(
                f"/w{index}", requested_at="2026-07-12T12:00:00Z", wait_runners=capacity
            )
            for index, capacity in enumerate(capacities)
        ]
    )
    return _agent_load_tooltip(8.0, 0.0, source="authoritative", report=report)


def test_tooltip_names_every_budget_only_when_one_is_authored() -> None:
    assert "queued:" not in _agent_load_tooltip(8.0, 0.0)
    assert "queued:" not in _tooltip(None, None)
    assert "7 queued: 1 default, 1 c9, 2 c6, 1 c5, 1 c4, 1 c3" in _tooltip(
        6, None, 5, 6, 4, 9, 3
    ).split("\n")
    assert "3 queued: 2 default, 1 c8" in _tooltip(None, 8, None).split("\n")
