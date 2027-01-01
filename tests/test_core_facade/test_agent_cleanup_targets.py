"""Tests for agent cleanup target conversion."""

from __future__ import annotations

from typing import Any

import pytest

from sase.ace.tui.models._agent_status_apply import apply_status_overrides
from sase.ace.tui.models.agent import Agent, AgentType
from sase.core.agent_cleanup_facade import (
    agent_to_cleanup_target,
    agents_to_cleanup_targets,
    plan_agent_cleanup,
)
from sase.core.agent_cleanup_targets import is_workflow_child, is_workflow_step_child
from sase.core.agent_cleanup_wire import (
    AGENT_CLEANUP_WIRE_SCHEMA_VERSION,
    CLEANUP_MODE_KILL_AND_DISMISS,
    CLEANUP_SCOPE_CUSTOM_SELECTION,
    CLEANUP_SCOPE_TRIBE,
    AgentCleanupPlanWire,
    AgentCleanupIdentityWire,
    AgentCleanupRequestWire,
    agent_cleanup_wire_to_json_dict,
)

from tests._monitor_ended_session_helpers import monitor_ended_rows
from tests.test_core_facade._agent_cleanup_helpers import (
    STOP_TIME,
    make_agent,
    make_request,
)


def test_agent_to_cleanup_target_converts_current_agent_shape() -> None:
    agent = make_agent(
        cl_name="convert",
        status="FAILED",
        pid=None,
        raw_suffix="20260430090102",
        tribe="triage",
        agent_name="friendly",
        agent_session_parallel=True,
        agent_clan="research",
        agent_clan_generation="20260430090000",
        stop_time=STOP_TIME,
    )

    target = agent_to_cleanup_target(agent)

    assert target.identity == AgentCleanupIdentityWire(
        agent_type="run",
        cl_name="convert",
        raw_suffix="20260430090102",
    )
    assert target.status == "FAILED"
    assert target.workspace == 7
    assert target.from_patch is False
    assert target.tribe == "triage"
    assert target.agent_name == "friendly"
    assert target.agent_session_parallel is True
    assert target.agent_clan == "research"
    assert target.agent_clan_generation == "20260430090000"
    assert target.display_name == "convert"
    assert target.start_time == "2026-04-30T09:00:00"
    assert target.stop_time == "2026-04-30T09:05:00"
    assert target.monitor_id is None
    assert target.is_live_monitor is False


def test_agent_to_cleanup_target_marks_live_monitors() -> None:
    agent = make_agent(
        cl_name="owner--mon",
        status="MONITORING",
        agent_session_role="monitor",
        role_suffix="--mon",
        monitor_id="monid123456",
        monitor_state="running",
    )

    target = agent_to_cleanup_target(agent)

    assert target.is_live_monitor is True
    assert target.monitor_id == "monid123456"


def test_workflow_step_child_excludes_agent_session_members_and_monitors() -> None:
    agent_session_member = agent_to_cleanup_target(
        make_agent(cl_name="agent_session", parent_timestamp="root-ts")
    )
    workflow_step = agent_to_cleanup_target(
        make_agent(
            cl_name="step",
            parent_timestamp="root-ts",
            parent_workflow="build",
        )
    )

    assert is_workflow_child(agent_session_member)
    assert not is_workflow_step_child(agent_session_member)
    assert is_workflow_child(workflow_step)
    assert is_workflow_step_child(workflow_step)


def test_cleanup_wire_serializes_only_canonical_tribe_fields() -> None:
    target = agent_to_cleanup_target(make_agent(tribe="triage"))
    request = AgentCleanupRequestWire(
        schema_version=AGENT_CLEANUP_WIRE_SCHEMA_VERSION,
        scope=CLEANUP_SCOPE_TRIBE,
        mode=CLEANUP_MODE_KILL_AND_DISMISS,
        focused_panel_tribe="triage",
        tribe="triage",
    )

    target_payload = agent_cleanup_wire_to_json_dict(target)
    request_payload = agent_cleanup_wire_to_json_dict(request)

    assert target_payload["tribe"] == "triage"
    assert "tag" not in target_payload
    assert request_payload["focused_panel_tribe"] == "triage"
    assert request_payload["tribe"] == "triage"
    assert "focused_panel_tag" not in request_payload
    assert "tag" not in request_payload


