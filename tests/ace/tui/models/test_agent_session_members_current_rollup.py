"""Root-rollup and plan-fallback tests for sequential agent sessions.

How failed-monitor follow-ups map to lane status entries.
"""

from __future__ import annotations

from sase.agent.status_buckets import agent_status_bucket
from sase.ace.tui.models._agent_status_apply import apply_status_overrides
from tests.ace.tui.models._agent_session_members_helpers import (
    make_agent,
    make_plan_root,
    make_plan_root_with_main_step,
)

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
