"""Root-rollup and plan-fallback tests for sequential agent sessions.

How failed-monitor follow-ups map to lane status entries.
"""

from __future__ import annotations

from typing import Any

import pytest

from sase.ace.tui.models._agent_status_apply import apply_status_overrides
from sase.ace.tui.models.agent import Agent, AgentType
from sase.ace.tui.models.agent_runner_slots import refresh_runner_slot_context
from sase.ace.tui.widgets._agent_list_render_agent import format_agent_option
from sase.agent.status_buckets import agent_status_bucket
from sase.core.agent_cleanup_targets import agent_is_dismissable
from tests._monitor_ended_session_helpers import monitor_ended_rows
from tests.ace.tui.models._agent_session_members_helpers import (
    make_agent,
    make_plan_root,
    make_plan_root_with_main_step,
)
from tests.ace.tui.widgets._agent_list_monitor_rows_helpers import style_at

__all__ = [
    "test_plain_agent_session_root_mirrors_newest_failed_member",
    "test_root_rollup_skips_monitor_that_stopped_before_starter",
    "test_root_rollup_keeps_running_starter_when_monitor_stops_during_its_turn",
    "test_root_rollup_keeps_monitor_failure_after_starter_stops",
    "test_plan_root_fallback_keeps_done_starter_ahead_of_refused_monitor",
    "test_plan_root_fallback_keeps_running_starter_ahead_of_refused_monitor",
    "test_plan_root_with_loaded_main_step_uses_step_as_refused_monitor_starter",
    "test_running_loaded_main_step_remains_a_refused_monitor_starter",
    "test_later_real_continuation_supersedes_failed_monitor_for_plan_root_fallback",
    "test_root_rollup_skips_failed_monitor_handed_to_later_continuation",
    "test_root_rollup_maps_final_launched_monitor_to_running_lane",
    "test_root_rollup_keeps_failed_bucket_when_followup_errored",
    "test_successful_monitor_ends_its_session_as_done",
    "test_successful_monitor_ends_a_plan_session_as_done",
    "test_launch_monitor_keeps_its_finished_label_on_the_session",
    "test_session_keeps_the_label_unless_its_monitor_ended_it",
    "test_recovered_monitor_without_done_marker_never_ends_the_session",
    "test_waiting_successor_outranks_a_monitor_labeled_like_a_queue",
    "test_failed_monitor_labeled_like_a_queue_survives_slot_refresh",
    "test_ended_session_row_renders_done_in_green",
]


def _failed_monitor(
    name: str,
    *,
    root,
    status_bucket: str = "Failed",
    followup_outcome: str | None = None,
    followup_error: str | None = None,
    next_action: str | None = None,
) -> object:
    monitor = make_agent(
        name,
        role="monitor",
        parent_timestamp=root.raw_suffix,
        status="TESTED",
        status_bucket=status_bucket,
        start_offset=1,
        stop_offset=2,
    )
    monitor.monitor_id = "m-lane"
    monitor.monitor_state = "failed"
    monitor.monitor_followup_outcome = followup_outcome
    monitor.monitor_followup_error = followup_error
    monitor.monitor_next_action = next_action
    return monitor


def test_plain_agent_session_root_mirrors_newest_failed_member() -> None:
    root = make_agent("alpha--0", role="root", status="DONE", status_bucket="Done")
    failed = make_agent(
        "alpha--1",
        role="first",
        parent_timestamp=root.raw_suffix,
        status="FAILED",
        status_bucket="Failed",
        start_offset=1,
        stop_offset=2,
    )
    root.runtime_children = [failed]

    apply_status_overrides([root, failed])

    assert root.status == "FAILED"
    assert agent_status_bucket(root) == "Failed"


def test_root_rollup_skips_monitor_that_stopped_before_starter() -> None:
    root = make_agent(
        "alpha--code",
        role="code",
        status="DONE",
        status_bucket="Done",
        stop_offset=3,
    )
    monitor = _failed_monitor("alpha--mon", root=root)
    root.runtime_children = [monitor]

    apply_status_overrides([root, monitor])

    assert root.status == "DONE"
    assert agent_status_bucket(root) == "Done"
    assert agent_status_bucket(monitor) == "Failed"


