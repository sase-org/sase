"""Parked runner-slot wait persistence for agents."""

from __future__ import annotations

from dataclasses import replace
from typing import TYPE_CHECKING

from sase.agent.status_buckets import runner_slot_display_status

from ..proc_actions import TrackedProcCompletion
from ._wait_helpers import prompt_wait_spec, set_row_urgency, urgency_payload

if TYPE_CHECKING:
    from ...models import Agent
    from ...modals import WaitModalResult


def _capacity_wait_label(result: WaitModalResult, source: str | None) -> str:
    """Return the live-runner notification capacity fragment.

    *source* names the role or the urgency level whose own limit stays in force.
    """
    if source is not None:
        return f"{source} limit"
    if result.capacity is not None:
        return f"capacity budget {result.capacity}"
    if result.capacity_multiplier is not None:
        from sase.macro.queue_directive import format_queue_capacity_multiplier

        formatted = format_queue_capacity_multiplier(result.capacity_multiplier)
        label = formatted if formatted is not None else str(result.capacity_multiplier)
        return f"capacity budget {label}"
    return "global runner cap"


class AgentWaitRunnerMixin:
    """Mixin updating a parked slot wait in place for the next runner poll."""

    def _apply_live_runner_wait(
        self,
        artifacts_dir: str,
        agent: Agent,
        result: WaitModalResult,
    ) -> None:
        """Update a parked slot wait in place for the next runner poll."""
        from sase.macro.directive_edit import PromptWaitDirective

        update_wait_priority = (
            result.run_now or result.priority is not None or result.update_priority
        )
        effective_priority = (
            result.priority
            if update_wait_priority
            else agent.wait_priority
            if agent.wait_priority_explicit
            else None
        )
        from ._wait_helpers import authored_result_beads

        wait_spec = prompt_wait_spec(result, agent)
        if wait_spec is not None and effective_priority is not None:
            wait_spec = replace(wait_spec, priority=effective_priority)
        turn_set = set(wait_spec.turn_target_agents) if wait_spec is not None else set()
        runner_follow = (
            list(wait_spec.epic_follow_agents)
            if wait_spec is not None and wait_spec.epic_follow_agents is not None
            else [
                n
                for n in (getattr(agent, "wait_for_epics_of", None) or [])
                if n in list(result.agents) and n not in turn_set
            ]
        )
        runner_beads = list(authored_result_beads(result, agent))
        prior_runners = agent.queue_capacity
        prior_explicit = agent.queue_capacity_explicit
        prior_multiplier = agent.queue_capacity_multiplier
        prior_role = agent.queue_capacity_role
        prior_urgency = agent.queue_capacity_urgency
        prior_bounded = agent.queue_capacity_bounded
        # The modal shows the limit of a role or an urgency level as unset. Leaving
        # it so keeps the limit, in the row and in the queue marker, until the
        # runner's next poll.
        kept_source = None
        if result.capacity is None and result.capacity_multiplier is None:
            if prior_role is not None:
                kept_source = f"{prior_role} role"
            elif prior_urgency is not None:
                kept_source = f"urgency level {prior_urgency}"
        prior_level = (agent.urgency_level, agent.urgency_source)
        prior_waiting_for = list(agent.waiting_for)
        prior_waiting_for_beads = list(agent.waiting_for_beads)
        prior_waiting_for_hoods = list(agent.waiting_for_hoods)
        prior_wait_for_epics_of = list(getattr(agent, "wait_for_epics_of", None) or [])
        prior_wait_epic_follows = list(getattr(agent, "wait_epic_follows", None) or [])
        prior_wait_turn_bindings = list(
            getattr(agent, "wait_turn_bindings", None) or []
        )
        prior_wait_duration = agent.wait_duration
        prior_wait_until = agent.wait_until
        prior_priority = agent.wait_priority
        prior_priority_explicit = agent.wait_priority_explicit
        prior_priority_urgency = agent.wait_priority_urgency
        generation = object()
        agent._directive_generation = generation  # type: ignore[attr-defined]
        from ..agent_durable import submit_agent_directive

        def _on_complete(
            completion: TrackedProcCompletion[object],
        ) -> None:
            if completion.collision or completion.success:
                return
            if getattr(agent, "_directive_generation", None) is not generation:
                return
            if prior_multiplier is not None and prior_runners is None:
                agent.set_queue_capacity(
                    None,
                    explicit=prior_explicit,
                    multiplier=prior_multiplier,
                    role=prior_role,
                    urgency_level=prior_urgency,
                    bounded=prior_bounded,
                )
            else:
                agent.set_queue_capacity(
                    prior_runners,
                    explicit=prior_explicit,
                    role=prior_role,
                    urgency_level=prior_urgency,
                    bounded=prior_bounded,
                )
            agent.urgency_level, agent.urgency_source = prior_level
            agent.waiting_for = prior_waiting_for
            agent.waiting_for_beads = prior_waiting_for_beads
            agent.waiting_for_hoods = prior_waiting_for_hoods
            if hasattr(agent, "wait_for_epics_of"):
                agent.wait_for_epics_of = prior_wait_for_epics_of
            if hasattr(agent, "wait_epic_follows"):
                agent.wait_epic_follows = prior_wait_epic_follows
            if hasattr(agent, "wait_turn_bindings"):
                agent.wait_turn_bindings = prior_wait_turn_bindings
            agent.wait_duration = prior_wait_duration
            agent.wait_until = prior_wait_until
            agent.wait_priority = prior_priority
            agent.wait_priority_explicit = prior_priority_explicit
            agent.wait_priority_urgency = prior_priority_urgency
            self.notify(  # type: ignore[attr-defined]
                f"Runner wait persist failed: {completion.message}",
                severity="error",
            )
            refresh = getattr(self, "_schedule_agents_async_refresh", None)
            if callable(refresh):
                refresh(source="agent-runner-wait-persist-failed")

        # Without any condition left the edit still says what it removed, so that
        # the prompt keeps a typed priority that nobody touched.
        prompt_spec = wait_spec or PromptWaitDirective(priority=effective_priority)
        wait_payload = {
            "agents": list(prompt_spec.agents),
            "beads": list(prompt_spec.beads),
            "hoods": list(prompt_spec.hoods),
            "priority": prompt_spec.priority,
            "clear_priority": update_wait_priority and prompt_spec.priority is None,
            "capacity": prompt_spec.capacity,
            "capacity_multiplier": prompt_spec.capacity_multiplier,
            "clear_capacity": (
                prompt_spec.capacity is None and prompt_spec.capacity_multiplier is None
            ),
            "time_token": prompt_spec.time_token,
            "epic_follow_agents": (
                list(prompt_spec.epic_follow_agents)
                if prompt_spec.epic_follow_agents is not None
                else None
            ),
            "turn_target_agents": list(prompt_spec.turn_target_agents),
        }
        submitted = submit_agent_directive(
            self,
            artifacts_dir=artifacts_dir,
            payload={
                "prompt": {"kind": "set_wait", "wait": wait_payload},
                "wait": {
                    "beads": runner_beads,
                    "hoods": list(result.hoods),
                    "names": list(result.agents),
                    "wait_for_epics_of": list(runner_follow),
                    "turn_target_agents": list(
                        wait_spec.turn_target_agents if wait_spec is not None else ()
                    ),
                    "update_wait_priority": update_wait_priority,
                    "update_wait_runners": True,
                    "wait_priority": result.priority,
                    "wait_runners": result.capacity,
                    "queue_capacity_multiplier": result.capacity_multiplier,
                },
                "waiting": {
                    "beads": runner_beads,
                    "hoods": list(result.hoods),
                    "names": list(result.agents),
                    "wait_for_epics_of": list(runner_follow),
                    "turn_target_agents": list(
                        wait_spec.turn_target_agents if wait_spec is not None else ()
                    ),
                    "update_wait_priority": update_wait_priority,
                    "update_wait_runners": kept_source is None,
                    "wait_priority": result.priority,
                    "wait_runners": result.capacity,
                    "queue_capacity_multiplier": result.capacity_multiplier,
                },
                **urgency_payload(result),
            },
            cl_name=agent.cl_name or agent.display_name or "agent",
            display_name=f"Persist runner wait: {agent.display_name}",
            on_complete=_on_complete,
        )
        if not submitted:
            return
        set_row_urgency(agent, result)
        agent.waiting_for = list(result.agents)
        agent.waiting_for_beads = list(runner_beads)
        agent.waiting_for_hoods = list(result.hoods)
        if hasattr(agent, "wait_for_epics_of"):
            agent.wait_for_epics_of = list(runner_follow)
        if hasattr(agent, "wait_turn_bindings"):
            keep_turns = set(
                wait_spec.turn_target_agents if wait_spec is not None else ()
            )
            agent.wait_turn_bindings = [
                binding
                for binding in (agent.wait_turn_bindings or [])
                if getattr(binding, "name", None) in keep_turns
            ]
        if hasattr(agent, "wait_epic_follows"):
            agent.wait_epic_follows = [
                view
                for view in (agent.wait_epic_follows or [])
                if getattr(view, "target", None) in set(runner_follow)
            ]
        agent.wait_duration = None
        agent.wait_until = None
        if kept_source is None:
            agent.set_queue_capacity(
                result.capacity,
                explicit=(result.capacity, result.capacity_multiplier) != (None, None),
                multiplier=result.capacity_multiplier,
            )
        if update_wait_priority:
            agent.wait_priority = result.priority
            agent.wait_priority_explicit = result.priority is not None
            agent.wait_priority_urgency = None
        agent.status = runner_slot_display_status(
            agent.status,
            slot_queued=True,
        )
        from ._roster_generation import notify_roster_status_mutation

        notify_roster_status_mutation(self)
        if (
            result.update_urgency
            and result.urgency is not None
            and result.capacity is None
            and result.capacity_multiplier is None
        ):
            kept_source = f"urgency level {result.urgency}"
        label = _capacity_wait_label(result, kept_source)
        if result.priority is not None:
            label = f"{label}, priority {result.priority}"
        self.notify(f"Capacity wait: {label}")  # type: ignore[attr-defined]
        self._refresh_agents_display(list_changed=False)  # type: ignore[attr-defined]


__all__ = ["AgentWaitRunnerMixin"]
