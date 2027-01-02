"""In-memory refiltering and finalize wrappers for agent loading."""

from __future__ import annotations

import asyncio
import logging
from copy import copy
from typing import TYPE_CHECKING, Any, cast

from ._loading_compute import PreparedFinalizePlan
from ._loading_finalize import finalize_agent_list
from ._loading_state import AgentLoadingStateMixin
from ...util.pump_tasks import spawn_pump_free_task
from ...util.trace import tui_trace

if TYPE_CHECKING:
    from ...models import Agent
    from ...models.agent import AgentType
    from ...models.agent_runner_slots import RunnerCapacitySnapshot

log = logging.getLogger(__name__)

#: What a snapshot works out anew for a row whose limit an urgency level supplies.
_URGENCY_LIMIT_FIELDS = (
    "queue_capacity",
    "queue_capacity_explicit",
    "queue_capacity_multiplier",
    "queue_capacity_urgency_bounded",
    "wait_runners",
    "wait_runners_explicit",
    "wait_priority",
)


def _freeze_capacity_input(value: Any) -> Any:
    """Convert capacity input data to value-based, immutable cache material."""
    if isinstance(value, dict):
        return tuple(
            sorted(
                (str(key), _freeze_capacity_input(item)) for key, item in value.items()
            )
        )
    if isinstance(value, (tuple, list)):
        return tuple(_freeze_capacity_input(item) for item in value)
    if isinstance(value, (set, frozenset)):
        return tuple(sorted((_freeze_capacity_input(item) for item in value), key=repr))
    if value is None or isinstance(value, (bool, int, float, str, bytes)):
        return value
    return repr(value)


def _agents_capacity_refresh_input_key(
    *,
    report: Any,
    roster: list[Any],
    roster_generation: int,
    active_holds: list[dict[str, Any]],
    effective_limit: float,
) -> tuple[Any, ...]:
    """Return the value inputs that determine a cached-roster capacity apply."""
    from ...models._row_urgency import rows_urgency_state

    report_token = getattr(report, "token", None)
    report_records = getattr(report, "record_inputs", ()) if report is not None else ()
    if report_token is None:
        report_token = _freeze_capacity_input(
            report_records or getattr(report, "raw_snapshot", None)
        )
    return (
        report_token,
        getattr(report, "effective_limit", None),
        getattr(report, "occupied_capacity", None),
        getattr(report, "occupied_lanes", None),
        _freeze_capacity_input(report_records),
        # One scan can be judged twice: holds, deference, and process checks move
        # waiters and charges without a new token.
        *(
            _freeze_capacity_input(getattr(report, name, None))
            for name in ("waiters", "accounting", "claims", "accounting_valid")
        ),
        _freeze_capacity_input(active_holds),
        effective_limit,
        # A new profile changes what each level gives the rows that run.
        _freeze_capacity_input(rows_urgency_state(roster)),
        roster_generation,
        tuple(id(agent) for agent in roster),
    )


