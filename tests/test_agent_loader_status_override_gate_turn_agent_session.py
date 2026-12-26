"""Guard tests pinning the post-gate-shell agent-session projection contract.

Builds plan/question agent sessions from real gate-shell member metadata (a
plan-chain root, a concrete planner member, and a gate member) and asserts
the projection ``_apply_status_overrides`` produces today: the container row
mirrors the gate's status, the planner member stays ``DONE``, and a coder
follow-up after a settled gate still gets its semantic handoff label. See
``plan:202608/status_strip.md``'s ``gate-contract`` phase.

A custom gate is the exception: its labels are free text, so an answered one
that requested no follow-up leaves the container ``DONE``.
"""

from __future__ import annotations

from datetime import datetime

import pytest

from sase.ace.tui.models._loaders._meta_enrichment_wire import (
    enrich_agent_from_meta_wire,
)
from sase.ace.tui.models.agent import Agent, AgentType
from sase.ace.tui.models._agent_status_agent_session_policy import (
    active_approved_plan_handoff_status,
)
from sase.ace.tui.models._agent_status_apply import (
    apply_status_overrides as _apply_status_overrides,
)
from sase.ace.tui.models.agent_runner_slots import refresh_runner_slot_context
from sase.ace.tui.models.finalizer_row_state import presented_status_label
from sase.agent.status_buckets import (
    RUNNING_DISPLAY_ALIAS_STATUSES,
    agent_status_bucket,
)
from sase.core.agent_scan_wire import (
    AgentMetaWire,
    AgentSessionTurnGateWire,
    AgentSessionTurnWire,
)
from sase.core.agent_scan_wire_markers import finalizer_status_from_mapping

_AGENT_SESSION = "alpha"
_ROOT_SUFFIX = "20260812090000"
_ROOT_START = datetime(2026, 8, 12, 9, 0, 0)
_GATE_SUFFIX = "20260812090500"
_GATE_START = datetime(2026, 8, 12, 9, 5, 0)
_CODE_SUFFIX = "20260812091000"
_CODE_START = datetime(2026, 8, 12, 9, 10, 0)
_PLAN_TIME = datetime(2026, 8, 12, 9, 3, 0)


def _root(*, plan_action: str | None = None) -> Agent:
    return Agent(
        agent_type=AgentType.WORKFLOW,
        cl_name=_AGENT_SESSION,
        project_file="/tmp/test.sase",
        status="DONE",
        start_time=_ROOT_START,
        run_start_time=_ROOT_START,
        raw_suffix=_ROOT_SUFFIX,
        role_suffix="-plan",
        agent_name=_AGENT_SESSION,
        agent_session=_AGENT_SESSION,
        agent_session_role="root",
        plan_chain_root=True,
        plan_action=plan_action,
    )


def _planner_step(
    *,
    plan_action: str | None = "tale",
    plan_times: list[datetime] | None = None,
    gate_id: str | None = "g123",
) -> Agent:
    """The concrete main workflow step that submitted the agent session's plan."""
    if plan_times is None:
        plan_times = [_PLAN_TIME]
    return Agent(
        agent_type=AgentType.WORKFLOW,
        cl_name="main",
        project_file="/tmp/test.sase",
        status="DONE",
        start_time=_ROOT_START,
        run_start_time=_ROOT_START,
        parent_workflow="ace-run",
        parent_timestamp=_ROOT_SUFFIX,
        step_type="agent",
        role_suffix="-plan",
        agent_name=f"{_AGENT_SESSION}--0",
        agent_session=_AGENT_SESSION,
        agent_session_role="plan",
        plan_action=plan_action,
        plan_times=plan_times,
        gate_id=gate_id,
    )


