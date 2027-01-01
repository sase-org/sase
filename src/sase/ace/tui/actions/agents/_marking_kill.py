"""Bulk kill and edit actions for marked agents in sase's TUI app."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from typing import TYPE_CHECKING

from ._marking_navigation import AgentMarkNavigationMixin
from ..agent_workflow._types import RelaunchOperation

if TYPE_CHECKING:
    from ...models import Agent
    from ...models.agent import AgentType
    from ._confirmation_sase_agents import AgentConfirmationSummary


def _gate_is_dismissable(agent: Agent) -> bool:
    if not getattr(agent, "is_gate", False) or gate_decision_is_live(agent):
        return False
    from sase.gate_turn.state import gate_state_is_terminal

    return bool(gate_state_is_terminal(agent.gate_state) or agent.stop_time)


def gate_decision_is_live(agent: Agent) -> bool:
    """Return whether a gate row's decision is running right now.

    A settling or executing gate records its decision run's pid, so no kill
    selection may signal, cancel, or dismiss it: bulk cleanup skips it and a
    focused kill warns. It stops only through the gate's own paths.
    """
    return bool(
        getattr(agent, "is_gate", False)
        and (agent.gate_state == "settling" or agent.gate_execution_active)
    )


def gate_is_waiting(agent: Agent) -> bool:
    """Return whether a gate row is pending, so a kill cancels it."""
    return bool(
        getattr(agent, "is_gate", False)
        and not _gate_is_dismissable(agent)
        and not gate_decision_is_live(agent)
    )


def partition_live_decision_gates(
    agents: list[Agent],
) -> tuple[list[Agent], list[Agent]]:
    """Split *agents* into ``(others, gates_with_a_running_decision)``."""
    others: list[Agent] = []
    live: list[Agent] = []
    for agent in agents:
        (live if gate_decision_is_live(agent) else others).append(agent)
    return others, live


def filter_live_decision_gate_pairs(
    agents: Sequence[Agent], values: Sequence[object]
) -> tuple[list[Agent], list[object], list[Agent]]:
    """Keep parallel values paired with rows while dropping live gates."""
    if len(agents) != len(values):
        raise ValueError("agent/value pairs must have matching lengths")
    kept_agents: list[Agent] = []
    kept_values: list[object] = []
    live_gates: list[Agent] = []
    for agent, value in zip(agents, values, strict=True):
        if gate_decision_is_live(agent):
            live_gates.append(agent)
        else:
            kept_agents.append(agent)
            kept_values.append(value)
    return kept_agents, kept_values, live_gates


def live_decision_gate_skip_line(count: int) -> str:
    """Describe the gates a bulk cleanup leaves alone."""
    noun = "gate" if count == 1 else "gates"
    return f"Skipping {count} {noun} with a running decision"


def _gate_cancel_phrase(count: int) -> str:
    noun = "gate" if count == 1 else "gates"
    return f"Cancel {count} {noun}"


def _leftover_cleanup_line(
    leftover: list[Agent],
    agents_with_children_snapshot: list[Agent],
) -> str:
    """Describe selected members no kill, dismiss, stop, or cancel covers."""
    from ._kill_cleanup_planning import plan_bulk_kill_cleanup_side_effects

    reasons: list[str] = []
    try:
        plan = plan_bulk_kill_cleanup_side_effects(
            leftover, agents_with_children_snapshot
        )
    except Exception:
        plan = None
    if plan is not None:
        seen: set[str] = set()
        for item in plan.skipped_items:
            reason = item.reason
            if item.detail:
                reason = f"{reason}: {item.detail}"
            if reason not in seen:
                seen.add(reason)
                reasons.append(reason)
    noun = "row" if len(leftover) == 1 else "rows"
    if not reasons:
        return f"{len(leftover)} {noun} cannot be cleaned up"
    return f"{len(leftover)} {noun} cannot be cleaned up: {'; '.join(reasons)}"


class AgentMarkedKillMixin(AgentMarkNavigationMixin):
    """Kill, dismiss, and edit marked agent sets."""

    def _bulk_kill_marked_agents(self) -> None:
        """Kill / dismiss every marked agent after a single confirmation."""
        if not self._marked_agents:
            return

        marked_agents: list[Agent] = [
            a for a in self._agents_with_children if a.identity in self._marked_agents
        ]
        if not marked_agents:
            self._reset_marked_agents()
            self.notify("No marked agents remain", severity="warning")  # type: ignore[attr-defined]
            return

        self._present_bulk_kill_modal(marked_agents, marked_total=len(marked_agents))

    def _bulk_kill_marked_agents_and_edit(self) -> None:
        """Kill / dismiss marked agents, then edit each one's prompt.

        This is the marked-set branch of ``,x``: when any agent is marked, it
        acts only on the explicitly marked rows, in mark order (rather than the
        single focused row).  Each killed agent's raw prompt is collected up
        front (with the same forced-name-reuse rule as the focused-row path)
        and, on confirmation, seeded into its own prompt pane so the panes
        match the marks one-for-one and follow mark order, not row order.

        The prompt stack mounts immediately after the optimistic kill/dismiss
        rather than waiting for its durable persistence proc to settle. A
        relaunch cleanup barrier holds the eventual launch instead, so a late
        bundle write from the old cleanup still cannot resurrect a name the
        replacement agents are about to reuse.
        """
        from ._archive_actions import guard_archive_live_action

        if guard_archive_live_action(self, "kill_and_edit"):
            return
        if not self._marked_agents:
            self.notify("No agents marked", severity="warning")  # type: ignore[attr-defined]
            return

        # Stale marks are dropped before resolving so panes only ever cover
        # still-live marked rows.
        self._prune_stale_marked_agents()
        marked_agents = self._marked_agents_in_mark_order()
        if not marked_agents:
            self._reset_marked_agents()
            self.notify("No marked agents remain", severity="warning")  # type: ignore[attr-defined]
            return

        marked_agents, live_gates = partition_live_decision_gates(marked_agents)
        if live_gates:
            self.notify(  # type: ignore[attr-defined]
                live_decision_gate_skip_line(len(live_gates)), severity="warning"
            )
        if not marked_agents:
            return

        from ..agent_workflow._entry_relaunch import (
            prepare_kill_edit_agent_prompt,
            resolve_agent_identity,
            schedule_relaunch_prompt_resolution,
        )

        identities = tuple(agent.identity for agent in marked_agents)
        agents_snapshot = tuple(self._agents_with_children)

        def resolve_prompts() -> list[str | None]:
            return [
                prepare_kill_edit_agent_prompt(agent, agents_snapshot)
                for agent in marked_agents
            ]

        def on_prompts_resolved(resolved: list[str | None]) -> None:
            current_candidates = [
                resolve_agent_identity(self, identity) for identity in identities
            ]
            if any(agent is None for agent in current_candidates):
                self.notify(  # type: ignore[attr-defined]
                    "A marked agent is no longer available; nothing killed",
                    severity="warning",
                )
                return
            resolved_agents = [
                agent for agent in current_candidates if agent is not None
            ]
            present_agents, resolved_values, became_live = (
                filter_live_decision_gate_pairs(resolved_agents, resolved)
            )
            if became_live:
                self.notify(  # type: ignore[attr-defined]
                    live_decision_gate_skip_line(len(became_live)),
                    severity="warning",
                )
            if not present_agents:
                return
            identities_now = tuple(agent.identity for agent in present_agents)
            missing = sum(prompt is None for prompt in resolved_values)
            if missing:
                suffix = "s" if missing != 1 else ""
                self.notify(  # type: ignore[attr-defined]
                    f"{missing} marked agent{suffix} missing a prompt; nothing killed",
                    severity="warning",
                )
                return

            prompts = [prompt for prompt in resolved_values if prompt is not None]

            def on_confirm(
                _killable: list[Agent],
                _dismissable: list[Agent],
                _proc_stops: list[Agent] | None = None,
                _gate_cancels: list[Agent] | None = None,
            ) -> None:
                confirmed_candidates = [
                    resolve_agent_identity(self, identity)
                    for identity in identities_now
                ]
                if any(agent is None for agent in confirmed_candidates):
                    self.notify(  # type: ignore[attr-defined]
                        "A marked agent is no longer available; nothing killed",
                        severity="warning",
                    )
                    return
                present_confirmed = [
                    agent for agent in confirmed_candidates if agent is not None
                ]
                from sase.core.agent_cleanup_targets import agent_is_dismissable
                from sase.procs import ACTIVE_PROC_STATUSES

                exact_agents, confirmed_prompts, newly_live = (
                    filter_live_decision_gate_pairs(present_confirmed, prompts)
                )
                if newly_live:
                    self.notify(  # type: ignore[attr-defined]
                        live_decision_gate_skip_line(len(newly_live)),
                        severity="warning",
                    )
                if not exact_agents:
                    return
                exact_prompts = [
                    prompt for prompt in confirmed_prompts if isinstance(prompt, str)
                ]
                if len(exact_prompts) != len(exact_agents):
                    self.notify(  # type: ignore[attr-defined]
                        "A marked agent is missing a prompt; nothing killed",
                        severity="warning",
                    )
                    return
                exact_first = exact_agents[0]
                exact_operation = RelaunchOperation(
                    f"bulk kill-and-edit {len(exact_agents)} agent(s)"
                )
                proc_stops = [
                    agent
                    for agent in exact_agents
                    if getattr(agent, "is_named_proc", False)
                    and agent.proc_status in ACTIVE_PROC_STATUSES
                ]
                gate_cancels = [
                    agent for agent in exact_agents if gate_is_waiting(agent)
                ]
                member_ids = {agent.identity for agent in [*proc_stops, *gate_cancels]}
                killable = [
                    agent
                    for agent in exact_agents
                    if agent.identity not in member_ids
                    and not getattr(agent, "is_gate", False)
                    and agent.pid is not None
                    and not agent_is_dismissable(agent)
                ]
                dismissable = [
                    agent
                    for agent in exact_agents
                    if agent.identity not in member_ids
                    and (
                        agent_is_dismissable(agent)
                        or (agent.pid is None and not getattr(agent, "is_gate", False))
                        or _gate_is_dismissable(agent)
                    )
                ]

                def mount_prompt_stack() -> None:
                    from sase.ace.tui.models.agent import (
                        is_generated_relaunch_source,
                    )

                    bulk_origin = (
                        "generated"
                        if any(
                            is_generated_relaunch_source(agent)
                            for agent in exact_agents
                        )
                        else "typed"
                    )
                    self._edit_and_relaunch_agents_bulk(  # type: ignore[attr-defined]
                        exact_prompts,
                        exact_first.project_file,
                        exact_first.cl_name,
                        exact_first.is_project_agent,
                        relaunch_operation=exact_operation,
                        prompt_origin=bulk_origin,
                    )

                from ..agent_workflow._relaunch_barrier import (
                    open_relaunch_cleanup_barrier,
                    settle_relaunch_cleanup_barrier,
                )

                barrier = open_relaunch_cleanup_barrier(
                    self,
                    f"bulk kill-and-edit {len(exact_agents)} agent(s)",
                    operation=exact_operation,
                )
                settle = lambda: settle_relaunch_cleanup_barrier(self, barrier)  # noqa: E731
                from sase.bead.relaunch_hold import (
                    acquire_relaunch_bead_holds,
                    release_relaunch_holds,
                    relaunch_hold_target_for_agent,
                )

                targets = [
                    target
                    for agent, prompt in zip(exact_agents, exact_prompts, strict=True)
                    if (target := relaunch_hold_target_for_agent(agent, prompt))
                    is not None
                ]
                acquire_relaunch_bead_holds(exact_operation.operation_id, targets)
                if proc_stops or gate_cancels:
                    killed = self._do_bulk_kill_agents(  # type: ignore[attr-defined]
                        killable,
                        dismissable,
                        proc_stops,
                        gate_cancels,
                        on_settled=settle,
                    )
                else:
                    killed = self._do_bulk_kill_agents(  # type: ignore[attr-defined]
                        killable, dismissable, on_settled=settle
                    )
                if not killed:
                    release_relaunch_holds(exact_operation.operation_id)
                    settle()
                    return
                mount_prompt_stack()

            self._present_bulk_kill_modal(
                [*present_agents, *live_gates, *became_live],
                on_confirm=on_confirm,
                marked_total=(len(present_agents) + len(live_gates) + len(became_live)),
            )

        schedule_relaunch_prompt_resolution(
            self,
            resolve_prompts,
            on_prompts_resolved,
            worker_name="marked-agent-relaunch-prompts",
            failure_message="Unable to prepare marked-agent relaunch prompts",
        )

    def _present_bulk_kill_modal(
        self,
        agents: list[Agent],
        *,
        header: str | None = None,
        on_confirm: (
            Callable[[list[Agent], list[Agent], list[Agent], list[Agent]], None] | None
        ) = None,
        on_cancel: Callable[[], None] | None = None,
        marked_total: int | None = None,
    ) -> None:
        """Show the kill/dismiss confirmation modal for an arbitrary agent set.

        Partitions *agents* into killable (live PID + non-dismissable
        status), dismissable, active named-proc stops, and pending gate
        cancels, builds the per-agent description, and pushes the matching
        ``ConfirmKillAllModal`` / ``ConfirmDismissAllModal``.  On confirm,
        routes through *on_confirm* (called with all four buckets),
        defaulting to the same ``_do_bulk_kill_agents`` machinery used by the
        marked-set path.  The kill-and-edit flow passes a wrapper that kills
        first and then mounts the prompt stack.  Gates whose decision is
        running land in no bucket: the modal says how many it skips, and a
        selection of nothing else warns without a modal.  Selected members
        covered by none of the four buckets are named in the modal instead
        of being silently kept.  *marked_total*, given only on the marked-set paths,
        appends an "N of M marked agents are on other tabs" line when any
        marked agent sits off the active tab. N and M are counted over the
        marks as placed (a clan container once, remote rows included),
        before clan expansion or remote filtering.
        """
        from ._clan_cleanup import clan_members_for_container
        from sase.core.agent_cleanup_targets import agent_is_dismissable

        # Capture the explicit container selection before expansion; the
        # confirmed kill persists cancellation before any signal work.
        original_selection = list(agents)

        off_tab_marked = 0
        if marked_total is not None:
            from ._agent_tabs import marked_off_tab_count_for_owner

            off_tab_marked = marked_off_tab_count_for_owner(self, agents)
            marked_total = len(agents)

        # A clan row is a synthetic selection target, never a persistence or
        # process target. Expand it to its real loaded rows and deduplicate in
        # tree order so marked/group cleanup uses the same cascade as focused x.
        expanded_agents: list[Agent] = []
        seen: set[tuple[AgentType, str, str | None]] = set()
        for agent in agents:
            candidates = (
                clan_members_for_container(agent, self._agents_with_children)
                if getattr(agent, "is_clan_container", False)
                else [agent]
            )
            for candidate in candidates:
                if candidate.identity in seen:
                    continue
                seen.add(candidate.identity)
                expanded_agents.append(candidate)
        agents = expanded_agents

        from ._remote_lifecycle import is_remote_fleet_agent

        remote_agents = [agent for agent in agents if is_remote_fleet_agent(agent)]
        local_agents = [agent for agent in agents if not is_remote_fleet_agent(agent)]
        if remote_agents and not local_agents:
            self._confirm_remote_stop(remote_agents)  # type: ignore[attr-defined]
            return
        if remote_agents and local_agents:
            aliases = sorted(
                {
                    str(getattr(agent, "fleet_origin_alias", "remote"))
                    for agent in remote_agents
                }
            )
            self.notify(  # type: ignore[attr-defined]
                "Remote rows on "
                + ", ".join(aliases)
                + " will be stopped separately from local cleanup"
            )
            self._confirm_remote_stop(remote_agents)  # type: ignore[attr-defined]
            agents = local_agents

        from ._named_proc_dismiss import (
            partition_named_procs,
            named_proc_count_phrase,
        )

        agents, proc_dismissable, active_named_procs = partition_named_procs(agents)
        # A gate whose decision is running is skipped the way an active
        # named proc is stopped instead of killed: it never reaches the
        # kill, cancel, or dismiss buckets, so it neither gets signalled nor
        # fails the durable batch for the rest of the selection.
        agents, live_gates = partition_live_decision_gates(agents)
        skip_line = live_decision_gate_skip_line(len(live_gates)) if live_gates else ""
        waiting_gates = [agent for agent in agents if gate_is_waiting(agent)]
        agents = [agent for agent in agents if agent not in waiting_gates]

        killable: list[Agent] = [
            a
            for a in agents
            if not getattr(a, "is_gate", False)
            and a.pid is not None
            and not agent_is_dismissable(a)
        ]
        dismissable: list[Agent] = [
            a
            for a in agents
            if agent_is_dismissable(a)
            or (a.pid is None and not getattr(a, "is_gate", False))
            or _gate_is_dismissable(a)
        ]

        desc_parts: list[str] = []
        if header:
            desc_parts.append(header)
        from ._confirmation_sase_agents import confirmation_sase_agent_summary

        loaded_agents = self._agents_with_children
        if killable:
            kill_summary: AgentConfirmationSummary = confirmation_sase_agent_summary(
                killable,
                loaded_agents,
                include_running_agent_session_members=True,
            )
            desc_parts.extend(kill_summary.subject_lines("Kill"))
        if dismissable:
            dismiss_summary: AgentConfirmationSummary = confirmation_sase_agent_summary(
                dismissable,
                loaded_agents,
            )
            desc_parts.extend(dismiss_summary.subject_lines("Dismiss"))
        if proc_dismissable:
            desc_parts.append(
                f"Dismiss {named_proc_count_phrase(len(proc_dismissable))}"
            )
        if active_named_procs:
            desc_parts.append(
                "Kill " + named_proc_count_phrase(len(active_named_procs), running=True)
            )
        if waiting_gates:
            desc_parts.append(_gate_cancel_phrase(len(waiting_gates)))
        if skip_line:
            desc_parts.append(skip_line)
        covered_ids = (
            {agent.identity for agent in killable}
            | {agent.identity for agent in dismissable}
            | {agent.identity for agent in proc_dismissable}
            | {agent.identity for agent in active_named_procs}
            | {agent.identity for agent in waiting_gates}
            | {agent.identity for agent in live_gates}
        )
        leftover = [
            agent for agent in local_agents if agent.identity not in covered_ids
        ]
        leftover_line = ""
        if leftover:
            leftover_line = _leftover_cleanup_line(
                leftover, list(self._agents_with_children)
            )
            desc_parts.append(leftover_line)
        if marked_total is not None and off_tab_marked:
            desc_parts.append(
                f"{off_tab_marked} of {marked_total} marked agents are on other tabs"
            )
        agent_description = "\n".join(desc_parts)

        from ...modals import ConfirmDismissAllModal, ConfirmKillAllModal

        base_confirm = on_confirm or self._do_bulk_kill_agents  # type: ignore[attr-defined]

        def confirm(
            killable_arg: list[Agent],
            dismissable_arg: list[Agent],
            proc_arg: list[Agent],
            gates_arg: list[Agent],
        ) -> bool:
            from ._clan_cleanup import cancel_pending_batches_for_clan_selection

            try:
                cancel_pending_batches_for_clan_selection(original_selection)
            except Exception as exc:
                self.notify(  # type: ignore[attr-defined]
                    f"Clan cleanup stopped because batch cancellation failed: {exc}",
                    severity="error",
                )
                return False
            base_confirm(killable_arg, dismissable_arg, proc_arg, gates_arg)
            return True

        if (
            not killable
            and not dismissable
            and not proc_dismissable
            and not active_named_procs
            and not waiting_gates
        ):
            if skip_line:
                self.notify(skip_line, severity="warning")  # type: ignore[attr-defined]
            if leftover_line:
                self.notify(leftover_line, severity="warning")  # type: ignore[attr-defined]
            if on_cancel is not None:
                on_cancel()
            return

        def on_dismiss(confirmed: bool | None) -> None:
            if not confirmed:
                if on_cancel is not None:
                    on_cancel()
                return
            if killable or dismissable or active_named_procs or waiting_gates:
                if not confirm(
                    killable, dismissable, active_named_procs, waiting_gates
                ):
                    return
            if proc_dismissable:
                self._dismiss_named_proc_rows(proc_dismissable)  # type: ignore[attr-defined]

        if killable or active_named_procs or waiting_gates:
            self.push_screen(ConfirmKillAllModal(agent_description), on_dismiss)  # type: ignore[attr-defined]
        else:
            self.push_screen(ConfirmDismissAllModal(agent_description), on_dismiss)  # type: ignore[attr-defined]
