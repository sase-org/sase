"""Owner slots for relaunching one task bead's worker or declared swarm."""

from __future__ import annotations

from typing import TYPE_CHECKING

from sase.bead.cli_work_cleanup_types import (
    BeadWorkLaunchSelection,
    BeadWorkSlot,
    TaskLaunch,
)

if TYPE_CHECKING:
    from sase.bead.work_types import ResearchPromptPlan


def task_launch(task_id: str, research_plan: ResearchPromptPlan | None) -> TaskLaunch:
    """Return the shape that *task_id* launches in."""
    if research_plan is None:
        return TaskLaunch(task_id)
    return TaskLaunch(
        task_id,
        research_plan.clan,
        swarm_owner=None if research_plan.declared else research_plan.lead_name,
    )


def task_work_slots(task_id: str, assignee: str) -> tuple[BeadWorkSlot, ...]:
    """Return the slots for a launch as one worker named after the task.

    The task's name may belong to the clan of a finished swarm, which the worker
    then replaces.
    """
    slots = [
        BeadWorkSlot(
            slot_id=task_id,
            owner_name=task_id,
            expected_bead_id=task_id,
            launch_name=task_id,
            task_role="worker",
        )
    ]
    if assignee and assignee != task_id:
        slots.append(
            BeadWorkSlot(
                slot_id=task_id,
                owner_name=assignee,
                expected_bead_id=task_id,
                launch_name=task_id,
                task_role="former",
            )
        )
    return tuple(slots)


def research_task_work_slots(
    task_id: str,
    assignee: str,
    research_plan: ResearchPromptPlan,
) -> tuple[BeadWorkSlot, ...]:
    """Return one relaunch slot per swarm member, plus a retried owner's.

    A swarm whose clan is named after the task gets a slot for that name as
    well, because a single worker may have run the task under it. A sibling slot tolerates the bead owner as assignee, and also the former
    ``.final`` owner when the planner owns the bead now. A slot never lists its
    own name: that shortcut would skip the live-retry check for that owner.
    """
    shares_task_name = research_plan.clan == task_id
    owners = [research_plan.lead_name]
    if shares_task_name and assignee == task_id:
        owners.append(task_id)
    if research_plan.former_lead_name is not None:
        owners.append(research_plan.former_lead_name)
    slots = [
        BeadWorkSlot(
            slot_id=name,
            owner_name=name,
            expected_bead_id=task_id,
            launch_name=name,
            allowed_bead_assignees=tuple(owner for owner in owners if owner != name),
        )
        for name in research_plan.segment_names
    ]
    if shares_task_name:
        slots.append(
            BeadWorkSlot(
                slot_id=task_id,
                owner_name=task_id,
                expected_bead_id=task_id,
                launch_name=None,
                allow_populated_clan_skip=True,
                task_role="swarm",
            )
        )
        if assignee == task_id:
            return tuple(slots)
    if assignee and assignee not in research_plan.segment_names:
        if not research_plan.declared and _retries_a_member(assignee, research_plan):
            # The retry belongs to the original member's slot. Counting it
            # again would give the task two competing owners on recovery.
            return tuple(slots)
        replaced = (
            research_plan.former_lead_name
            if _is_former_owner(assignee, research_plan)
            else None
        ) or research_plan.lead_name
        slots.append(
            BeadWorkSlot(
                slot_id=replaced,
                owner_name=assignee,
                expected_bead_id=task_id,
                launch_name=replaced,
                task_role=(
                    "" if _retries_a_member(assignee, research_plan) else "former"
                ),
            )
        )
    return tuple(slots)


def _retries_a_member(assignee: str, research_plan: ResearchPromptPlan) -> bool:
    """Whether *assignee* is a retry of a member that this swarm launches too."""
    from sase.core.agent_identity_facade import (
        AgentIdentitySnapshot,
        agent_name_ancestors,
        current_owner_agent_name_key,
    )

    identity = AgentIdentitySnapshot.current()
    members = {
        current_owner_agent_name_key(name, identity)
        for name in research_plan.segment_names
    }
    return any(
        current_owner_agent_name_key(name, identity) in members
        for name in agent_name_ancestors(assignee, identity)
    )


def _is_former_owner(assignee: str, research_plan: ResearchPromptPlan) -> bool:
    """Whether *assignee* is the swarm's former ``.final`` owner or its retry."""
    former = research_plan.former_lead_name
    if former is None or not assignee:
        return False
    from sase.core.agent_identity_facade import (
        AgentIdentitySnapshot,
        agent_name_ancestors,
        current_owner_agent_name_key,
    )

    identity = AgentIdentitySnapshot.current()
    return current_owner_agent_name_key(former, identity) in {
        current_owner_agent_name_key(name, identity)
        for name in (assignee, *agent_name_ancestors(assignee, identity))
    }


def live_former_delivery(
    assignee: str,
    research_plan: ResearchPromptPlan | None,
    selection: BeadWorkLaunchSelection,
) -> tuple[str, ...]:
    """Live members that still deliver the bead for its former ``.final`` owner.

    Moving the bead to the planner is safe only once none of them is running:
    the old lead or its linker would still return and close the bead, and an old
    planner is not bound to it. Live researchers do not matter.
    """
    if research_plan is None or not _is_former_owner(assignee, research_plan):
        return ()
    delivering = {
        research_plan.lead_name,
        research_plan.former_lead_name,
        f"{research_plan.clan}.linker",
    }
    return tuple(
        target.name
        for target in selection.targets
        if target.preserved and target.slot_id in delivering
    )


def former_owner_still_running(
    task_id: str, assignee: str, live: tuple[str, ...]
) -> str:
    return (
        f"Task {task_id} still belongs to {assignee}, and its earlier swarm is "
        f"running ({', '.join(live)}); no new agent was launched. Retry after "
        "it finishes to hand the task to the planner."
    )


def running_elsewhere_reason(selection: BeadWorkLaunchSelection) -> str:
    """Say which agents already run the task in another shape."""
    names = ", ".join(
        dict.fromkeys(target.name for target in selection.running_elsewhere)
    )
    return f"is already running as {names}"


__all__ = [
    "former_owner_still_running",
    "live_former_delivery",
    "research_task_work_slots",
    "running_elsewhere_reason",
    "task_launch",
    "task_work_slots",
]
