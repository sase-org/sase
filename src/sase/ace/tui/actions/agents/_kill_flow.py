"""Optimistic UI flow for single and bulk TUI agent kills."""

from __future__ import annotations

import logging
import time
from collections.abc import Callable
from typing import TYPE_CHECKING, cast

from ._dismiss_cleanup import agent_identity_from_wire, dismissed_identities_from_plan
from ._clan_cleanup import clan_members_for_container
from ._kill_persistence import AgentIdentity, BulkKillItem, KillKind
from ._kill_transactions import single_kill_targets
from ._recent_dismissal_groups import (
    agents_for_recent_group,
    build_recent_dismissed_agent_group,
    cache_recent_dismissed_agent_group,
)

if TYPE_CHECKING:
    from ...models import Agent
    from sase.core.agent_cleanup_wire import AgentCleanupPlanWire

log = logging.getLogger(__name__)


def _member_stop_summary(member_agents: list[Agent]) -> str:
    """Return the completion message for stopped member rows."""
    from ._named_proc_dismiss import named_proc_count_phrase

    procs = sum(1 for agent in member_agents if agent.is_named_proc)
    gates = sum(1 for agent in member_agents if agent.is_gate)
    parts: list[str] = []
    if procs:
        parts.append(f"stopped {named_proc_count_phrase(procs, running=True)}")
    if gates:
        noun = "gate" if gates == 1 else "gates"
        parts.append(f"cancelled {gates} {noun}")
    if not parts:
        parts.append(f"stopped {len(member_agents)} rows")
    return "; ".join(parts).capitalize()


