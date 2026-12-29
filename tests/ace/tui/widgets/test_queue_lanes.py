"""The queued count's budget breakdown in the Agents header and cap tooltip."""

from __future__ import annotations

from unittest.mock import patch

import pytest
from rich.text import Text

from sase.ace.tui.agent_count_chip import AGENT_COUNT_CHIP_QUEUED_STYLE
from sase.ace.tui.widgets import _queue_lanes as queue_lanes_module
from sase.ace.tui.widgets._queue_lanes import append_queue_lanes, fold_queue_lanes
from sase.ace.tui.widgets._queue_weight_badge import (
    QUEUE_CAPACITY_BADGE_NUMBER_STYLE,
    QUEUE_CAPACITY_BADGE_OVER_LIMIT_STYLE,
    append_queue_capacity_badge,
)
from sase.ace.tui.widgets.agent_info_panel import AgentInfoPanel
from sase.ace.tui.widgets.agent_load_indicator import _agent_load_tooltip
from sase.core.runner_slots import CapacityQueueLane, capacity_queue_lanes
from tests._runner_slots_helpers import _record
from tests.ace.tui.widgets._agent_info_panel_helpers import (
    collect_rich_text,
    stable_state_kwargs,
    style_at_plain_index,
)
from tests.test_machine_capacity_report import _report_from_records

_DEFAULT = CapacityQueueLane(None, 1)
_MULTIPLIER = CapacityQueueLane("1.5x", 1, True)
_NINE = CapacityQueueLane("9", 4, True)
_SIX = CapacityQueueLane("6", 3)
_FIVE = CapacityQueueLane("5", 2)
_FOUR = CapacityQueueLane("4", 1)
_AUTHORED = (_NINE, _MULTIPLIER, _SIX, _FIVE, _FOUR)


def _panel(count: int, *lanes: CapacityQueueLane) -> AgentInfoPanel:
    panel = AgentInfoPanel()
    with patch.object(panel, "update"):
        panel.update_state(
            **stable_state_kwargs(runner_queue_count=count, queue_lanes=lanes)  # type: ignore[arg-type]
        )
    return panel


def _plain(lanes: tuple[CapacityQueueLane, ...], **kwargs: bool) -> str:
    text = Text()
    append_queue_lanes(text, lanes, **kwargs)
    return text.plain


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
    ("count", "lanes", "segment"),
    [
        (6, (CapacityQueueLane(None, 6),), "6 queued"),
        (6, (_DEFAULT, _SIX, _FIVE), "6 queued (3 c6, 2 c5)"),
        (3, (_MULTIPLIER, CapacityQueueLane("6", 2)), "3 queued (1 c1.5x, 2 c6)"),
        (
            9,
            (_DEFAULT, _MULTIPLIER, _SIX, _FIVE, _FOUR, CapacityQueueLane("0", 1)),
            "9 queued (1 c1.5x, 3 c6, 2 c5, 2 c*)",
        ),
    ],
)
def test_header_text(
    count: int, lanes: tuple[CapacityQueueLane, ...], segment: str
) -> None:
    panel = _panel(count, *lanes)
    text = collect_rich_text(panel)
    assert text.plain.startswith(f"5 [2 running · {segment}]")
    start = text.plain.index(segment)
    assert panel._queued_click_span == (start, start + len(segment))


def test_header_folds_and_hides_without_losing_the_total() -> None:
    panel = _panel(6, _DEFAULT, _SIX, _FIVE)
    with patch.object(panel, "update") as update:
        assert panel.set_queue_breakdown_mode("folded")
        assert "6 queued (5 c*)]" in update.call_args.args[0].plain
        assert panel.set_queue_breakdown_mode("hidden")
        assert "6 queued]" in update.call_args.args[0].plain
        assert not panel.set_queue_breakdown_mode("hidden")
    assert update.call_count == 2


def test_header_styles_match_the_total_and_row_badges() -> None:
    text = collect_rich_text(_panel(4, _MULTIPLIER, _SIX))
    start = text.plain.index("(")

    def style(segment: str, offset: int = 0) -> str:
        return style_at_plain_index(text, text.plain.index(segment, start) + offset)

    assert style("(") == style(", ") == style(")") == style("c6") == "dim"
    assert style("3 c6") == style("1 c1.5x") == AGENT_COUNT_CHIP_QUEUED_STYLE
    assert style("c6", 1) == QUEUE_CAPACITY_BADGE_NUMBER_STYLE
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
    assert "6 queued (3 c6, 2 c5)" in update.call_args.args[0].plain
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