def _gate_member(
    *,
    state: str,
    start_status: str,
    stop_status: str,
    gate_id: str = "g123",
    accent: str = "#FF87AF",
    kind: str = "approval",
    next_action: str | None = None,
) -> Agent:
    agent = Agent(
        agent_type=AgentType.RUNNING,
        cl_name=f"{_AGENT_SESSION}--gate",
        project_file="/tmp/test.sase",
        status="STARTING",
        start_time=_GATE_START,
        raw_suffix=_GATE_SUFFIX,
        parent_timestamp=_ROOT_SUFFIX,
        role_suffix="--gate",
    )
    enrich_agent_from_meta_wire(
        agent,
        AgentMetaWire(
            name=f"{_AGENT_SESSION}--gate",
            agent_session_turn=AgentSessionTurnWire(
                kind="gate",
                id=gate_id,
                state=state,
                start_status=start_status,
                stop_status=stop_status,
                next_action=next_action,
                gate=AgentSessionTurnGateWire(kind=kind, accent=accent),
            ),
            agent_session=_AGENT_SESSION,
            agent_session_role="gate",
            role_suffix="--gate",
        ),
        waiting=None,
    )
    return agent


def _coder(*, status: str) -> Agent:
    return _handoff_member(status=status, role="code")


def _handoff_member(*, status: str, role: str) -> Agent:
    return Agent(
        agent_type=AgentType.RUNNING,
        cl_name=f"{_AGENT_SESSION}--{role}",
        project_file="/tmp/test.sase",
        status=status,
        start_time=_CODE_START,
        run_start_time=_CODE_START,
        raw_suffix=_CODE_SUFFIX,
        parent_timestamp=_ROOT_SUFFIX,
        role_suffix=f"--{role}",
        agent_name=f"{_AGENT_SESSION}--{role}",
        agent_session=_AGENT_SESSION,
        agent_session_role=role,
    )


def test_pending_tale_gate_projects_tale_and_mirrors_gate_pair_onto_container() -> None:
    root = _root()
    planner = _planner_step()
    gate = _gate_member(
        state="pending", start_status="TALE", stop_status="TALE APPROVED"
    )

    _apply_status_overrides([root, gate], [planner])

    assert root.status == "TALE"
    assert gate.status == "TALE"
    assert planner.status == "DONE"
    assert root.gate_start_status == gate.gate_start_status == "TALE"
    assert root.gate_stop_status == gate.gate_stop_status == "TALE APPROVED"
    assert root.gate_state == gate.gate_state == "pending"
    assert root.gate_accent == gate.gate_accent == "#FF87AF"


def test_pending_epic_gate_projects_epic_onto_container() -> None:
    root = _root()
    planner = _planner_step()
    gate = _gate_member(
        state="pending",
        start_status="EPIC",
        stop_status="EPIC APPROVED",
        accent="#D787FF",
    )

    _apply_status_overrides([root, gate], [planner])

    assert root.status == "EPIC"
    assert gate.status == "EPIC"
    assert planner.status == "DONE"


def test_pending_question_gate_projects_question_onto_container() -> None:
    root = _root()
    planner = _planner_step()
    gate = _gate_member(
        state="pending",
        start_status="QUESTION",
        stop_status="ANSWERED",
        accent="#5FD7FF",
        kind="question",
    )

    _apply_status_overrides([root, gate], [planner])

    assert root.status == "QUESTION"
    assert gate.status == "QUESTION"
    assert planner.status == "DONE"


def test_settled_approve_and_commit_gate_projects_tale_approved() -> None:
    root = _root()
    planner = _planner_step()
    gate = _gate_member(
        state="answered", start_status="TALE", stop_status="TALE APPROVED"
    )

    _apply_status_overrides([root, gate], [planner])

    assert root.status == "TALE APPROVED"
    assert gate.status == "TALE APPROVED"
    assert planner.status == "DONE"
    assert root.gate_start_status == gate.gate_start_status == "TALE"
    assert root.gate_stop_status == gate.gate_stop_status == "TALE APPROVED"
    assert root.gate_state == gate.gate_state == "answered"
    assert root.gate_accent == gate.gate_accent
    assert agent_status_bucket(root) == "Running"


