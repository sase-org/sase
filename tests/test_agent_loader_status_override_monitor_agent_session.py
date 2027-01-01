"""Tests for agent-session-root status mirroring of a nested-parent monitor.

A monitor started by a mid-session continuation (for example an approved
coder) persists a direct ``parent_timestamp`` back to that continuation
rather than to the agent-session root -- durable data monitor settlement
relies on to fork the starter safely. These tests reproduce that nested
topology and assert the Agents-tab agent-session root still mirrors the
monitor's lifecycle instead of appearing terminal while the monitor runs.
"""

from datetime import datetime, timedelta

from sase.ace.tui.models._agent_ordering import sort_and_reorder
from sase.ace.tui.models.agent import Agent, AgentType
from sase.ace.tui.models._agent_status_apply import (
    apply_status_overrides as _apply_status_overrides,
)
from sase.agent.status_buckets import agent_status_bucket
from sase.monitor_status import monitor_status_pair, monitor_status_style

_STARTED = datetime(2026, 8, 10, 9, 0, 0)


def _pair_style(agent: Agent) -> str:
    return monitor_status_style(
        monitor_status_pair(agent.monitor_start_status, agent.monitor_stop_status),
        monitor_state=agent.monitor_state,
    )


def _assert_mirrored_monitor_pair(root: Agent, monitor: Agent) -> None:
    assert root.monitor_start_status == monitor.monitor_start_status
    assert root.monitor_stop_status == monitor.monitor_stop_status
    assert root.monitor_state == monitor.monitor_state
    assert _pair_style(root) == _pair_style(monitor)


def _plan_root(
    *,
    agent_session: str = "sess",
    project_file: str = "/tmp/agent_session.sase",
    raw_suffix: str = "20260810090000",
) -> Agent:
    return Agent(
        agent_type=AgentType.WORKFLOW,
        cl_name=agent_session,
        project_file=project_file,
        status="DONE",
        start_time=_STARTED,
        raw_suffix=raw_suffix,
        role_suffix="--plan",
        workflow="ace-run",
        agent_name=agent_session,
        agent_session=agent_session,
        agent_session_role="root",
        plan_chain_root=True,
        plan_action="tale",
    )


def _plain_agent_session_root(
    *,
    agent_session: str = "sess",
    project_file: str = "/tmp/agent_session.sase",
    raw_suffix: str = "20260810090000",
) -> Agent:
    return Agent(
        agent_type=AgentType.RUNNING,
        cl_name=agent_session,
        project_file=project_file,
        status="DONE",
        status_bucket="Done",
        start_time=_STARTED,
        raw_suffix=raw_suffix,
        agent_name=agent_session,
        agent_session=agent_session,
        agent_session_role="root",
    )


def _completed_plain_child(
    root: Agent,
    *,
    raw_suffix: str = "20260810091000",
    offset_minutes: int = 10,
) -> Agent:
    return Agent(
        agent_type=AgentType.RUNNING,
        cl_name=f"{root.agent_session}-0",
        project_file=root.project_file,
        status="DONE",
        status_bucket="Done",
        start_time=_STARTED + timedelta(minutes=offset_minutes),
        stop_time=_STARTED + timedelta(minutes=offset_minutes + 3),
        raw_suffix=raw_suffix,
        parent_timestamp=root.raw_suffix,
        role_suffix="--0",
        agent_name=f"{root.agent_session}--0",
        agent_session=root.agent_session,
        agent_session_role="member",
    )


def _completed_code_child(
    root: Agent,
    *,
    raw_suffix: str = "20260810091000",
    offset_minutes: int = 10,
) -> Agent:
    return Agent(
        agent_type=AgentType.RUNNING,
        cl_name=f"{root.agent_session}-code",
        project_file=root.project_file,
        status="TALE DONE",
        start_time=_STARTED + timedelta(minutes=offset_minutes),
        stop_time=_STARTED + timedelta(minutes=offset_minutes + 3),
        raw_suffix=raw_suffix,
        parent_timestamp=root.raw_suffix,
        role_suffix="--code",
        agent_name=f"{root.agent_session}--code",
        agent_session=root.agent_session,
        agent_session_role="code",
    )


