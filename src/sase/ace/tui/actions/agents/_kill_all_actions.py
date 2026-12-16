"""Kill-all and mixed kill/dismiss confirmation actions."""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from ...models import Agent


class AgentKillAllActionsMixin:
    """Mixin for kill-all Agents tab actions."""

    def _kill_and_dismiss_all_agents(self) -> None:
        """Kill all running agents and dismiss all done agents (double-confirm)."""
        self._kill_and_dismiss_agents_from(
            self._agents_in_focused_panel(),  # type: ignore[attr-defined]
            empty_message="No agents to kill or dismiss",
        )

    def _kill_and_dismiss_all_agents_global(self) -> None:
        """Kill running and dismiss done agents across all loaded panels."""
        from ._agent_tabs import bulk_scope_label_for_owner

        self._kill_and_dismiss_agents_from(
            list(self._agents),  # type: ignore[attr-defined]
            empty_message="No agents to kill or dismiss",
            scope_label=bulk_scope_label_for_owner(self),
        )

    def _kill_and_dismiss_agents_from(
        self,
        agents: list[Agent],
        *,
        empty_message: str,
        scope_label: str | None = None,
    ) -> None:
        """Kill running and dismiss done agents from a candidate list."""
        from ._clan_cleanup import expand_clan_containers_for_cleanup
        from ._core import DISMISSABLE_STATUSES
        from ._remote_lifecycle import is_remote_fleet_agent

        original_selection = list(agents)
        agents = expand_clan_containers_for_cleanup(
            agents,
            self._agents_with_children,  # type: ignore[attr-defined]
        )
        remote_agents = [agent for agent in agents if is_remote_fleet_agent(agent)]
        agents = [agent for agent in agents if not is_remote_fleet_agent(agent)]
        if remote_agents:
            self._confirm_remote_stop(remote_agents)  # type: ignore[attr-defined]

        from ._named_proc_dismiss import (
            partition_named_procs,
            named_proc_count_phrase,
        )

        from ._marking_kill import (
            gate_is_waiting,
            live_decision_gate_skip_line,
            partition_live_decision_gates,
        )

        others, named_procs, _active = partition_named_procs(agents)
        # Like active named procs, a gate whose decision is running is left
        # alone: its row pid is the decision run, never a kill target.
        others, live_gates = partition_live_decision_gates(others)
        skip_line = live_decision_gate_skip_line(len(live_gates)) if live_gates else ""
        pending_gates = [agent for agent in others if gate_is_waiting(agent)]
        pending_ids = {agent.identity for agent in pending_gates}
        others = [agent for agent in others if agent.identity not in pending_ids]
        killable = [
            a
            for a in others
            if a.pid is not None and a.status not in DISMISSABLE_STATUSES
        ]
        dismissable = [
            a
            for a in others
            if a.status in DISMISSABLE_STATUSES and a.raw_suffix is not None
        ]

        if not killable and not dismissable and not named_procs and not pending_gates:
            if remote_agents:
                return
            self.notify(skip_line or empty_message, severity="warning")  # type: ignore[attr-defined]
            return

        # Build description showing both groups.
        desc_parts: list[str] = []
        from ._confirmation_sase_agents import confirmation_sase_agent_summary

        loaded_agents = self._agents_with_children  # type: ignore[attr-defined]
        if killable:
            desc_parts.extend(
                confirmation_sase_agent_summary(
                    killable,
                    loaded_agents,
                    include_running_agent_session_members=True,
                ).subject_lines("Kill")
            )
        if dismissable:
            desc_parts.extend(
                confirmation_sase_agent_summary(
                    dismissable,
                    loaded_agents,
                ).subject_lines("Dismiss")
            )
        if named_procs:
            desc_parts.append(f"Dismiss {named_proc_count_phrase(len(named_procs))}")
        if pending_gates:
            noun = "gate" if len(pending_gates) == 1 else "gates"
            desc_parts.append(f"Cancel {len(pending_gates)} {noun}")
        if skip_line:
            desc_parts.append(skip_line)
        agent_description = "\n".join(desc_parts)

        from ...modals import ConfirmKillAllModal

        def on_dismiss(confirmed: bool | None) -> None:
            if not confirmed:
                return
            from ._clan_cleanup import cancel_pending_batches_for_clan_selection

            try:
                cancel_pending_batches_for_clan_selection(original_selection)
            except Exception as exc:
                self.notify(  # type: ignore[attr-defined]
                    f"Cleanup stopped because batch cancellation failed: {exc}",
                    severity="error",
                )
                return
            if killable or dismissable or pending_gates:
                self._do_bulk_kill_agents(  # type: ignore[attr-defined]
                    killable, dismissable, [], pending_gates
                )
            if named_procs:
                self._dismiss_named_proc_rows(named_procs)  # type: ignore[attr-defined]

        self.push_screen(  # type: ignore[attr-defined]
            ConfirmKillAllModal(agent_description, scope_label), on_dismiss
        )