def test_settled_approve_gate_projects_plan_approved() -> None:
    root = _root()
    planner = _planner_step(plan_action="approve")
    gate = _gate_member(
        state="answered", start_status="PLAN", stop_status="PLAN APPROVED"
    )

    _apply_status_overrides([root, gate], [planner])

    assert root.status == "PLAN APPROVED"
    assert gate.status == "PLAN APPROVED"
    assert planner.status == "DONE"


def test_pending_tale_gate_with_early_approval_metadata_keeps_planner_done() -> None:
    root = _root()
    planner = _planner_step(plan_action="tale")
    gate = _gate_member(
        state="pending", start_status="TALE", stop_status="TALE APPROVED"
    )

    _apply_status_overrides([root, gate], [planner])

    assert root.status == "TALE"
    assert gate.status == "TALE"
    assert planner.status == "DONE"


def test_legacy_planner_without_gate_id_keeps_sticky_tale_approval() -> None:
    root = _root()
    planner = _planner_step(plan_action="tale", gate_id=None)

    _apply_status_overrides([root], [planner])

    assert planner.status == "TALE APPROVED"


def test_settled_reject_gate_projects_plan_rejected() -> None:
    root = _root()
    planner = _planner_step()
    gate = _gate_member(
        state="answered", start_status="TALE", stop_status="PLAN REJECTED"
    )

    _apply_status_overrides([root, gate], [planner])

    assert root.status == "PLAN REJECTED"
    assert gate.status == "PLAN REJECTED"
    assert planner.status == "DONE"


def test_settled_feedback_gate_projects_feedback() -> None:
    root = _root()
    planner = _planner_step()
    gate = _gate_member(state="answered", start_status="TALE", stop_status="FEEDBACK")

    _apply_status_overrides([root, gate], [planner])

    assert root.status == "FEEDBACK"
    assert gate.status == "FEEDBACK"
    assert planner.status == "DONE"


def test_settled_question_gate_projects_answered() -> None:
    root = _root()
    planner = _planner_step()
    gate = _gate_member(
        state="answered",
        start_status="QUESTION",
        stop_status="ANSWERED",
        kind="question",
    )

    _apply_status_overrides([root, gate], [planner])

    assert root.status == "ANSWERED"
    assert gate.status == "ANSWERED"
    assert agent_status_bucket(root) == "Running"
    assert planner.status == "DONE"


def test_settled_gate_with_running_coder_is_working_tale() -> None:
    """R-1's guard: deleting active_approved_plan_handoff_status regresses this."""
    root = _root(plan_action="tale")
    planner = _planner_step()
    gate = _gate_member(
        state="answered", start_status="TALE", stop_status="TALE APPROVED"
    )
    coder = _coder(status="RUNNING")

    _apply_status_overrides([root, gate, coder], [planner])

    assert root.status == "WORKING TALE"
    assert coder.status == "WORKING TALE"


def test_settled_gate_with_completed_coder_is_tale_done() -> None:
    """Guard for is_completed_plan_handoff_child / done_handoff_status."""
    root = _root(plan_action="tale")
    planner = _planner_step()
    gate = _gate_member(
        state="answered", start_status="TALE", stop_status="TALE APPROVED"
    )
    coder = _coder(status="DONE")

    _apply_status_overrides([root, gate, coder], [planner])

    assert root.status == "TALE DONE"
    assert coder.status == "TALE DONE"


def test_live_markerless_handoff_without_gate_shows_running() -> None:
    """W1: a live planner whose workflow markers already say DONE stays RUNNING."""
    root = _root()
    root.runner_is_live = True
    root.plan_times = [_PLAN_TIME]
    planner = _planner_step()

    _apply_status_overrides([root], [planner])

    assert root.status == "RUNNING"
    assert agent_status_bucket(root) == "Running"
    assert planner.status == "DONE"