def _nested_monitor(
    code_child: Agent,
    root: Agent,
    *,
    raw_suffix: str = "20260810092000",
    offset_minutes: int = 20,
    status: str = "MONITORING",
    status_bucket: str = "Running",
    monitor_state: str = "running",
    monitor_start_status: str | None = None,
    monitor_stop_status: str | None = None,
    stop_time: datetime | None = None,
    monitor_followup_outcome: str | None = None,
    monitor_followup_agent: str | None = None,
    monitor_followup_error: str | None = None,
    monitor_next_action: str | None = None,
    monitor_host_completion_status: str | None = None,
) -> Agent:
    """A monitor whose durable starter link points at the coder, not the root."""
    return Agent(
        agent_type=AgentType.RUNNING,
        cl_name=f"{root.agent_session}-mon",
        project_file=root.project_file,
        status=status,
        status_bucket=status_bucket,
        start_time=_STARTED + timedelta(minutes=offset_minutes),
        run_start_time=_STARTED + timedelta(minutes=offset_minutes),
        stop_time=stop_time,
        raw_suffix=raw_suffix,
        parent_timestamp=code_child.raw_suffix,
        role_suffix="--mon",
        agent_name=f"{root.agent_session}--mon",
        agent_session=root.agent_session,
        agent_session_role="monitor",
        monitor_id="m123",
        monitor_state=monitor_state,
        monitor_start_status=monitor_start_status,
        monitor_stop_status=monitor_stop_status,
        monitor_label="just check",
        monitor_command="just check-full",
        monitor_followup_outcome=monitor_followup_outcome,
        monitor_followup_agent=monitor_followup_agent,
        monitor_followup_error=monitor_followup_error,
        monitor_next_action=monitor_next_action,
        monitor_host_completion_status=monitor_host_completion_status,
    )


def test_nested_monitor_keeps_starter_parent_for_display() -> None:
    """The monitor stays under the coder; the root still lists the coder."""
    root = _plan_root()
    coder = _completed_code_child(root)
    monitor = _nested_monitor(coder, root)

    _apply_status_overrides([root, coder, monitor])

    assert monitor.parent_timestamp == coder.raw_suffix
    assert monitor not in root.followup_agents
    assert coder in root.followup_agents


def test_nested_running_monitor_root_mirrors_monitoring_and_running_bucket() -> None:
    """The collapsed root shows MONITORING/Running, not TALE DONE."""
    root = _plan_root()
    coder = _completed_code_child(root)
    monitor = _nested_monitor(
        coder,
        root,
        monitor_start_status="MONITORING",
        monitor_stop_status="MONITORED",
    )

    _apply_status_overrides([root, coder, monitor])

    assert root.status == "MONITORING"
    assert root.status_bucket == "Running"
    assert agent_status_bucket(root) == "Running"
    _assert_mirrored_monitor_pair(root, monitor)


def test_nested_monitor_remains_in_visible_agent_session_row_order() -> None:
    """The monitor is emitted immediately after the starter that owns it."""
    root = _plan_root()
    coder = _completed_code_child(root)
    monitor = _nested_monitor(coder, root)

    _apply_status_overrides([root, coder, monitor])
    ordered = sort_and_reorder([root, coder, monitor], [])

    assert [agent.raw_suffix for agent in ordered] == [
        root.raw_suffix,
        coder.raw_suffix,
        monitor.raw_suffix,
    ]
    assert monitor.parent_timestamp == coder.raw_suffix


def test_nested_successful_monitor_ends_its_root_as_done() -> None:
    """A passed nested monitor ends the session; only its own row keeps the label."""
    root = _plan_root()
    coder = _completed_code_child(root)
    monitor = _nested_monitor(
        coder,
        root,
        status="MONITORED",
        status_bucket="Done",
        monitor_state="completed",
        monitor_start_status="MONITORING",
        monitor_stop_status="MONITORED",
        stop_time=_STARTED + timedelta(minutes=25),
    )

    _apply_status_overrides([root, coder, monitor])

    assert monitor.parent_timestamp == coder.raw_suffix
    assert root.status == "DONE"
    assert root.status_bucket == "Done"
    assert monitor.status == "MONITORED"
    _assert_mirrored_monitor_pair(root, monitor)


def test_nested_terminal_failed_monitor_root_mirrors_failed_bucket() -> None:
    """A failed nested monitor does not get masked as a generic done root."""
    root = _plan_root()
    coder = _completed_code_child(root)
    monitor = _nested_monitor(
        coder,
        root,
        status="CHECKED",
        status_bucket="Failed",
        monitor_state="failed",
        stop_time=_STARTED + timedelta(minutes=25),
    )

    _apply_status_overrides([root, coder, monitor])

    assert root.status == "CHECKED"
    assert root.status_bucket == "Failed"


