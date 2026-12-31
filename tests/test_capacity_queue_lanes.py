"""Grouping capacity waiters by the budget each one was launched with."""

from __future__ import annotations

from typing import Any

import pytest

from sase.core.runner_slots import (
    CapacityQueueLane,
    capacity_queue_lanes,
    capacity_view,
    machine_capacity_report_to_json_dict,
    runner_capacity_snapshot_from_capacity_records,
)
from sase.core.runner_slots._admission_snapshot import _restore_waiter_thresholds
from tests._runner_slots_helpers import _record
from tests.test_machine_capacity_report import _report_from_records

_REQUESTED_AT = "2026-07-12T12:00:00Z"


def _capacity_record(name: str, **fields: Any) -> dict[str, Any]:
    return {
        "artifact_dir": f"/{name}",
        "project_name": "proj",
        "workflow_dir_name": "ace-run",
        "timestamp": name,
        "has_agent_meta": True,
        "has_done_marker": False,
        "appears_as_agent": True,
        "live": True,
        "pending_question": False,
        "pid": 1,
        "slot_requested_at": _REQUESTED_AT,
        **fields,
    }


def _waiters(*records: dict[str, Any], limit: float = 8.0) -> list[dict[str, Any]]:
    snapshot = runner_capacity_snapshot_from_capacity_records(
        records, effective_limit=limit
    )
    return snapshot["waiters"]


@pytest.mark.parametrize(
    ("fields", "explicit"),
    [
        ({"queue_capacity": 6, "queue_capacity_explicit": True}, True),
        ({"queue_capacity": 0, "queue_capacity_explicit": True}, True),
        ({"wait_runners": 5, "wait_runners_explicit": True}, True),
        ({"queue_capacity_multiplier": 1.5, "queue_capacity_explicit": False}, True),
        ({"queue_capacity": 0}, False),
        ({"queue_capacity": 3, "queue_capacity_explicit": False}, False),
        ({"queue_weight": 2.0, "queue_weight_explicit": True}, False),
        ({"wait_priority": 1}, False),
    ],
)
def test_waiter_flag_records_only_authored_capacity(
    fields: dict[str, Any], explicit: bool
) -> None:
    (waiter,) = _waiters(_capacity_record("a", **fields))
    assert waiter["queue_capacity_explicit"] is explicit
    lanes = capacity_queue_lanes([waiter], effective_limit=8)
    assert (lanes[0].label is not None) is explicit


def test_fraction_lanes_show_reduced_labels_and_live_units() -> None:
    waiters = _waiters(
        _capacity_record("a", queue_capacity_multiplier=0.625),
        _capacity_record("b", queue_capacity_multiplier=33 / 32),
        limit=32,
    )
    assert capacity_queue_lanes(waiters, effective_limit=32) == (
        CapacityQueueLane("33/32", 1, True, limit=32, units=33),
        CapacityQueueLane("5/8", 1, limit=32, units=20),
    )


def test_restored_integer_beside_a_multiplier_does_not_rename_the_budget() -> None:
    (waiter,) = _waiters(
        _capacity_record("a", queue_capacity=0, queue_capacity_multiplier=1.5)
    )
    assert waiter["queue_capacity"] == 0
    assert waiter["queue_capacity_explicit"] is True
    assert capacity_queue_lanes([waiter], effective_limit=8) == (
        CapacityQueueLane("1.5x", 1, True, limit=8.0, units=12.0),
    )


def test_wait_runners_alias_is_authored_and_named() -> None:
    """An older Rust wheel emits the budget under its former name."""
    snapshot = {"waiters": [{"artifact_dir": "/a", "wait_runners": 0}]}
    _restore_waiter_thresholds(snapshot, [])
    (waiter,) = snapshot["waiters"]
    assert waiter["queue_capacity_explicit"] is True
    assert capacity_queue_lanes([waiter], effective_limit=8) == (
        CapacityQueueLane("0", 1),
    )


def test_report_json_and_view_carry_the_authored_flag() -> None:
    report = _report_from_records(
        [
            _record("/six", requested_at=_REQUESTED_AT, wait_runners=6),
            _record("/default", requested_at=_REQUESTED_AT),
        ]
    )
    flags = {
        waiter["artifact_dir"]: waiter["queue_capacity_explicit"]
        for waiter in machine_capacity_report_to_json_dict(report)["waiters"]
    }
    assert flags == {"/six": True, "/default": False}
    assert capacity_view(report).queue_lanes == (
        CapacityQueueLane(None, 1, limit=8.0),
        CapacityQueueLane("6", 1),
    )


def test_lanes_order_by_resolved_budget_with_default_first_and_zero_last() -> None:
    explicit = {"queue_capacity_explicit": True}
    waiters = _waiters(
        _capacity_record("a", queue_capacity=5, **explicit),
        _capacity_record("b", queue_capacity=5, **explicit),
        _capacity_record("c", queue_capacity=0, queue_weight=1.0, **explicit),
        _capacity_record(
            "d",
            queue_capacity=0,
            queue_weight=9.0,
            queue_weight_explicit=True,
            **explicit,
        ),
        _capacity_record("e", queue_capacity=6, **explicit),
        _capacity_record("f", queue_capacity_multiplier=1.0),
        _capacity_record("g", queue_capacity=10, **explicit),
        _capacity_record("h", queue_capacity_multiplier=1.5),
        _capacity_record("i"),
        limit=6.0,
    )
    lanes = capacity_queue_lanes(waiters, effective_limit=6)
    # ``c1x`` and ``c6`` resolve to the same six units and keep separate labels
    # here; the header joins them. The weight-9 ``c0`` waiter exceeds the
    # machine limit and still stays blue.
    assert lanes == (
        CapacityQueueLane(None, 1, limit=6.0),
        CapacityQueueLane("10", 1, True),
        CapacityQueueLane("1.5x", 1, True, limit=6.0, units=9.0),
        CapacityQueueLane("1x", 1, limit=6.0, units=6.0),
        CapacityQueueLane("6", 1),
        CapacityQueueLane("5", 2),
        CapacityQueueLane("0", 2),
    )
    assert lanes[0].limit == 6.0
    assert [lane.limit for lane in lanes] == [6.0, None, 6.0, 6.0, None, None, None]
    assert sum(lane.count for lane in lanes) == len(waiters)


def test_gold_follows_the_effective_limit() -> None:
    (waiter,) = _waiters(
        _capacity_record("a", queue_capacity=6, queue_capacity_explicit=True)
    )
    assert capacity_queue_lanes([waiter], effective_limit=6)[0].over_limit is False
    assert capacity_queue_lanes([waiter], effective_limit=5)[0].over_limit is True


def test_empty_queue_and_unflagged_waiters() -> None:
    assert capacity_queue_lanes([], effective_limit=8) == ()
    assert capacity_queue_lanes([{"queue_capacity": 6}], effective_limit=8) == (
        CapacityQueueLane(None, 1, limit=8.0),
    )
    assert capacity_queue_lanes([{"queue_capacity": 6}], effective_limit=0) == (
        CapacityQueueLane(None, 1, limit=None),
    )


def test_multiplier_lane_has_no_units_without_a_limit() -> None:
    waiter = {"queue_capacity_explicit": True, "queue_capacity_multiplier": 0.6}
    assert capacity_queue_lanes([waiter], effective_limit=20) == (
        CapacityQueueLane("0.6x", 1, limit=20.0, units=12.0),
    )
    assert capacity_queue_lanes([waiter], effective_limit=0) == (
        CapacityQueueLane("0.6x", 1),
    )
