"""Focused-agent, panel, and group kill action dispatch."""

from __future__ import annotations

from typing import TYPE_CHECKING, Literal

from ._panel_fold_intent import panel_is_collapsed

if TYPE_CHECKING:
    from ...models import Agent
    from ...models.agent import AgentType
    from ...models.agent_groups import GroupRow
    from ...models.agent_tribe_summary import (
        AgentPanelFocus,
        CollapsedAgentPanelFocus,
    )

TabName = Literal["artifacts", "agents", "services"]


class AgentKillActionFlowMixin:
    """Mixin dispatching the kill key for focused agent scopes."""

    current_tab: TabName
    _agents: list[Agent]
    _agents_with_children: list[Agent]
    _marked_agents: set[tuple[AgentType, str, str | None]]
    _current_group_key: tuple[str, ...] | None

    def action_kill_agent(self) -> None:
        """Kill or dismiss agent, or toggle/kill axe on AXE tab."""
        if self.current_tab == "agents":
            from ._archive_actions import guard_archive_live_action

            if guard_archive_live_action(self, "kill_agent"):
                return
        if self.current_tab == "artifacts":
            self.action_toggle_hide_submitted()  # type: ignore[attr-defined]
            return
        if self.current_tab == "services":
            self._toggle_or_kill_axe_view()  # type: ignore[attr-defined]
            return
        if self.current_tab != "agents":
            return

        # Bulk mode: if any marks exist, kill/dismiss the full marked set.
        if self._marked_agents:
            self._bulk_kill_marked_agents()  # type: ignore[attr-defined]
            return

        # A whole panel is an explicit bulk-cleanup selection. The
        # backing ``current_idx`` remains only an expansion anchor and must
        # never fall through to the single-agent path.
        panel_focus = self._resolve_panel_cleanup_focus()
        if panel_focus is not None:
            self._bulk_kill_panel_agents(panel_focus)
            return

        # A focused group banner applies the bulk action to the whole group.
        if self._current_group_key is not None:
            group = self._get_focused_group()
            if group is not None:
                self._bulk_kill_group_agents(group)
                return

        agent = self._get_selected_agent()  # type: ignore[attr-defined]
        if agent is None:
            self.notify("No agent selected", severity="warning")  # type: ignore[attr-defined]
            return

        if agent.status == "HIJACKED" and not agent.is_clan_container:
            from ._hijack_recovery_panel import dismiss_hijacked_agent

            dismiss_hijacked_agent(self, agent)
            return

        from ._remote_lifecycle import is_remote_fleet_agent

        if is_remote_fleet_agent(agent):
            self._confirm_remote_stop([agent])  # type: ignore[attr-defined]
            return

        if agent.is_monitor and agent.monitor_state == "running":
            self._handle_monitor_kill_action(agent)  # type: ignore[attr-defined]
            return

        if agent.is_named_proc:
            from sase.procs import ACTIVE_PROC_STATUSES

            if agent.proc_status in ACTIVE_PROC_STATUSES:
                self._handle_active_named_proc_kill_action(agent)  # type: ignore[attr-defined]
            else:
                self._dismiss_named_proc_rows([agent])  # type: ignore[attr-defined]
            return

        if agent.is_gate:
            from sase.gate_turn.state import gate_state_is_terminal

            from ._marking_kill import gate_decision_is_live

            if not (gate_state_is_terminal(agent.gate_state) or agent.stop_time):
                if gate_decision_is_live(agent):
                    self.notify(  # type: ignore[attr-defined]
                        "Gate is waiting for a decision",
                        severity="warning",
                    )
                    return
                self._handle_pending_gate_kill_action(agent)  # type: ignore[attr-defined]
                return

        if agent.is_clan_container:
            from ._clan_cleanup import clan_members_for_container

            members = clan_members_for_container(
                agent,
                self._agents_with_children,
            )
            if not members:
                self.notify("No agents remain in clan", severity="warning")  # type: ignore[attr-defined]
                return
            container = agent

            def _on_confirm(
                killable_arg: list[Agent],
                dismissable_arg: list[Agent],
                proc_arg: list[Agent],
                gates_arg: list[Agent],
            ) -> None:
                from ._clan_cleanup import cancel_pending_batches_for_clan_selection

                try:
                    cancel_pending_batches_for_clan_selection([container])
                except Exception as exc:
                    self.notify(  # type: ignore[attr-defined]
                        f"Clan cleanup stopped because batch cancellation failed: {exc}",
                        severity="error",
                    )
                    return
                self._do_bulk_kill_agents(  # type: ignore[attr-defined]
                    killable_arg, dismissable_arg, proc_arg, gates_arg
                )

            self._present_bulk_kill_modal(  # type: ignore[attr-defined]
                members,
                header=f"Clan: {agent.agent_clan}",
                on_confirm=_on_confirm,
            )
            return

        cleanup_plan = self._plan_focused_agent_cleanup(agent)  # type: ignore[attr-defined]
        if cleanup_plan.dismiss_items and not cleanup_plan.kill_items:
            self._dismiss_planned_agent(agent, cleanup_plan)  # type: ignore[attr-defined]
            return

        if not cleanup_plan.kill_items:
            self._notify_no_focused_cleanup_action(  # type: ignore[attr-defined]
                cleanup_plan, agent
            )
            return

        from ._confirmation_sase_agents import (
            confirmation_sase_agent_entries,
            format_confirmation_entries,
        )

        desc_parts = ["Sase agent:"]
        desc_parts.extend(
            format_confirmation_entries(
                confirmation_sase_agent_entries(
                    [agent],
                    self._agents_with_children,
                    include_running_agent_session_members=True,
                )
            )
        )
        desc_parts.append(f"Type: {agent.agent_type.value}")
        if agent.workspace_num is not None:
            desc_parts.append(f"Workspace: #{agent.workspace_num}")
        desc_parts.append(f"PID: {agent.pid}")
        agent_description = "\n".join(desc_parts)

        from ...modals import ConfirmKillModal
        from ._hijack_decision import kill_modal_hijack_available

        hijack_available = kill_modal_hijack_available(self, agent)

        def on_dismiss(confirmed: bool | str | None) -> None:
            if confirmed == "hijack":
                self._start_hijack_agent(agent)  # type: ignore[attr-defined]
            elif confirmed:
                self._do_kill_agent(agent, cleanup_plan)  # type: ignore[attr-defined]

        self.push_screen(  # type: ignore[attr-defined]
            ConfirmKillModal(
                agent_description,
                hijack_available=hijack_available,
                workspace_num=agent.workspace_num,
            ),
            on_dismiss,
        )

    def _resolve_panel_cleanup_focus(self) -> AgentPanelFocus | None:
        """Resolve panel focus while preserving collapsed-only test adapters."""
        collapsed_resolver = getattr(self, "_resolve_focused_collapsed_panel", None)
        collapsed_focus = collapsed_resolver() if callable(collapsed_resolver) else None
        if collapsed_focus is not None:
            return collapsed_focus

        panel_group = getattr(self, "_panel_group", None)
        if panel_group is not None and panel_is_collapsed(
            self, panel_group.focused_key
        ):
            return None
        resolver = getattr(self, "_resolve_focused_panel", None)
        return resolver() if callable(resolver) else None

    def _bulk_kill_panel_agents(self, focus: AgentPanelFocus) -> None:
        """Confirm cleanup of the complete cached selected-panel membership."""
        live_focus = self._resolve_panel_cleanup_focus()
        scope = "Collapsed panel" if focus.collapsed else "Panel"
        if live_focus != focus:
            self.notify(  # type: ignore[attr-defined]
                f"{scope} focus changed; nothing cleaned up",
                severity="warning",
            )
            return

        panel_agents = list(
            self._agent_panel_index().slice_for(focus.panel_key).agents  # type: ignore[attr-defined]
        )
        if not panel_agents:
            self.notify(  # type: ignore[attr-defined]
                f"No agents remain in {scope.lower()}", severity="warning"
            )
            return

        live_identities = {agent.identity for agent in self._agents_with_children}
        if any(agent.identity not in live_identities for agent in panel_agents):
            self.notify(  # type: ignore[attr-defined]
                f"{scope} membership changed; nothing cleaned up",
                severity="warning",
            )
            return

        from sase.procs import ACTIVE_PROC_STATUSES

        from ._marking_kill import gate_is_waiting

        containers = [agent for agent in panel_agents if agent.is_clan_container]
        targets = self._agent_cleanup_targets_from_candidates(panel_agents)  # type: ignore[attr-defined]
        named_procs = [
            agent
            for agent in panel_agents
            if getattr(agent, "is_named_proc", False)
            and agent.proc_status not in ACTIVE_PROC_STATUSES
        ]
        active_named_procs = [
            agent
            for agent in panel_agents
            if getattr(agent, "is_named_proc", False)
            and agent.proc_status in ACTIVE_PROC_STATUSES
        ]
        waiting_gates = [agent for agent in panel_agents if gate_is_waiting(agent)]
        if (
            not targets
            and not named_procs
            and not active_named_procs
            and not waiting_gates
        ) or self._resolve_panel_cleanup_focus() != focus:
            self.notify(  # type: ignore[attr-defined]
                f"{scope} membership changed; nothing cleaned up",
                severity="warning",
            )
            return

        from ...models.agent_panels import agent_panel_label

        label = agent_panel_label(focus.panel_key)

        def _on_confirm(
            killable_arg: list[Agent],
            dismissable_arg: list[Agent],
            proc_arg: list[Agent],
            gates_arg: list[Agent],
        ) -> None:
            from ._clan_cleanup import cancel_pending_batches_for_clan_selection

            if containers:
                try:
                    cancel_pending_batches_for_clan_selection(containers)
                except Exception as exc:
                    self.notify(  # type: ignore[attr-defined]
                        f"Panel cleanup stopped because batch cancellation failed: {exc}",
                        severity="error",
                    )
                    return
            self._do_bulk_kill_agents(  # type: ignore[attr-defined]
                killable_arg, dismissable_arg, proc_arg, gates_arg
            )

        self._present_bulk_kill_modal(  # type: ignore[attr-defined]
            [*targets, *named_procs, *active_named_procs, *waiting_gates],
            header=f"Panel: {label}",
            on_confirm=_on_confirm,
        )

    def _bulk_kill_collapsed_panel_agents(
        self, focus: CollapsedAgentPanelFocus
    ) -> None:
        """Compatibility wrapper for collapsed-panel-only callers."""
        self._bulk_kill_panel_agents(focus)

    def _get_focused_group(self) -> GroupRow | None:
        """Return the ``GroupRow`` matching ``_current_group_key``, if any."""
        from ._group_focus import get_focused_agent_group

        return get_focused_agent_group(self)

    def _bulk_kill_group_agents(self, group: GroupRow) -> None:
        """Kill or dismiss every top-level agent in ``group``."""
        from ._group_focus import top_level_group_agents

        identities = {a.identity for a in top_level_group_agents(group, self._agents)}
        agents = [a for a in self._agents_with_children if a.identity in identities]
        if not agents:
            self.notify("No agents in group", severity="warning")  # type: ignore[attr-defined]
            return

        from ...models.agent_groups import banner_label

        label = banner_label(group)
        header = f"Group: {label}"
        self._present_bulk_kill_modal(agents, header=header)  # type: ignore[attr-defined]