def test_root_rollup_keeps_running_starter_when_monitor_stops_during_its_turn() -> None:
    root = make_agent("alpha--code", role="code", status="RUNNING")
    monitor = _failed_monitor("alpha--mon", root=root)
    root.runtime_children = [monitor]

    apply_status_overrides([root, monitor])

    assert root.status == "RUNNING"
    assert agent_status_bucket(root) == "Running"
    assert agent_status_bucket(monitor) == "Failed"


def test_root_rollup_keeps_monitor_failure_after_starter_stops() -> None:
    root = make_agent(
        "alpha--code",
        role="code",
        status="DONE",
        status_bucket="Done",
        stop_offset=1,
    )
    monitor = _failed_monitor("alpha--mon", root=root)
    root.runtime_children = [monitor]

    apply_status_overrides([root, monitor])

    assert root.status == "TESTED"
    assert agent_status_bucket(root) == "Failed"
    assert agent_status_bucket(monitor) == "Failed"


def test_plan_root_fallback_keeps_done_starter_ahead_of_refused_monitor() -> None:
    root = make_plan_root()
    root.status = "DONE"
    root.status_bucket = "Done"
    root.stop_time = root.start_time.replace(minute=3)
    monitor = _failed_monitor("alpha--mon", root=root)
    root.runtime_children = [monitor]

    apply_status_overrides([root, monitor])
    apply_status_overrides([root, monitor])

    assert root.status == "DONE"
    assert agent_status_bucket(root) == "Done"
    assert agent_status_bucket(monitor) == "Failed"
    assert monitor in root.runtime_children


def test_plan_root_fallback_keeps_running_starter_ahead_of_refused_monitor() -> None:
    root = make_plan_root()
    root.status = "RUNNING"
    root.status_bucket = "Running"
    root.stop_time = None
    monitor = _failed_monitor("alpha--mon", root=root)
    root.runtime_children = [monitor]

    apply_status_overrides([root, monitor])
    apply_status_overrides([root, monitor])

    assert root.status == "RUNNING"
    assert agent_status_bucket(root) == "Running"
    assert agent_status_bucket(monitor) == "Failed"
    assert monitor in root.runtime_children


def test_plan_root_with_loaded_main_step_uses_step_as_refused_monitor_starter() -> None:
    root, main_step = make_plan_root_with_main_step()
    main_step.stop_time = main_step.start_time.replace(minute=3)
    monitor = _failed_monitor("alpha--mon", root=root)
    root.runtime_children = [main_step, monitor]

    apply_status_overrides([root, main_step, monitor])
    apply_status_overrides([root, main_step, monitor])

    assert root.status == "DONE"
    assert agent_status_bucket(root) == "Done"
    assert agent_status_bucket(monitor) == "Failed"
    assert monitor in root.runtime_children


def test_running_loaded_main_step_remains_a_refused_monitor_starter() -> None:
    root, main_step = make_plan_root_with_main_step()
    main_step.status = "RUNNING"
    main_step.status_bucket = "Running"
    main_step.stop_time = None
    monitor = _failed_monitor("alpha--mon", root=root)
    root.runtime_children = [main_step, monitor]

    apply_status_overrides([root, main_step, monitor])
    apply_status_overrides([root, main_step, monitor])

    assert root.status == "RUNNING"
    assert agent_status_bucket(root) == "Running"
    assert agent_status_bucket(monitor) == "Failed"
    assert monitor in root.runtime_children


def test_later_real_continuation_supersedes_failed_monitor_for_plan_root_fallback() -> (
    None
):
    root = make_plan_root()
    root.status = "DONE"
    root.status_bucket = "Done"
    root.stop_time = root.start_time.replace(minute=1)
    monitor = _failed_monitor("alpha--mon", root=root)
    continuation = make_agent(
        "alpha--review",
        role="review",
        parent_timestamp=root.raw_suffix,
        status="DONE",
        status_bucket="Done",
        start_offset=3,
        stop_offset=4,
    )
    root.runtime_children = [monitor, continuation]

    apply_status_overrides([root, monitor, continuation])
    apply_status_overrides([root, monitor, continuation])

    assert root.status == "DONE"
    assert agent_status_bucket(root) == "Done"
    assert agent_status_bucket(monitor) == "Failed"
    assert monitor in root.runtime_children