class AgentKillFlowMixin:
    """Mixin for immediate, optimistic kill and kill/dismiss workflows."""

    _agents_with_children: list[Agent]
    _dismissed_agents: set[AgentIdentity]

    def _do_kill_agent(
        self,
        agent: Agent,
        cleanup_plan: AgentCleanupPlanWire | None = None,
        *,
        on_settled: Callable[[], None] | None = None,
    ) -> bool:
        """Perform the actual agent kill after confirmation.

        *on_settled*, when given, runs once the kill's durable persistence
        proc has settled (or immediately, if submission itself is rejected)
        so a caller composing a kill-and-edit relaunch can defer an action
        until it is safe to do so. Returns whether a kill was actually
        initiated (and therefore whether *on_settled* will fire).
        """
        started = time.perf_counter()
        kind: KillKind | None = self._classify_kill_kind(agent)  # type: ignore[attr-defined]
        if cleanup_plan is not None:
            matching = next(
                (
                    item
                    for item in cleanup_plan.kill_items
                    if agent_identity_from_wire(item.identity) == agent.identity
                ),
                None,
            )
            if matching is not None:
                kind = cast(KillKind, matching.kind)
            elif cleanup_plan.kill_items and kind is None:
                kind = cast(KillKind, cleanup_plan.kill_items[0].kind)
        if kind is None:
            self.notify(  # type: ignore[attr-defined]
                f"Unknown agent type: {agent.agent_type}", severity="error"
            )
            if on_settled is not None:
                on_settled()
            return False

        agents_with_children_snapshot = list(self._agents_with_children)
        resolved_targets = single_kill_targets(
            agent, kind, cleanup_plan, agents_with_children_snapshot
        )
        kill_targets = [target for target, _ in resolved_targets]
        kill_kinds = {
            target.identity: target_kind for target, target_kind in resolved_targets
        }
        attempted: set[AgentIdentity] = set()
        successful_targets: list[Agent] = []
        failed_targets: list[Agent] = []
        skipped_targets: list[Agent] = []
        for target in kill_targets:
            if target.identity in attempted:
                continue
            attempted.add(target.identity)
            target_kind = kill_kinds.get(target.identity, kind)
            if target_kind == "monitor":
                successful_targets.append(target)
                continue
            if target.pid is None:
                successful_targets.append(target)
                continue
            outcome = self._kill_agent_process_group(target)  # type: ignore[attr-defined]
            if outcome is True or outcome == "signalled":
                successful_targets.append(target)
            elif outcome is False or outcome == "failed":
                failed_targets.append(target)
            else:
                skipped_targets.append(target)
        if failed_targets:
            names = ", ".join(target.display_name for target in failed_targets)
            self.notify(  # type: ignore[attr-defined]
                f"Could not signal {names}; those rows remain visible",
                severity="error",
            )
        if not successful_targets:
            if on_settled is not None:
                on_settled()
            return False
        for target in successful_targets:
            self._notify_killed_agent(  # type: ignore[attr-defined]
                target, kill_kinds.get(target.identity, kind)
            )

        if failed_targets or skipped_targets:
            # Do not let a failed clan member inherit the parent plan's
            # optimistic removal.  Keep only confirmed targets plus their
            # workflow children, which share the successful parent removal.
            immediate_identities = {target.identity for target in successful_targets}
            for target in successful_targets:
                if not target.is_workflow_child and target.raw_suffix is not None:
                    immediate_identities.update(
                        candidate.identity
                        for candidate in agents_with_children_snapshot
                        if candidate.is_workflow_child
                        and candidate.parent_timestamp == target.raw_suffix
                        and candidate.parent_workflow == target.workflow
                    )
        else:
            immediate_identities = self._collect_planned_kill_identities(  # type: ignore[attr-defined]
                agent,
                cleanup_plan,
            )
        # The persistence proc merges only this kill's identities into the
        # dismissed index, so it cannot overwrite what other writers stored.
        added = set(immediate_identities)
        self._apply_killed_agents_in_memory(immediate_identities)  # type: ignore[attr-defined]

        if failed_targets or skipped_targets:
            from ._kill_cleanup_planning import plan_bulk_kill_cleanup_side_effects

            items = [
                BulkKillItem(
                    agent=target,
                    kind=cast(KillKind, kill_kinds.get(target.identity, kind)),
                    identities={target.identity},
                )
                for target in successful_targets
            ]
            self._submit_bulk_kill_persistence_proc(  # type: ignore[attr-defined]
                items,
                [],
                added,
                agents_with_children_snapshot,
                # Limit both selection and expansion to the confirmed removals.
                # Reusing the focused plan could also dismiss failed rows.
                cleanup_plan=plan_bulk_kill_cleanup_side_effects(
                    successful_targets,
                    [a for a in agents_with_children_snapshot if a.identity in added],
                ),
                on_settled=on_settled,
            )
        else:
            self._submit_kill_persistence_proc(  # type: ignore[attr-defined]
                agent,
                kind,
                agents_with_children_snapshot,
                added,
                cleanup_plan,
                on_settled=on_settled,
            )
        log.debug(
            "agent kill immediate stage: kind=%s identity=%s elapsed=%.3fs",
            kind,
            agent.identity,
            time.perf_counter() - started,
        )
        return True

    def _resurface_member_rows(self, agents: list[Agent]) -> None:
        """Restore member rows whose durable stop/cancel never ran.

        Used when the bulk persistence proc is rejected on submission: the
        optimistic removal already happened but no durable proc will stop the
        named procs or cancel the gates, so the rows must come back instead
        of staying tombstoned.
        """
        agents = list(agents)
        if not agents:
            return
        identities = {agent.identity for agent in agents}
        clear_removals = getattr(self, "clear_explicit_removals", None)
        if callable(clear_removals):
            clear_removals(identities)
        dismissed = getattr(self, "_dismissed_agents", None)
        if isinstance(dismissed, set):
            dismissed.difference_update(identities)
        dismissed_ids = getattr(self, "_dismissed_named_procs", None)
        if isinstance(dismissed_ids, set):
            dismissed_ids.difference_update(
                {agent.proc_id for agent in agents if agent.proc_id}
            )
        for roster in ("_agents_with_children", "_agents"):
            current = getattr(self, roster, None)
            if not isinstance(current, list):
                continue
            present = {agent.identity for agent in current}
            current.extend(agent for agent in agents if agent.identity not in present)
        labels = ", ".join(agent.display_name for agent in agents)
        self.notify(  # type: ignore[attr-defined]
            f"Could not stop {labels}; those rows remain visible",
            severity="error",
        )
        refresh = getattr(self, "_schedule_agents_async_refresh", None)
        if callable(refresh):
            refresh(source="kill_error_recovery")

    def _do_bulk_kill_agents(
        self,
        killable: list[Agent],
        dismissable: list[Agent] | None = None,
        proc_stops: list[Agent] | None = None,
        gate_cancels: list[Agent] | None = None,
        *,
        on_settled: Callable[[], None] | None = None,
    ) -> bool:
        """Kill/dismiss marked agents as one optimistic UI transaction.

        *proc_stops* (active named procs) and *gate_cancels* (pending gates)
        are removed optimistically with the rest and ride the same durable
        bulk transaction, which stops/cancels them out of process.

        *on_settled*, when given, runs once the bulk kill/dismiss's durable
        persistence proc has settled (or immediately, if nothing was
        submitted or submission itself is rejected) so a caller composing a
        marked kill-and-edit relaunch can defer an action until it is safe
        to do so. Returns whether any kill/dismiss was actually initiated
        (and therefore whether *on_settled* will fire).

        A gate whose decision is running is dropped from every bucket: its
        row pid is the decision run, and cancelling it would only fail the
        durable batch for every other row.
        """
        from . import _killing as killing_compat
        from ._marking_kill import gate_decision_is_live

        started = time.perf_counter()
        killable = [a for a in killable if not gate_decision_is_live(a)]
        dismissable = [a for a in dismissable or [] if not gate_decision_is_live(a)]
        proc_stops = list(proc_stops or [])
        gate_cancels = [a for a in gate_cancels or [] if not gate_decision_is_live(a)]
        agents_with_children_snapshot = list(self._agents_with_children)
        live_ids = {a.identity for a in agents_with_children_snapshot}
        selected_agents = [
            agent for agent in [*killable, *dismissable] if agent.identity in live_ids
        ]
        live_proc_stops = [agent for agent in proc_stops if agent.identity in live_ids]
        live_gate_cancels = [
            agent for agent in gate_cancels if agent.identity in live_ids
        ]
        member_agents = [*live_proc_stops, *live_gate_cancels]
        cleanup_plan = killing_compat._plan_bulk_kill_cleanup_side_effects(
            selected_agents,
            agents_with_children_snapshot,
        )
        by_identity = {
            candidate.identity: candidate for candidate in agents_with_children_snapshot
        }
        seen_ids: set[AgentIdentity] = set()
        kill_items: list[BulkKillItem] = []
        failed_ids: set[AgentIdentity] = set()
        skipped_ids: set[AgentIdentity] = set()

        for planned_kill in cleanup_plan.kill_items:
            agent = by_identity.get(agent_identity_from_wire(planned_kill.identity))
            if agent is None or agent.identity not in live_ids:
                continue
            if agent.identity in seen_ids:
                continue
            kind = cast(KillKind, planned_kill.kind)
            if kind != "monitor" and agent.pid is not None:
                outcome = self._kill_agent_process_group(agent)  # type: ignore[attr-defined]
                if outcome is False or outcome == "failed":
                    failed_ids.add(agent.identity)
                    continue
                if outcome is None or outcome == "skipped":
                    skipped_ids.add(agent.identity)
                    continue
            identities = self._collect_immediate_kill_identities(agent)  # type: ignore[attr-defined]
            seen_ids.update(identities)
            kill_items.append(
                BulkKillItem(agent=agent, kind=kind, identities=identities)
            )

        if failed_ids:
            names = ", ".join(
                candidate.display_name
                for candidate in agents_with_children_snapshot
                if candidate.identity in failed_ids
            )
            self.notify(  # type: ignore[attr-defined]
                f"Could not signal {names}; those rows remain visible",
                severity="error",
            )

        dismiss_candidates = [
            a
            for a in dismissable
            if a.identity in live_ids
            and a.identity not in seen_ids
            and a.identity not in failed_ids
            and a.identity not in skipped_ids
        ]
        if failed_ids or skipped_ids:
            cleanup_plan = killing_compat._plan_bulk_kill_cleanup_side_effects(
                [item.agent for item in kill_items] + dismiss_candidates,
                agents_with_children_snapshot,
            )
        dismissed_ids = (
            dismissed_identities_from_plan(cleanup_plan) - failed_ids - skipped_ids
        )
        # Union with the confirmed modal set so a planner miss cannot leave a
        # row on screen. Rows contributed only by the union get index-only
        # dismissal; the plan remains the source of truth for richer side
        # effects (bundle saves, artifact deletes, workspace releases,
        # notification dismissals).
        dismissed_ids |= self._collect_dismissal_identities(dismiss_candidates)  # type: ignore[attr-defined]
        dismissed_ids.difference_update(skipped_ids)
        recent_group = build_recent_dismissed_agent_group(
            agents_for_recent_group(dismissed_ids, agents_with_children_snapshot)
        )
        cache_recent_dismissed_agent_group(self, recent_group)

        killed_ids: set[AgentIdentity] = set()
        for item in kill_items:
            killed_ids.update(item.identities)

        for identity in dismissed_ids:
            self._agent_status_overrides.pop(identity, None)  # type: ignore[attr-defined]
            getattr(self, "_agents_arrival_status_overlays", {}).pop(  # type: ignore[attr-defined]
                identity, None
            )
        self._dismissed_agents.update(dismissed_ids)
        self._append_dismissed_agent_objects(dismiss_candidates, dismissed_ids)  # type: ignore[attr-defined]

        member_proc_ids = [agent.proc_id for agent in member_agents if agent.proc_id]
        if member_proc_ids:
            # NOTE: kept distinct from the ``dismissed_ids`` identity set
            # above; these are proc-id strings for ``_dismissed_named_procs``.
            dismissed_procs = getattr(self, "_dismissed_named_procs", None)
            if isinstance(dismissed_procs, set):
                dismissed_procs.update(member_proc_ids)
            else:
                self._dismissed_named_procs = set(member_proc_ids)  # type: ignore[attr-defined]

        member_ids = {agent.identity for agent in member_agents}
        self._dismissed_agents.update(member_ids)
        removed_ids = killed_ids | dismissed_ids | member_ids
        self._reset_marked_agents()  # type: ignore[attr-defined]
        self._apply_killed_agents_in_memory(removed_ids)  # type: ignore[attr-defined]

        killed_count = len(kill_items)
        dismissed_count = len(dismiss_candidates)
        if killed_count or dismissed_count:
            from ._archive_shelf import archive_dismissal_toast_suffix

            self._notify_after_refresh(  # type: ignore[attr-defined]
                killing_compat._bulk_kill_summary(killed_count, dismissed_count)
                + archive_dismissal_toast_suffix()
            )
        if member_agents:
            from ._archive_shelf import archive_dismissal_toast_suffix

            self._notify_after_refresh(  # type: ignore[attr-defined]
                _member_stop_summary(member_agents) + archive_dismissal_toast_suffix()
            )

        if kill_items or dismiss_candidates or member_agents:
            self._submit_bulk_kill_persistence_proc(  # type: ignore[attr-defined]
                kill_items,
                dismiss_candidates,
                removed_ids,
                agents_with_children_snapshot,
                cleanup_plan,
                recent_group,
                live_proc_stops,
                live_gate_cancels,
                on_settled=on_settled,
            )
        elif on_settled is not None:
            on_settled()
        log.debug(
            "bulk agent kill immediate stage: killed=%d dismissed=%d members=%d elapsed=%.3fs",
            killed_count,
            dismissed_count,
            len(member_agents),
            time.perf_counter() - started,
        )
        return bool(kill_items or dismiss_candidates or member_agents)
