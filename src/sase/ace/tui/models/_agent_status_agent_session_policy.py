"""Status policy for concrete sequential agent session handoff rows."""

from sase.agent.status_buckets import (
    EPIC_APPROVED_STATUS,
    LEGEND_APPROVED_STATUS,
    PLAN_APPROVED_STATUS,
    PLAN_COMMITTED_STATUS,
    TALE_APPROVED_STATUS,
    WORKING_PLAN_STATUS,
    WORKING_TALE_STATUS,
)
from sase.plan_chain import canonical_plan_chain_suffix

from ._agent_status_agent_session_core import (
    has_later_agent_session_continuation,
    is_main_workflow_agent_step,
    is_root_plan_workflow,
    root_child_suffix,
)
from ._agent_status_roles import agent_session_role
from .agent import Agent


APPROVED_PLANNER_ACTIONS = frozenset({"approve", "tale"})
PLANNER_AGENT_SESSION_ROLES = frozenset({"plan", "feedback"})


def _question_answered(agent: Agent) -> bool:
    """Whether the agent's question has a persisted response.

    Local rows carry the response path; remote rows carry only the derived flag.
    """
    return bool(agent.question_response_path) or agent.question_answered


def done_handoff_status(parent: Agent, child: Agent) -> str:
    if (
        parent.plan_action == "tale"
        or child.plan_action == "tale"
        or parent.status in {TALE_APPROVED_STATUS, "TALE DONE"}
    ):
        return "TALE DONE"
    return "PLAN DONE"


def active_approved_plan_handoff_status(parent: Agent, child: Agent) -> str | None:
    """Return the visible status for an active approved-plan handoff."""
    if (
        not child.is_agent_session_member_child
        or child.agent_session_parallel
        or child.status != "RUNNING"
    ):
        return None

    role = agent_session_role(child)
    if role == "epic":
        if parent.plan_action == "legend" or parent.status in {
            LEGEND_APPROVED_STATUS,
            "LEGEND CREATED",
        }:
            return LEGEND_APPROVED_STATUS
        return EPIC_APPROVED_STATUS
    if role == "commit":
        return PLAN_COMMITTED_STATUS
    if role != "code":
        return None

    if (
        parent.plan_action == "tale"
        or child.plan_action == "tale"
        or parent.status in {TALE_APPROVED_STATUS, "TALE DONE"}
    ):
        return WORKING_TALE_STATUS
    return WORKING_PLAN_STATUS


def is_completed_plan_handoff_child(agent: Agent) -> bool:
    """Return True for completed approved-plan continuation rows."""
    if agent.agent_session_parallel or agent.status != "DONE":
        return False
    role = agent_session_role(agent)
    if role == "code":
        return True
    if role == "feedback" and _question_answered(agent):
        return True
    return False


def is_completed_epic_followup_child(agent: Agent) -> bool:
    """Return True for legacy completed epic creation follow-up rows."""
    return (
        not agent.agent_session_parallel
        and agent.status == "DONE"
        and agent_session_role(agent) == "epic"
    )


def _decision_published_by_gate_turn(agent: Agent) -> bool:
    """Return True when a gate turn, not this row, publishes its decision.

    An agent that creates a gate turn records the gate's id in its own
    ``agent_meta.json`` before handing off, so a creator row carries
    ``gate_id`` without being the gate member (``is_gate`` is role-based).
    From that point the gate turn owns the decision status for its whole
    settled/pending pair, and the creating agent turn keeps its own terminal
    status. Legacy pre-gate-turn agent sessions record no ``gate_id`` and keep the
    historical planner label, because they have no gate node to carry it.
    """
    return bool(agent.gate_id) and not agent.is_gate


def approved_followup_planner_status(agent: Agent) -> str | None:
    """Return the legacy approved status for a no-gate-turn planner."""
    if (
        _decision_published_by_gate_turn(agent)
        or agent.parent_timestamp is None
        or agent.agent_session_parallel
        or agent_session_role(agent) not in PLANNER_AGENT_SESSION_ROLES
    ):
        return None
    if not agent.plan_times:
        return None
    if agent.plan_action not in APPROVED_PLANNER_ACTIONS:
        return None
    if agent.plan_action == "tale":
        return TALE_APPROVED_STATUS
    return PLAN_APPROVED_STATUS


def is_answered_continuation_asker(
    agent: Agent,
    children_by_parent: dict[str, list[Agent]],
) -> bool:
    """Return True for a session child whose answered question handed off."""
    if agent.status != "DONE":
        return False
    if not agent.parent_timestamp or not agent.is_agent_session_member_child:
        return False
    if not agent.questions_times or not _question_answered(agent):
        return False
    return has_later_agent_session_continuation(agent, children_by_parent)


def is_answered_root_asker_step(
    agent: Agent,
    parent_by_suffix: dict[str, Agent],
    children_by_parent: dict[str, list[Agent]],
) -> bool:
    """Return True for a session root's own step whose answer handed off.

    A rename-on-attach root's own work renders as its concrete ``main``
    workflow step, which is a workflow-step child rather than a session-member
    child, so :func:`is_answered_continuation_asker` skips it. Plan-chain roots
    are excluded because their question state is now owned by gate-turn rows.
    """
    if agent.status != "DONE":
        return False
    if not agent.parent_timestamp or not agent.is_workflow_step_child:
        return False
    if not is_main_workflow_agent_step(agent):
        return False
    if not agent.questions_times or not _question_answered(agent):
        return False
    parent = parent_by_suffix.get(agent.parent_timestamp)
    if parent is None or not parent.is_agent_session_root_entry:
        return False
    if is_root_plan_workflow(parent):
        return False
    if canonical_plan_chain_suffix(agent.role_suffix) != root_child_suffix(parent):
        return False
    return has_later_agent_session_continuation(agent, children_by_parent)