def test_root_rollup_skips_failed_monitor_handed_to_later_continuation() -> None:
    """A later successful continuation supersedes a failed monitor."""
    root = make_agent("alpha--0", role="root", status="DONE", status_bucket="Done")
    monitor = _failed_monitor("alpha--mon", root=root, followup_outcome="launched")
    continuation = make_agent(
        "alpha--1",
        role="code",
        parent_timestamp=root.raw_suffix,
        status="DONE",
        status_bucket="Done",
        start_offset=3,
    )
    root.runtime_children = [monitor, continuation]

    apply_status_overrides([root, monitor, continuation])

    assert agent_status_bucket(root) == "Done"


def test_root_rollup_maps_final_launched_monitor_to_running_lane() -> None:
    """A final failed monitor with a launched follow-up yields Running."""
    root = make_agent("alpha--0", role="root", status="DONE", status_bucket="Done")
    monitor = _failed_monitor("alpha--mon", root=root, followup_outcome="launched")
    root.runtime_children = [monitor]

    apply_status_overrides([root, monitor])

    assert root.status == "TESTED"
    assert agent_status_bucket(root) == "Running"


def test_root_rollup_keeps_failed_bucket_when_followup_errored() -> None:
    """A follow-up that failed to launch preserves the Failed entry."""
    root = make_agent("alpha--0", role="root", status="DONE", status_bucket="Done")
    monitor = _failed_monitor(
        "alpha--mon",
        root=root,
        followup_outcome="launched",
        followup_error="boom",
    )
    root.runtime_children = [monitor]

    apply_status_overrides([root, monitor])

    assert root.status == "TESTED"
    assert agent_status_bucket(root) == "Failed"


def _shown(row: Agent) -> tuple[str, str]:
    return row.status, agent_status_bucket(row)


def _assert_stable(rows: list[Agent], expected: list[tuple[str, str]]) -> None:
    """Statuses survive another pass and both runner-slot refresh paths."""
    assert [_shown(row) for row in rows] == expected
    apply_status_overrides(rows)
    assert [_shown(row) for row in rows] == expected
    for effective_limit in (None, 10):
        refresh_runner_slot_context(rows, effective_limit=effective_limit)
        assert [_shown(row) for row in rows] == expected


@pytest.mark.parametrize("label", ["TESTED", "CHECKED CI", "WAITING", "QUEUED"])
def test_successful_monitor_ends_its_session_as_done(label: str) -> None:
    root, monitor = monitor_ended_rows(label=label)

    assert root.wait_display_source is None
    _assert_stable([root, monitor], [("DONE", "Done"), (label, "Done")])


@pytest.mark.parametrize("root_type", [AgentType.RUNNING, AgentType.WORKFLOW])
def test_successful_monitor_ends_a_plan_session_as_done(root_type: AgentType) -> None:
    root, main_step = make_plan_root_with_main_step()
    root.agent_type = root_type
    _, monitor = monitor_ended_rows()
    monitor.parent_timestamp = root.raw_suffix
    monitor.agent_session = root.agent_session
    rows = [root, main_step, monitor]
    root.runtime_children = [main_step, monitor]

    apply_status_overrides(rows)
    apply_status_overrides(rows)

    assert _shown(root) == ("DONE", "Done")
    assert root.monitor_stop_status == "TESTED"
    assert _shown(monitor) == ("TESTED", "Done")


@pytest.mark.parametrize("label", ["EPIC CREATED", "LEGEND CREATED"])
def test_launch_monitor_keeps_its_finished_label_on_the_session(label: str) -> None:
    root, monitor = monitor_ended_rows(label=label)

    _assert_stable([root, monitor], [(label, "Done"), (label, "Done")])


