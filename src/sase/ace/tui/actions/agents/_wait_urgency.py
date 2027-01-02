"""Changing only an agent's urgency level, which never needs a restart."""

from __future__ import annotations

from typing import TYPE_CHECKING

from ..proc_actions import TrackedProcCompletion
from ._wait_helpers import set_row_urgency, urgency_payload

if TYPE_CHECKING:
    from ...models import Agent
    from ...modals import WaitModalResult
    from ...modals.wait_modal_urgency import WaitUrgencyLevels


def level_turn(agent: Agent) -> Agent:
    """Return the turn whose saved level *agent*'s later turns take.

    That is the turn that waits or runs now. A gate and a monitor turn save no
    level, so the agent's turn before them counts.
    """
    from ...models._queue_budget import row_is_queued
    from ...models.agent import wait_display_agent
    from ...models.agent_session_members import (
        concrete_agent_session_turn_rows,
        is_sequential_agent_session_container,
    )

    if row_is_queued(agent):
        return wait_display_agent(agent)
    if not is_sequential_agent_session_container(agent):
        return agent
    return next(
        (
            turn
            for turn in reversed(concrete_agent_session_turn_rows(agent))
            if turn.artifacts_dir
            and not (turn.is_gate or turn.is_monitor or turn.is_workflow_step_child)
        ),
        agent,
    )


def load_wait_urgency_levels(turn: Agent) -> WaitUrgencyLevels:
    """Return what each level gives *turn* now. This reads files."""
    from sase.config.core import get_max_running_agents
    from sase.core.runner_slots.urgency import urgency_state

    from ...modals.wait_modal_urgency import WaitUrgencyLevel, WaitUrgencyLevels
    from ...models._row_urgency import level_covers_row, level_limits

    state = urgency_state()
    if state is None:
        return WaitUrgencyLevels()
    limits = level_limits(turn, state, float(get_max_running_agents()))
    return WaitUrgencyLevels(
        tuple(
            WaitUrgencyLevel(
                level["level"],
                level["description"],
                limits.get(level["level"]),
                level.get("priority"),
                level_covers_row(turn, level["level"], state),
            )
            for level in state["table"]["levels"]
        ),
        state["profile"],
    )


class AgentWaitUrgencyMixin:
    """Mixin saving a picked level for the turn that runs or waits."""

    def _apply_urgency(self, agent: Agent, result: WaitModalResult) -> None:
        """Save only the level. The running turn goes on, and later ones follow."""
        from ..agent_durable import submit_agent_directive

        turn = level_turn(agent)
        artifacts_dir = turn.artifacts_dir or turn.get_artifacts_dir()
        if not artifacts_dir:
            self.notify("No artifacts directory for agent", severity="warning")  # type: ignore[attr-defined]
            return
        level = result.urgency
        generation = object()
        turn._directive_generation = generation  # type: ignore[attr-defined]
        prior = (turn.urgency_level, turn.urgency_source, turn.queue_capacity_urgency)

        def _reload(source: str) -> None:
            refresh = getattr(self, "_schedule_agents_async_refresh", None)
            if callable(refresh):
                refresh(source=source)

        def _on_complete(completion: TrackedProcCompletion[object]) -> None:
            if completion.collision:
                return
            if completion.success:
                # The limit and priority that the level gives come from the files.
                _reload("agent-urgency-persisted")
                return
            if getattr(turn, "_directive_generation", None) is not generation:
                return
            turn.urgency_level, turn.urgency_source, turn.queue_capacity_urgency = prior
            self.notify(  # type: ignore[attr-defined]
                f"Urgency persist failed: {completion.message}", severity="error"
            )
            _reload("agent-urgency-persist-failed")

        if not submit_agent_directive(
            self,
            artifacts_dir=artifacts_dir,
            payload=urgency_payload(result),
            cl_name=agent.cl_name or agent.display_name or "agent",
            display_name=f"Persist urgency: {agent.display_name}",
            on_complete=_on_complete,
        ):
            return
        set_row_urgency(turn, result)
        from ._roster_generation import notify_roster_status_mutation

        notify_roster_status_mutation(self)
        self.notify(  # type: ignore[attr-defined]
            "Urgency: no level of its own" if level is None else f"Urgency: U{level}"
        )
        self._refresh_agents_display(list_changed=False)  # type: ignore[attr-defined]


__all__ = ["AgentWaitUrgencyMixin", "level_turn", "load_wait_urgency_levels"]