def test_markerless_handoff_with_dead_runner_keeps_done() -> None:
    """W1 with the runner not live keeps the workflow-marker DONE."""
    root = _root()
    root.plan_times = [_PLAN_TIME]
    planner = _planner_step()

    _apply_status_overrides([root], [planner])

    assert root.status == "DONE"
    assert agent_status_bucket(root) == "Done"


def test_settled_gate_still_shows_tale_approved() -> None:
    """W2: a settled gate still publishes TALE APPROVED onto the container."""
    root = _root()
    root.runner_is_live = True
    planner = _planner_step()
    gate = _gate_member(
        state="answered", start_status="TALE", stop_status="TALE APPROVED"
    )

    _apply_status_overrides([root, gate], [planner])

    assert root.status == "TALE APPROVED"
    assert agent_status_bucket(root) == "Running"


def test_running_coder_still_shows_working_tale() -> None:
    root = _root(plan_action="tale")
    root.runner_is_live = True
    planner = _planner_step()
    gate = _gate_member(
        state="answered", start_status="TALE", stop_status="TALE APPROVED"
    )
    coder = _coder(status="RUNNING")
    coder.runner_is_live = True

    _apply_status_overrides([root, gate, coder], [planner])

    assert root.status == "WORKING TALE"
    assert coder.status == "WORKING TALE"


def test_running_handoff_display_labels_are_hijack_aliases() -> None:
    """A future RUNNING-member display label must stay in the hijack alias set."""
    cases = (
        (_root(plan_action="tale"), _coder(status="RUNNING")),
        (_root(plan_action="approve"), _coder(status="RUNNING")),
        (_root(), _handoff_member(status="RUNNING", role="epic")),
        (_root(), _handoff_member(status="RUNNING", role="commit")),
    )
    for parent, child in cases:
        label = active_approved_plan_handoff_status(parent, child)
        assert label is not None
        assert label in RUNNING_DISPLAY_ALIAS_STATUSES


def test_done_json_backed_root_keeps_done_even_when_runner_live() -> None:
    root = _root()
    root.agent_type = AgentType.RUNNING
    root.runner_is_live = True
    root.plan_times = [_PLAN_TIME]
    planner = _planner_step()

    _apply_status_overrides([root], [planner])

    assert root.status == "DONE"
    assert agent_status_bucket(root) == "Done"


def test_coder_in_finalizer_phase_still_renders_finalizing() -> None:
    root = _root(plan_action="tale")
    root.runner_is_live = True
    planner = _planner_step()
    gate = _gate_member(
        state="answered", start_status="TALE", stop_status="TALE APPROVED"
    )
    coder = _coder(status="RUNNING")
    coder.runner_is_live = True
    coder.finalizer_status = finalizer_status_from_mapping(
        {
            "schema_version": 1,
            "phase": "executing",
            "run_id": "abc123",
            "started_at": 1.0,
            "updated_at": 2.0,
            "instance_count": 1,
            "instances": [{"id": "commit", "status": "running"}],
        }
    )

    _apply_status_overrides([root, gate, coder], [planner])

    assert root.status == "WORKING TALE"
    assert coder.status == "WORKING TALE"
    assert presented_status_label(coder) == "FINALIZING"


def _custom_gate(
    label: str = "ANSWERED",
    *,
    state: str = "answered",
    next_action: str | None = None,
) -> Agent:
    return _gate_member(
        state=state,
        start_status="REPAIR?",
        stop_status=label,
        kind="custom",
        next_action=next_action,
    )


def _assert_survives_slot_refresh(
    rows: list[Agent], expected: list[tuple[str, str]]
) -> None:
    """Statuses hold through both runner-slot refresh paths."""
    assert [(row.status, agent_status_bucket(row)) for row in rows] == expected
    for effective_limit in (None, 10):
        refresh_runner_slot_context(rows, effective_limit=effective_limit)
        assert [(row.status, agent_status_bucket(row)) for row in rows] == expected