@pytest.mark.parametrize(
    ("facts", "bucket"),
    [
        ({"state": "failed"}, "Failed"),
        ({"state": "timeout"}, "Failed"),
        ({"state": "lost"}, "Failed"),
        ({"state": "stopped"}, "Done"),
        ({"monitor_followup_outcome": "launched"}, "Running"),
        ({"monitor_followup_outcome": "launched-degraded"}, "Running"),
        ({"monitor_followup_outcome": "not-launchable"}, "Done"),
        ({"monitor_followup_outcome": "suppressed"}, "Done"),
        ({"monitor_followup_outcome": "hijacked"}, "Done"),
        ({"monitor_followup_agent": "alpha--1"}, "Done"),
        ({"monitor_followup_error": "boom"}, "Done"),
        # A full row still names the follow-up that has not been launched.
        ({"monitor_next_action": "continue"}, "Running"),
        ({"stop_time": None}, "Done"),
        ({"fleet_origin_alias": "apollo"}, "Done"),
    ],
    ids=str,
)
def test_session_keeps_the_label_unless_its_monitor_ended_it(
    facts: dict[str, Any], bucket: str
) -> None:
    root, _monitor = monitor_ended_rows(**facts)

    assert _shown(root) == ("TESTED", bucket)


def test_recovered_monitor_without_done_marker_never_ends_the_session() -> None:
    """Recovery publishes the state and stop time before it launches a follow-up."""
    root, monitor = monitor_ended_rows(agent_type=AgentType.WORKFLOW)

    assert _shown(root) == ("TESTED", "Done")
    assert not agent_is_dismissable(root)
    assert not agent_is_dismissable(monitor)

    # The same rows once the done marker lands.
    root, monitor = monitor_ended_rows()
    assert _shown(root) == ("DONE", "Done")
    assert root.monitor_settling is False
    assert agent_is_dismissable(root) and agent_is_dismissable(monitor)


@pytest.mark.parametrize("label", ["WAITING", "QUEUED"])
def test_waiting_successor_outranks_a_monitor_labeled_like_a_queue(label: str) -> None:
    root, monitor = monitor_ended_rows(label=label, monitor_followup_outcome="launched")
    # A follow-up inherits its monitor's metadata, label included.
    successor = make_agent(
        "alpha--1",
        role="code",
        parent_timestamp=root.raw_suffix,
        status="WAITING",
        start_offset=3,
    )
    successor.monitor_id = monitor.monitor_id
    successor.monitor_state = monitor.monitor_state
    successor.monitor_stop_status = label
    successor.pid = 4444
    successor.wait_runners = 0
    successor.slot_requested_at = "2026-12-30T09:03:00Z"
    root.runtime_children = [monitor, successor]
    rows = [root, monitor, successor]

    apply_status_overrides(rows)

    assert root.status == "WAITING"
    assert root.wait_display_source is successor
    refresh_runner_slot_context(rows, effective_limit=None)
    assert successor.runner_slot_queue_position == 1
    assert (root.status, successor.status) == ("QUEUED", "QUEUED")
    assert monitor.status == label


@pytest.mark.parametrize("label", ["WAITING", "QUEUED"])
def test_failed_monitor_labeled_like_a_queue_survives_slot_refresh(label: str) -> None:
    root, monitor = monitor_ended_rows(label=label, state="failed")

    assert root.wait_display_source is None
    _assert_stable([root, monitor], [(label, "Failed"), (label, "Failed")])


def test_ended_session_row_renders_done_in_green() -> None:
    root, _monitor = monitor_ended_rows()
    plain = make_agent("beta", role="root", status="DONE", status_bucket="Done")

    def done_style(agent: Agent) -> str:
        left, _suffix, _option_id = format_agent_option(agent, 0, is_selected=False)
        assert "TESTED" not in left.plain
        return str(style_at(left, left.plain.index("DONE")))

    assert done_style(root) == done_style(plain)
    assert "#5FD75F" in done_style(root).upper()