def _plan(*rows: Agent, selected: tuple[Agent, ...] = ()) -> AgentCleanupPlanWire:
    targets = agents_to_cleanup_targets(rows)
    return plan_agent_cleanup(
        targets,
        make_request(
            scope=CLEANUP_SCOPE_CUSTOM_SELECTION,
            mode=CLEANUP_MODE_KILL_AND_DISMISS,
            identities=tuple(
                target.identity
                for target in agents_to_cleanup_targets(selected or rows)
            ),
        ),
    )


def _names(items: Any) -> set[str]:
    return {item.identity.cl_name for item in items}


@pytest.mark.parametrize("label", ["TESTED", "CHECKED CI", "RUNNING", "WAITING"])
@pytest.mark.parametrize(
    ("state", "status"),
    [
        ("completed", "DONE"),
        ("stopped", "DONE"),
        ("failed", "FAILED"),
        ("timeout", "FAILED"),
        ("lost", "FAILED"),
    ],
)
def test_settled_monitor_and_its_session_are_dismissed(
    label: str, state: str, status: str
) -> None:
    root, monitor = monitor_ended_rows(label=label, state=state)
    assert root.pid is not None and monitor.pid is not None

    assert agent_to_cleanup_target(root).status == status
    assert agent_to_cleanup_target(monitor).status == status
    plan = _plan(root, monitor)

    assert _names(plan.dismiss_items) == {"alpha", "alpha--mon"}
    assert plan.kill_items == ()
    assert plan.side_effects.monitor_stop_requests == ()


def test_host_accepted_failure_is_dismissed_as_done() -> None:
    root, monitor = monitor_ended_rows(
        state="failed", monitor_followup_outcome="host-completed"
    )

    assert root.status == "DONE"
    assert _names(_plan(root, monitor).dismiss_items) == {"alpha", "alpha--mon"}


@pytest.mark.parametrize(
    "facts",
    [
        {"state": "running", "stop_time": None},
        {"state": "completed", "stop_time": None, "monitor_settling": True},
        {"state": "stopped", "stop_time": None, "monitor_settling": True},
        {"state": "lost", "stop_time": None, "monitor_settling": True},
        {"state": "held"},
        {"state": "stopped", "label": "HIJACKED", "status_bucket": "Stopped"},
        {"agent_type": AgentType.WORKFLOW},
        {"agent_type": AgentType.WORKFLOW, "state": "failed"},
    ],
    ids=str,
)
def test_unfinished_monitor_rows_keep_their_own_status(facts: dict[str, Any]) -> None:
    root, monitor = monitor_ended_rows(**facts)

    assert agent_to_cleanup_target(monitor).status == monitor.status
    assert agent_to_cleanup_target(root).status == root.status
    assert "alpha--mon" not in _names(_plan(monitor).dismiss_items)


def test_mirrored_settling_flag_clears_when_the_session_moves_on() -> None:
    root, monitor = monitor_ended_rows(
        state="lost", stop_time=None, monitor_settling=True
    )
    assert root.monitor_settling is True
    assert _names(_plan(root).kill_items) == {"alpha"}

    monitor.monitor_settling = False
    apply_status_overrides([root, monitor])

    assert root.monitor_settling is False
    assert _names(_plan(root).dismiss_items) == {"alpha"}


def test_session_with_a_launching_followup_is_not_dismissed() -> None:
    root, monitor = monitor_ended_rows(monitor_followup_outcome="launched")

    assert agent_to_cleanup_target(root).status == "TESTED"
    plan = _plan(root, monitor)
    assert _names(plan.kill_items) == {"alpha"}
    assert _names(plan.dismiss_items) == {"alpha--mon"}


def test_ended_session_still_stops_a_live_descendant_monitor() -> None:
    root, monitor = monitor_ended_rows()
    live = make_agent(
        cl_name="alpha--mon-2",
        status="TESTING",
        raw_suffix="alpha-mon-2",
        parent_timestamp=root.raw_suffix,
        agent_session_role="monitor",
        role_suffix="--mon-2",
        monitor_id="m-live",
        monitor_state="running",
    )

    plan = _plan(root, monitor, live, selected=(root,))

    assert [item.monitor_id for item in plan.kill_items] == ["m-live"]


def test_followup_that_inherits_monitor_metadata_keeps_its_status() -> None:
    """Only the monitor and the row that mirrors it are read by monitor state."""
    followup = make_agent(
        cl_name="alpha--1",
        status="RUNNING",
        parent_timestamp="alpha-root",
        monitor_id="m-alpha",
        monitor_state="completed",
    )
    followup.monitor_stop_status = "RUNNING"

    assert agent_to_cleanup_target(followup).status == "RUNNING"