def test_root_advances_past_terminal_monitor_to_later_active_followup() -> None:
    """A later resumed agent outranks the settled monitor's terminal status."""
    root = _plan_root()
    coder = _completed_code_child(root)
    monitor = _nested_monitor(
        coder,
        root,
        status="MONITORED",
        status_bucket="Done",
        monitor_state="completed",
        monitor_start_status="MONITORING",
        monitor_stop_status="MONITORED",
        stop_time=_STARTED + timedelta(minutes=25),
    )
    resumed = Agent(
        agent_type=AgentType.RUNNING,
        cl_name=f"{root.agent_session}-code2",
        project_file=root.project_file,
        status="RUNNING",
        start_time=_STARTED + timedelta(minutes=30),
        raw_suffix="20260810093000",
        parent_timestamp=root.raw_suffix,
        role_suffix="--code2",
        agent_name=f"{root.agent_session}--code2",
        agent_session=root.agent_session,
        agent_session_role="code",
    )

    _apply_status_overrides([root, coder, monitor, resumed])

    assert root.status == resumed.status
    assert root.status_bucket == resumed.status_bucket
    assert root.status not in {"MONITORED", "MONITORING"}
    assert root.monitor_start_status is None
    assert root.monitor_stop_status is None
    assert root.monitor_state is None


def test_plain_agent_session_running_monitor_root_mirrors_start_label() -> None:
    """A plain session whose newest shell is a live monitor shows the start label."""
    root = _plain_agent_session_root()
    starter = _completed_plain_child(root)
    monitor = _nested_monitor(
        starter,
        root,
        status="TESTING",
        status_bucket="Running",
        monitor_state="running",
        monitor_start_status="TESTING",
        monitor_stop_status="TESTED",
    )

    _apply_status_overrides([root, starter, monitor])

    assert root.status == "TESTING"
    assert root.status_bucket == "Running"
    assert agent_status_bucket(root) == "Running"
    _assert_mirrored_monitor_pair(root, monitor)


def test_plain_agent_session_successful_monitor_ends_its_root_as_done() -> None:
    """A plain session that ends on a passed monitor reads DONE."""
    root = _plain_agent_session_root()
    starter = _completed_plain_child(root)
    monitor = _nested_monitor(
        starter,
        root,
        status="TESTED",
        status_bucket="Done",
        monitor_state="completed",
        monitor_start_status="TESTING",
        monitor_stop_status="TESTED",
        stop_time=_STARTED + timedelta(minutes=25),
    )

    _apply_status_overrides([root, starter, monitor])

    assert root.status == "DONE"
    assert root.status_bucket == "Done"
    assert agent_status_bucket(root) == "Done"
    assert monitor.status == "TESTED"
    _assert_mirrored_monitor_pair(root, monitor)


def test_plain_agent_session_does_not_mirror_non_monitor_newest_child() -> None:
    """A later settled non-monitor shell still leaves a plain root on its own status."""
    root = _plain_agent_session_root()
    starter = _completed_plain_child(root)
    monitor = _nested_monitor(
        starter,
        root,
        status="TESTED",
        status_bucket="Done",
        monitor_state="completed",
        monitor_start_status="TESTING",
        monitor_stop_status="TESTED",
        stop_time=_STARTED + timedelta(minutes=25),
    )
    later = _completed_plain_child(
        root,
        raw_suffix="20260810093000",
        offset_minutes=30,
    )

    _apply_status_overrides([root, starter, monitor, later])

    assert root.status == "DONE"
    assert root.status_bucket == "Done"
    assert root.monitor_start_status is None
    assert root.monitor_stop_status is None
    assert root.monitor_state is None