class AgentLoadingFilterMixin(AgentLoadingStateMixin):
    """Methods that re-run in-memory filtering without a disk reload."""

    def _bump_agents_capacity_generation(self) -> int:
        """Advance the generation guarding runner-capacity input snapshots."""
        generation = int(getattr(self, "_agents_capacity_generation", 0)) + 1
        self._agents_capacity_generation = generation  # type: ignore[attr-defined]
        return generation

    def _schedule_agents_capacity_refresh_from_roster(
        self,
        *,
        source: str = "unknown",
    ) -> None:
        """Refresh the capacity strip from cached rows without a disk load."""
        if not getattr(self, "_agents_first_load_done", False):
            return

        generation = self._bump_agents_capacity_generation()
        if getattr(self, "_agents_capacity_refresh_running", False):
            self._agents_capacity_refresh_pending = True  # type: ignore[attr-defined]
            self._agents_capacity_refresh_pending_source = source  # type: ignore[attr-defined]
            return

        self._agents_capacity_refresh_running = True  # type: ignore[attr-defined]
        task = spawn_pump_free_task(
            self,
            self._run_agents_capacity_refresh_from_roster(
                generation=generation,
                source=source,
            ),
            name="sase-agents-capacity-refresh",
            registry_attr="_agents_capacity_refresh_async_tasks",
        )
        if task is None:
            self._agents_capacity_refresh_running = False  # type: ignore[attr-defined]

    async def _run_agents_capacity_refresh_from_roster(
        self,
        *,
        generation: int,
        source: str,
    ) -> None:
        """Worker body for cached-roster runner-capacity refreshes."""
        del source
        try:
            current_generation = int(getattr(self, "_agents_capacity_generation", 0))
            if generation != current_generation:
                return
            if hasattr(self, "_agents_capacity_with_children"):
                roster = list(getattr(self, "_agents_capacity_with_children", ()))
            else:
                roster = list(getattr(self, "_agents_with_children", ()) or ())

            report = getattr(self, "_machine_capacity_report", None)
            roster_generation = int(getattr(self, "_agents_roster_generation", 0))
            last_applied_inputs = getattr(
                self, "_agents_capacity_last_applied_inputs", None
            )

            def _compute() -> (
                tuple[
                    RunnerCapacitySnapshot,
                    RunnerCapacitySnapshot,
                    list[Agent],
                    tuple[Any, ...],
                ]
                | None
            ):
                from sase.config.core import get_max_running_agents
                from sase.core.agent_hold_facade import active_agent_hold_records

                from ...models._agent_graph import copy_agent_rows_relinked
                from ...models.agent_runner_slots import refresh_runner_slot_context

                active_holds = active_agent_hold_records()
                effective_limit = get_max_running_agents()
                input_key = _agents_capacity_refresh_input_key(
                    report=report,
                    roster=roster,
                    roster_generation=roster_generation,
                    active_holds=active_holds,
                    effective_limit=effective_limit,
                )
                if input_key == last_applied_inputs:
                    return None

                estimate_agents = copy_agent_rows_relinked(roster)
                estimate = refresh_runner_slot_context(
                    estimate_agents,
                    effective_limit=effective_limit,
                    capacity_agents=estimate_agents,
                    active_holds=tuple(active_holds),
                )
                if report is None:
                    return estimate, estimate, estimate_agents, input_key
                report_agents = copy_agent_rows_relinked(roster)
                authoritative = refresh_runner_slot_context(
                    report_agents,
                    capacity_agents=report_agents,
                    raw_snapshot=report.raw_snapshot,
                    report=report,
                )
                return authoritative, estimate, report_agents, input_key

            computed = await asyncio.to_thread(_compute)
            if generation != int(getattr(self, "_agents_capacity_generation", 0)):
                return
            if computed is None:
                self._agents_capacity_applied_generation = generation  # type: ignore[attr-defined]
                from ._capacity_budget_refresh import refresh_changed_queue_detail

                refresh_changed_queue_detail(self)
                return
            snapshot, estimate, row_updates, input_key = computed
            applied = self._apply_agents_capacity_snapshot(
                snapshot,
                estimate=estimate,
                row_updates=row_updates,
                generation=generation,
            )
            if applied:
                self._agents_capacity_last_applied_inputs = input_key  # type: ignore[attr-defined]
        finally:
            self._agents_capacity_refresh_running = False  # type: ignore[attr-defined]
            if getattr(self, "_agents_capacity_refresh_pending", False):
                pending_source = getattr(
                    self,
                    "_agents_capacity_refresh_pending_source",
                    "unknown",
                )
                self._agents_capacity_refresh_pending = False  # type: ignore[attr-defined]
                self._agents_capacity_refresh_pending_source = "unknown"  # type: ignore[attr-defined]
                self._schedule_agents_capacity_refresh_from_roster(
                    source=pending_source,
                )

    def _apply_agents_capacity_snapshot(
        self,
        snapshot: RunnerCapacitySnapshot,
        *,
        estimate: RunnerCapacitySnapshot | None = None,
        row_updates: list[Agent] | None = None,
        generation: int,
    ) -> bool:
        """Install a cached-roster capacity snapshot if it is still current."""
        current_generation = int(getattr(self, "_agents_capacity_generation", 0))
        if generation != current_generation:
            return False
        if generation <= int(getattr(self, "_agents_capacity_applied_generation", 0)):
            return False
        from ._capacity_budget_refresh import (
            refresh_changed_queue_detail,
            remember_queue_detail,
        )

        remember_queue_detail(self)
        self._agent_runner_capacity = snapshot  # type: ignore[attr-defined]
        if estimate is not None:
            self._agent_runner_capacity_estimate = estimate  # type: ignore[attr-defined]
        self._agents_capacity_applied_generation = generation  # type: ignore[attr-defined]
        detail_refreshed = bool(
            row_updates and self._apply_agents_capacity_row_updates(row_updates)
        )
        refresh_changed_queue_detail(self, already_refreshed=detail_refreshed)
        if hasattr(self, "_agent_info_metrics_cache"):
            self._agent_info_metrics_cache = None
        if getattr(self, "current_tab", None) == "agents":
            update_info = getattr(self, "_update_agents_info_panel", None)
            if callable(update_info):
                update_info()
        observe_capacity_drift = getattr(self, "_observe_machine_capacity_drift", None)
        if callable(observe_capacity_drift):
            observe_capacity_drift(source="roster_refresh")
        return True

    def _apply_agents_capacity_row_updates(self, row_updates: list[Agent]) -> bool:
        """Copy report-derived queue context into live rows and patch them.

        Returns whether a new machine limit already scheduled a detail repaint.
        """
        from ._roster_generation import notify_roster_status_mutation

        fields = (
            "status",
            "runner_slots_in_use",
            "runner_occupied_capacity",
            "runner_effective_limit",
            "runner_admission_limit",
            "runner_slot_queue_position",
            "runner_slot_queue_size",
            "runner_capacity_blockers",
            "runner_capacity_shortfall",
            "runner_eligible",
            "urgency_view",
            "capacity_state",
            "capacity_charged",
            "capacity_weight_source",
            "capacity_reason",
            "capacity_claim_owner_key",
            "capacity_claim_holder_dir",
            "capacity_claim_holder_name",
            "capacity_accounting_available",
        )
        live_lists = (
            getattr(self, "_agents_with_children", ()),
            getattr(self, "_agents_capacity_with_children", ()),
            getattr(self, "_agents_query_result", ()),
            getattr(self, "_agents", ()),
        )
        live_by_identity: dict[tuple[Any, ...], list[Agent]] = {}
        for rows in live_lists:
            for row in rows or ():
                # A session or clan reads its waiter through its own link.
                for live in (row, row.wait_display_source):
                    if live is None:
                        continue
                    targets = live_by_identity.setdefault(live.identity, [])
                    if all(target is not live for target in targets):
                        targets.append(live)

        # Taken before the copy below, to notice units that move between turns.
        budgets = None
        from ...models._row_urgency import shows_queue_budget

        if any(map(shows_queue_budget, row_updates)):
            from ._capacity_budget_refresh import DrawnBudgets

            budgets = DrawnBudgets(self)

        changed_rows: dict[int, Agent] = {}
        multiplier_limit_changed = False
        detail_refreshed = False
        status_changed = False
        title_changed_identities: set[tuple[Any, ...]] = set()
        for source in row_updates:
            for target in live_by_identity.get(source.identity, ()):
                changed = False
                copied = (
                    (*fields, *_URGENCY_LIMIT_FIELDS)
                    if source.queue_capacity_urgency is not None
                    and source.queue_capacity_urgency == target.queue_capacity_urgency
                    else fields
                )
                for field_name in copied:
                    value = getattr(source, field_name)
                    if getattr(target, field_name) == value:
                        continue
                    setattr(target, field_name, value)
                    changed = True
                    if field_name == "status":
                        status_changed = True
                        title_changed_identities.add(target.identity)
                    elif (
                        field_name == "runner_effective_limit"
                        and target.queue_capacity_multiplier is not None
                    ):
                        multiplier_limit_changed = True
                if changed:
                    changed_rows[id(target)] = target

        if status_changed:
            notify_roster_status_mutation(self)
        elif changed_rows:
            from ...models._agent_time_aggregate import bump_runtime_input_revision

            bump_runtime_input_revision()
        try_patch = getattr(self, "_try_patch_agent_row", None)
        if getattr(self, "current_tab", None) == "agents" and callable(try_patch):
            patched_identities: set[tuple[Any, ...]] = set()
            unpatched_rows: list[Agent] = []
            if budgets:
                changed_rows |= budgets.changed_rows()
            for row in changed_rows.values():
                try:
                    if try_patch(row, refresh_info=False, refresh_title=False):
                        patched_identities.add(row.identity)
                        continue
                except Exception:
                    log.debug("capacity row patch failed", exc_info=True)
                unpatched_rows.append(row)
            patched_title_identities = title_changed_identities & patched_identities
            if patched_title_identities:
                index_factory = getattr(self, "_agent_panel_index", None)
                refresh_title = getattr(
                    self, "_refresh_agent_panel_title_for_key", None
                )
                if callable(index_factory) and callable(refresh_title):
                    panel_index = index_factory()
                    keys = panel_index.keys_per_agent
                    title_keys = {
                        keys[index]
                        for index, row in enumerate(getattr(self, "_agents", ()))
                        if row.identity in patched_title_identities
                        and index < len(keys)
                    }
                    for key in title_keys:
                        refresh_title(key)
            if multiplier_limit_changed:
                from ._capacity_budget_refresh import refresh_changed_budget_units

                refresh_changed_budget_units(self, unpatched_rows, budgets)
                detail_refreshed = True
            elif budgets:
                budgets.rebuild_unpatched(unpatched_rows)
        self._agent_info_metrics_cache = None  # type: ignore[attr-defined]
        return detail_refreshed

    def _snapshot_agents_for_local_display(self) -> list[Agent]:
        """Return shallow row snapshots for local display diffs."""
        return [copy(agent) for agent in getattr(self, "_agents", [])]

    def _refilter_agents(
        self,
        *,
        prior_pos: int | None = None,
        refresh_content_index: bool = True,
        previous_agents: list[Agent] | None = None,
        refresh_display: bool = True,
    ) -> None:
        """Lightweight agent refresh that skips disk I/O.

        Reuses the cached ``_agents_with_children`` list from the last full
        ``_load_agents()`` call and re-applies only the in-memory pipeline:
        fold filtering, ordering, search, status overrides, panel indices,
        selection restoration, tab-bar counts, and display refresh.

        ``prior_pos`` is the active panel's pre-mutation visible-row
        position of the focused agent — used to restore focus to the agent
        visually below the removed one when the previously selected
        identity is gone (kill / dismiss paths).

        Falls back to scheduling an async load if no full load has run yet —
        callers that need the post-load list synchronously must await the
        scheduled refresh via ``_schedule_agents_async_refresh(on_complete=…)``.
        """
        cancel_member_jump = getattr(self, "_cancel_member_jump_pending", None)
        if callable(cancel_member_jump):
            cancel_member_jump(refresh_footer=False)
        # Guard: first load hasn't happened yet — kick off an async load and
        # leave ``_agents`` as-is (empty). Callers that draw the list rely on
        # the existing loading-row mechanism while the async refresh runs.
        if not getattr(self, "_agents_with_children", None) and not getattr(
            self, "_agents_first_load_done", False
        ):
            self._schedule_agents_async_refresh(source="refilter")  # type: ignore[attr-defined]
            return

        on_agents_tab = self.current_tab == "agents"

        selected_identity: tuple[AgentType, str, str | None] | None = None
        if on_agents_tab and self._agents and 0 <= self.current_idx < len(self._agents):
            selected_identity = self._agents[self.current_idx].identity
        elif not on_agents_tab:
            selected_identity = getattr(self, "_agents_last_identity", None)

        sync_local_source = getattr(
            self, "_sync_agents_local_source_from_current", None
        )
        if callable(sync_local_source):
            sync_local_source()

        # Rebuild the mixed local+remote tree so optimistic status, tribe,
        # kill, and dismiss mutations cannot leave a stale container. Fleet
        # refresh reprojection uses the same helper.
        local_source = getattr(self, "_agents_local_with_children", None)
        if local_source is not None:
            source_agents = list(local_source)
        else:
            local_from_mixed = getattr(self, "_local_agents_from_mixed", None)
            mixed = list(self._agents_with_children)
            source_agents = (
                local_from_mixed(mixed) if callable(local_from_mixed) else mixed
            )
        filter_removed = getattr(self, "filter_explicitly_removed", None)
        if callable(filter_removed):
            source_agents = filter_removed(source_agents)
            self._agents_local_with_children = list(source_agents)  # type: ignore[attr-defined]
        from ._roster_generation import set_agents_roster

        project_current_mode = getattr(self, "_agents_source_for_current_mode", None)
        if callable(project_current_mode):
            set_agents_roster(
                self, agents_with_children=project_current_mode(source_agents)
            )
        else:
            from ...models._agent_tree import project_clan_tree

            set_agents_roster(
                self, agents_with_children=project_clan_tree(source_agents)
            )

        # Start from the cached unfiltered list (already has dismiss/hide applied)
        if previous_agents is None:
            previous_agents = self._snapshot_agents_for_local_display()
        else:
            previous_agents = list(previous_agents)
        set_agents_roster(self, agents=list(self._agents_with_children))

        self._finalize_agent_list(
            on_agents_tab,
            selected_identity,
            save_unfiltered=False,
            prior_pos=prior_pos,
            previous_agents=previous_agents,
            refresh_display=refresh_display,
        )
        if refresh_content_index:
            self._schedule_agent_content_search_index_refresh()

    def _schedule_agent_content_search_index_refresh(self) -> None:
        """Refresh the prepared content index for cached agents off-thread."""
        query = getattr(self, "_agent_search_query", "") or ""
        if not query:
            self._agent_content_search_index = None
            self._agent_content_search_refresh_generation = (
                getattr(self, "_agent_content_search_refresh_generation", 0) + 1
            )
            return
        agents = list(getattr(self, "_agents_with_children", []) or [])
        if not agents:
            return
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return

        generation = getattr(self, "_agent_content_search_refresh_generation", 0) + 1
        self._agent_content_search_refresh_generation = generation
        source_generation = getattr(self, "_agent_content_search_source_generation", 0)
        source_identities = tuple(agent.identity for agent in agents)
        unread_agent_ids = frozenset(
            getattr(self, "_unread_completed_agent_ids", ()) or ()
        )
        fork_cache = getattr(self._agent_content_search_cache, "fork", None)
        if not callable(fork_cache):
            return
        worker_cache = fork_cache()
        prior_task = getattr(self, "_agent_content_search_refresh_task", None)
        if prior_task is not None and not prior_task.done():
            prior_task.cancel()
        task = loop.create_task(
            self._run_agent_content_search_index_refresh(
                worker_cache=worker_cache,
                agents=agents,
                query=query,
                generation=generation,
                source_generation=source_generation,
                source_identities=source_identities,
                unread_agent_ids=unread_agent_ids,
            )
        )
        self._agent_content_search_refresh_task = task  # type: ignore[attr-defined]

    async def _run_agent_content_search_index_refresh(
        self,
        *,
        worker_cache: Any,
        agents: list[Agent],
        query: str,
        generation: int,
        source_generation: int,
        source_identities: tuple[tuple[AgentType, str, str | None], ...],
        unread_agent_ids: frozenset[tuple[AgentType, str, str | None]] = frozenset(),
    ) -> None:
        """Worker body for cached-agent content index refresh."""
        try:
            index = await asyncio.to_thread(worker_cache.build_index, agents)
        except Exception:
            log.debug("background agent content index refresh failed", exc_info=True)
            return

        live_facade = None
        from ...models.agent_live_query_engine import (
            build_agents_live_query_index,
            evaluate_agents_live_query,
        )

        def _build_and_evaluate() -> tuple[Any, str | None]:
            live_index = build_agents_live_query_index(
                agents,
                generation=generation,
                content_index=index,
                unread_agent_ids=unread_agent_ids,
            )
            return evaluate_agents_live_query(query, live_index)

        try:
            live_facade, _ = await asyncio.to_thread(_build_and_evaluate)
        except Exception:
            log.debug(
                "background agents-live query index refresh failed",
                exc_info=True,
            )
            live_facade = None

        if generation != getattr(self, "_agent_content_search_refresh_generation", 0):
            return
        if query != (getattr(self, "_agent_search_query", "") or ""):
            return
        if source_generation != getattr(
            self, "_agent_content_search_source_generation", 0
        ):
            return
        current_agents = list(getattr(self, "_agents_with_children", []) or [])
        if source_identities != tuple(agent.identity for agent in current_agents):
            return

        self._agent_content_search_cache.merge(worker_cache)
        self._agent_content_search_index = index
        if live_facade is not None:
            self._agents_live_query_facade = live_facade  # type: ignore[attr-defined]

        on_agents_tab = self.current_tab == "agents"
        selected_identity: tuple[AgentType, str, str | None] | None = None
        if on_agents_tab and self._agents and 0 <= self.current_idx < len(self._agents):
            selected_identity = self._agents[self.current_idx].identity
        elif not on_agents_tab:
            selected_identity = getattr(self, "_agents_last_identity", None)

        previous_agents = list(self._agents)
        from ._roster_generation import set_agents_roster

        set_agents_roster(self, agents=current_agents)
        self._finalize_agent_list(
            on_agents_tab,
            selected_identity,
            save_unfiltered=False,
            previous_agents=previous_agents,
        )

    def _cancel_pending_content_search_refresh(self) -> None:
        """Cancel any in-flight content-search index refresh (shutdown hook)."""
        task = getattr(self, "_agent_content_search_refresh_task", None)
        if task is not None and not task.done():
            task.cancel()
        self._agent_content_search_refresh_task = None  # type: ignore[attr-defined]

    def _finalize_agent_list(
        self,
        on_agents_tab: bool,
        selected_identity: tuple[AgentType, str, str | None] | None,
        *,
        save_unfiltered: bool,
        fold_filter_already_applied: bool = False,
        prior_pos: int | None = None,
        precomputed_plan: PreparedFinalizePlan | None = None,
        previous_agents: list[Agent] | None = None,
        refresh_display: bool = True,
    ) -> None:
        """Shared post-processing pipeline for agent list finalization.

        Thin wrapper that delegates to
        :func:`._loading_finalize.finalize_agent_list`. Tests drive this
        method directly; production callers reach it via
        :meth:`_apply_loaded_agents_prepared` and :meth:`_refilter_agents`.
        """
        cancel_member_jump = getattr(self, "_cancel_member_jump_pending", None)
        if callable(cancel_member_jump):
            cancel_member_jump(refresh_footer=False)
        with tui_trace(
            "agents.finalize_agent_list",
            agents=len(getattr(self, "_agents", [])),
            proc_generation=int(getattr(self, "_proc_generation", 0)),
            named_proc_count=sum(
                1
                for agent in getattr(self, "_agents_with_children", [])
                if getattr(agent, "is_named_proc", False)
            ),
        ):
            finalize_agent_list(
                cast(Any, self),
                on_agents_tab,
                selected_identity,
                save_unfiltered=save_unfiltered,
                fold_filter_already_applied=fold_filter_already_applied,
                prior_pos=prior_pos,
                precomputed_plan=precomputed_plan,
                previous_agents=previous_agents,
                refresh_display=refresh_display,
            )