@pytest.mark.parametrize("state", ["answered", "completed"])
@pytest.mark.parametrize("label", ["ANSWERED", "APPLIED", "WAITING", "QUEUED"])
def test_custom_gate_without_followup_ends_the_session(label: str, state: str) -> None:
    root = _root()
    gate = _custom_gate(label, state=state)

    _apply_status_overrides([root, gate], [_planner_step()])

    assert root.wait_display_source is None
    _assert_survives_slot_refresh([root, gate], [("DONE", "Done"), (label, "Done")])


@pytest.mark.parametrize("label", ["ANSWERED", "QUEUED"])
@pytest.mark.parametrize(
    ("state", "next_action", "facts", "bucket"),
    [
        pytest.param("answered", "Continue.", {}, "Done", id="not-launched-yet"),
        pytest.param(
            "answered",
            "Continue.",
            {
                "gate_followup_outcome": "not-launchable",
                "gate_followup_error": "no workspace",
            },
            "Done",
            id="failed-launch",
        ),
        pytest.param("stopped", None, {}, "Done", id="cancelled"),
        pytest.param("timeout", None, {}, "Failed", id="timed-out"),
        pytest.param(
            "answered", None, {"gate_followup_requested": None}, "Done", id="unknown"
        ),
        pytest.param(
            "answered", None, {"gate_followup_error": "bad policy"}, "Done", id="error"
        ),
        pytest.param(
            "answered",
            None,
            {"gate_followup_outcome": "launched"},
            "Done",
            id="outcome",
        ),
        pytest.param(
            "answered", None, {"gate_followup_agent": "alpha--1"}, "Done", id="agent"
        ),
    ],
)
def test_custom_gate_keeps_its_label_on_the_session_unless_it_ended_it(
    label: str,
    state: str,
    next_action: str | None,
    facts: dict[str, object],
    bucket: str,
) -> None:
    root = _root()
    gate = _custom_gate(label, state=state, next_action=next_action)
    assert gate.gate_followup_requested is (next_action is not None)
    for name, value in facts.items():
        setattr(gate, name, value)

    _apply_status_overrides([root, gate], [_planner_step()])

    _assert_survives_slot_refresh([root, gate], [(label, bucket), (label, bucket)])


@pytest.mark.parametrize(
    ("root_type", "expected"),
    [
        # Only workflow markers say DONE, so a live runner is still finishing.
        (AgentType.WORKFLOW, ("RUNNING", "Running")),
        # ``done.json`` is final even while its runner exits.
        (AgentType.RUNNING, ("DONE", "Done")),
    ],
)
def test_ended_session_with_live_runner_follows_its_completion_marker(
    root_type: AgentType, expected: tuple[str, str]
) -> None:
    root = _root()
    root.agent_type = root_type
    root.runner_is_live = True

    _apply_status_overrides([root, _custom_gate()], [_planner_step()])

    assert (root.status, agent_status_bucket(root)) == expected


def test_custom_gate_with_launched_successor_mirrors_the_successor() -> None:
    root = _root()
    gate = _custom_gate(next_action="Continue.")
    gate.gate_followup_outcome = "launched"
    gate.gate_followup_agent = f"{_AGENT_SESSION}--1"
    successor = _handoff_member(status="RUNNING", role="1")

    _apply_status_overrides([root, gate, successor], [_planner_step()])

    assert (root.status, agent_status_bucket(root)) == ("RUNNING", "Running")


def test_waiting_successor_still_outranks_a_gate_labeled_like_a_queue() -> None:
    root = _root()
    gate = _custom_gate("QUEUED", next_action="Continue.")
    successor = _handoff_member(status="WAITING", role="1")

    _apply_status_overrides([root, gate, successor], [_planner_step()])

    assert root.status == "WAITING"
    assert root.wait_display_source is successor
    assert gate.status == "QUEUED"