def test_later_active_followup_clears_previously_mirrored_pair() -> None:
    """Re-applying after a later live child must not leave a stale monitor pair."""
    root = _plain_agent_session_root()
    starter = _completed_plain_child(root)
    monitor = _nested_monitor(
        starter,
        root,
        status="TESTED",
        status_bucket="Done",
        monitor_state="completed",
        monitor_start_status="TESTING",
        monitor_stop_status="TESTED",
        stop_time=_STARTED + timedelta(minutes=25),
    )

    _apply_status_overrides([root, starter, monitor])
    assert root.status == "DONE"
    assert monitor.status == "TESTED"
    _assert_mirrored_monitor_pair(root, monitor)

    resumed = Agent(
        agent_type=AgentType.RUNNING,
        cl_name=f"{root.agent_session}-1",
        project_file=root.project_file,
        status="RUNNING",
        start_time=_STARTED + timedelta(minutes=30),
        raw_suffix="20260810093000",
        parent_timestamp=root.raw_suffix,
        role_suffix="--1",
        agent_name=f"{root.agent_session}--1",
        agent_session=root.agent_session,
        agent_session_role="member",
    )
    _apply_status_overrides([root, starter, monitor, resumed])

    assert root.status == resumed.status
    assert root.status_bucket == resumed.status_bucket
    assert root.monitor_start_status is None
    assert root.monitor_stop_status is None
    assert root.monitor_state is None


def test_nested_failed_monitor_with_launched_followup_mirrors_running() -> None:
    """A failed check with a launched continuation keeps the lane Running."""
    root = _plan_root()
    coder = _completed_code_child(root)
    monitor = _nested_monitor(
        coder,
        root,
        status="TESTED",
        status_bucket="Failed",
        monitor_state="failed",
        monitor_start_status="TESTING",
        monitor_stop_status="TESTED",
        stop_time=_STARTED + timedelta(minutes=25),
        monitor_followup_outcome="launched",
        monitor_followup_agent="sess--1",
    )

    _apply_status_overrides([root, coder, monitor])

    assert root.status == "TESTED"
    assert root.status_bucket == "Running"
    assert agent_status_bucket(root) == "Running"
    assert agent_status_bucket(monitor) == "Failed"


def test_nested_failed_monitor_with_pending_followup_mirrors_running() -> None:
    """A failed check with only a next action keeps the lane Running."""
    root = _plan_root()
    coder = _completed_code_child(root)
    monitor = _nested_monitor(
        coder,
        root,
        status="TESTED",
        status_bucket="Failed",
        monitor_state="failed",
        stop_time=_STARTED + timedelta(minutes=25),
        monitor_next_action="continue",
    )

    _apply_status_overrides([root, coder, monitor])

    assert root.status_bucket == "Running"
    assert agent_status_bucket(root) == "Running"


def test_nested_failed_monitor_with_followup_error_stays_failed() -> None:
    """A continuation that failed to launch is a real failure."""
    root = _plan_root()
    coder = _completed_code_child(root)
    monitor = _nested_monitor(
        coder,
        root,
        status="TESTED",
        status_bucket="Failed",
        monitor_state="failed",
        stop_time=_STARTED + timedelta(minutes=25),
        monitor_followup_outcome="launched",
        monitor_followup_error="boom",
    )

    _apply_status_overrides([root, coder, monitor])

    assert root.status_bucket == "Failed"
    assert agent_status_bucket(root) == "Failed"


def test_nested_completed_monitor_with_host_completion_mirrors_done() -> None:
    """Host completion settles the mirrored lane as Done."""
    root = _plan_root()
    coder = _completed_code_child(root)
    monitor = _nested_monitor(
        coder,
        root,
        status="TESTED",
        status_bucket="Done",
        monitor_state="completed",
        stop_time=_STARTED + timedelta(minutes=25),
        monitor_followup_outcome="host-completed",
    )

    _apply_status_overrides([root, coder, monitor])

    assert root.status_bucket == "Done"
    assert agent_status_bucket(root) == "Done"


def test_plain_session_failed_monitor_with_launched_followup_mirrors_running() -> None:
    """The launched-follow-up lane rule also holds for plain session roots."""
    root = _plain_agent_session_root()
    starter = _completed_plain_child(root)
    monitor = _nested_monitor(
        starter,
        root,
        status="TESTED",
        status_bucket="Failed",
        monitor_state="failed",
        monitor_start_status="TESTING",
        monitor_stop_status="TESTED",
        stop_time=_STARTED + timedelta(minutes=25),
        monitor_followup_outcome="launched",
        monitor_followup_agent="sess--1",
    )

    _apply_status_overrides([root, starter, monitor])

    assert root.status == "TESTED"
    assert root.status_bucket == "Running"
    assert agent_status_bucket(root) == "Running"
