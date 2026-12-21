"""Shared support for loading agent state from disk."""

from __future__ import annotations

import logging
import os
import sys
import time
from collections.abc import Callable, Set as AbstractSet
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any, cast

from ...util.pump_tasks import spawn_pump_free_task
from ...util.trace import tui_trace
from . import _loading_helpers
from ._loading_compute import (
    _CLEANED_ARTIFACT_DIRS,
    compute_apply_loaded_agents,
    compute_loader_cleanup,
)
from ._loading_state import AgentLoadingStateMixin

_DEFAULT_SLOW_LOADER_STAGE_THRESHOLD_SECONDS = 2.0
_ENV_SLOW_LOADER_STAGE_THRESHOLD_SECONDS = "SASE_TUI_LOADER_LOG_THRESHOLD_SECONDS"
MONITOR_RECONCILE_REFRESH_SOURCE = "monitor_reconcile"
_MONITOR_RECONCILE_BACKSTOP_SECONDS = 30.0
_MonitorReconcileSignature = tuple[tuple[object, ...], ...]


def _slow_loader_stage_threshold_seconds() -> float:
    """Return the slow-stage log threshold, overridable for verification runs."""
    raw = os.environ.get(_ENV_SLOW_LOADER_STAGE_THRESHOLD_SECONDS)
    if raw is None:
        return _DEFAULT_SLOW_LOADER_STAGE_THRESHOLD_SECONDS
    try:
        value = float(raw)
    except ValueError:
        return _DEFAULT_SLOW_LOADER_STAGE_THRESHOLD_SECONDS
    return value if value > 0 else _DEFAULT_SLOW_LOADER_STAGE_THRESHOLD_SECONDS


if TYPE_CHECKING:
    from ...models import Agent
    from ...models.agent import AgentType
    from ...models.agent_content_search import AgentContentSearchIndex
    from ...models.agent_loader import AgentLoadState

log = logging.getLogger(__name__)


@dataclass(frozen=True)
class ExternalDismissalMergeResult:
    file_signature: tuple[int, int] | None
    on_disk_identities: set[tuple[AgentType, str, str | None]]
    new_external_identities: set[tuple[AgentType, str, str | None]]


def compute_external_dismissal_merge(
    *,
    cached_signature: tuple[int, int] | None,
    cached_on_disk_identities: set[tuple[AgentType, str, str | None]],
    cache_initialized: bool,
    dismissed_snapshot: set[tuple[AgentType, str, str | None]],
) -> ExternalDismissalMergeResult | None:
    from ....dismissed_agents import (
        dismissed_agents_file_signature,
        load_dismissed_agents,
    )

    file_signature = dismissed_agents_file_signature()
    if cache_initialized and file_signature == cached_signature:
        return None

    try:
        on_disk = load_dismissed_agents()
    except Exception:
        return None

    if cache_initialized:
        new_external = on_disk - cached_on_disk_identities
    else:
        new_external = on_disk - dismissed_snapshot

    return ExternalDismissalMergeResult(
        file_signature=file_signature,
        on_disk_identities=set(on_disk),
        new_external_identities=new_external,
    )


def _resolve_external_dismissal_merge() -> Callable[..., Any]:
    """Resolve through the disk facade so existing monkeypatches still work."""
    facade = sys.modules.get(f"{__package__}._loading_disk")
    merge = getattr(
        facade,
        "_compute_external_dismissal_merge",
        compute_external_dismissal_merge,
    )
    return cast(Callable[..., Any], merge)


def _resolve_loader_cleanup() -> Callable[..., Any]:
    """Resolve through the disk facade so existing monkeypatches still work."""
    facade = sys.modules.get(f"{__package__}._loading_disk")
    cleanup = getattr(facade, "compute_loader_cleanup", compute_loader_cleanup)
    return cast(Callable[..., Any], cleanup)


def _reconcile_dead_monitor_supervisors_for_tui() -> list[object]:
    """Settle dead-supervisor monitors; return the records that left running."""
    try:
        from sase.monitor import reconcile_dead_supervisors

        return list(reconcile_dead_supervisors())
    except Exception:
        log.debug("Failed to reconcile dead monitor supervisors", exc_info=True)
        return []


class AgentLoadingDiskSupportMixin(AgentLoadingStateMixin):
    """Search indexing, dismissal merging, cleanup, and load telemetry."""

    _monitor_reconcile_scheduled_signature: _MonitorReconcileSignature | None
    _monitor_reconcile_inflight_signature: _MonitorReconcileSignature | None
    _monitor_reconcile_completed_signature: _MonitorReconcileSignature | None
    _monitor_reconcile_completed_mono: float
    _monitor_reconcile_backstop_timer: Any
    _monitor_reconcile_backstop_source: str

    def _prepare_agent_content_search_index_sync(
        self,
        agents: list[Agent],
    ) -> AgentContentSearchIndex | None:
        """Build a content index outside finalization for sync load callers."""
        if not getattr(self, "_agent_search_query", ""):
            self._agent_content_search_index = None
            return None
        for agent in agents:
            _loading_helpers.hydrate_agent_attempt_history(agent)
        worker_cache = self._agent_content_search_cache.fork()
        index = worker_cache.build_index(agents)
        self._agent_content_search_cache.merge(worker_cache)
        self._agent_content_search_index = index
        return index

    async def _prepare_agent_content_search_index_async(
        self,
        agents: list[Agent],
    ) -> AgentContentSearchIndex | None:
        """Build a content index in a worker thread for async load callers."""
        import asyncio

        if not getattr(self, "_agent_search_query", ""):
            self._agent_content_search_index = None
            return None

        def hydrate_attempts() -> None:
            for agent in agents:
                _loading_helpers.hydrate_agent_attempt_history(agent)

        await asyncio.to_thread(hydrate_attempts)
        worker_cache = self._agent_content_search_cache.fork()
        index = await asyncio.to_thread(worker_cache.build_index, agents)
        if not getattr(self, "_agent_search_query", ""):
            return None
        self._agent_content_search_cache.merge(worker_cache)
        self._agent_content_search_index = index
        return index

    async def _prepare_agent_content_search_index_patched_async(
        self,
        published_agents: list[Agent],
        affected_identities: set | frozenset,
        previous: AgentContentSearchIndex | None,
    ) -> AgentContentSearchIndex | None:
        """Patch the content index for only the affected delta rows.

        Scalar exact deltas rewrite a bounded closure, so the delta path
        reuses the previous index's haystacks for every unaffected
        identity and re-reads (mtime-cached) files for just the affected
        rows instead of rebuilding over the full roster.
        """
        import asyncio

        if not getattr(self, "_agent_search_query", ""):
            self._agent_content_search_index = None
            return None
        affected = [
            agent for agent in published_agents if agent.identity in affected_identities
        ]

        def hydrate_affected() -> None:
            for agent in affected:
                _loading_helpers.hydrate_agent_attempt_history(agent)

        await asyncio.to_thread(hydrate_affected)
        worker_cache = self._agent_content_search_cache.fork()
        index = await asyncio.to_thread(worker_cache.patch_index, previous, affected)
        if not getattr(self, "_agent_search_query", ""):
            return None
        self._agent_content_search_cache.merge(worker_cache)
        self._agent_content_search_index = index
        return index

    def _external_dismissal_merge_result(
        self,
        dismissed_snapshot: set[tuple[AgentType, str, str | None]],
    ) -> ExternalDismissalMergeResult | None:
        return _resolve_external_dismissal_merge()(
            cached_signature=getattr(self, "_dismissed_agents_disk_signature", None),
            cached_on_disk_identities=set(
                getattr(self, "_dismissed_agents_disk_identities", set())
            ),
            cache_initialized=bool(
                getattr(self, "_dismissed_agents_disk_signature_initialized", False)
            ),
            dismissed_snapshot=dismissed_snapshot,
        )

    def _apply_external_dismissal_merge(
        self, result: ExternalDismissalMergeResult | None
    ) -> None:
        if result is None:
            return
        self._dismissed_agents_disk_signature = result.file_signature
        self._dismissed_agents_disk_identities = set(result.on_disk_identities)
        self._dismissed_agents_disk_signature_initialized = True
        if result.new_external_identities:
            self._dismissed_agents.update(result.new_external_identities)

    def _merge_external_dismissals(self) -> None:
        """Union on-disk dismissed-agent identities into the in-memory set.

        External processes (Telegram kill, ``sase agent kill``, gchat) write
        to ``~/.sase/dismissed_agents.json`` directly via
        :func:`sase.agent.running.kill_named_agent`. Without this merge a
        long-lived TUI would never observe those entries on its next refresh
        and would re-classify the killed agent as FAILED.

        Only unions in new entries — never drops in-memory entries that
        haven't been flushed to disk yet (the optimistic kill flow updates
        memory first and persists asynchronously).
        """
        result = self._external_dismissal_merge_result(set(self._dismissed_agents))
        self._apply_external_dismissal_merge(result)

    def _schedule_loader_cleanup(
        self,
        dismissed_snapshot: set[tuple[AgentType, str, str | None]],
        dismissed_from_loader: list[Agent],
        *,
        source: str,
        load_kind: str,
    ) -> None:
        """Queue one latest-wins self-healing pass after rows are applied."""
        if not dismissed_snapshot and not dismissed_from_loader:
            return
        self._loader_cleanup_pending_request = (
            set(dismissed_snapshot),
            list(dismissed_from_loader),
            source,
            load_kind,
        )
        if getattr(self, "_loader_cleanup_running", False):
            self._loader_cleanup_pending = True
            return
        self._loader_cleanup_running = True
        self._loader_cleanup_pending = False
        self._spawn_loader_cleanup_task()

    def _spawn_loader_cleanup_task(self) -> None:
        """Run loader cleanup outside Textual's serial message pump."""
        task = spawn_pump_free_task(
            self,
            self._run_loader_cleanup(),
            name="sase-agents-loader-cleanup",
            registry_attr="_loader_cleanup_async_tasks",
        )
        if task is None:
            self._loader_cleanup_running = False

    def _schedule_monitor_reconcile(self, *, source: str, force: bool = False) -> None:
        """Queue one latest-wins dead-supervisor settle pass after a load.

        An empty in-memory monitor signature is not an immediate scan: the
        displayed roster can hide candidates (filters, bounded loads, other
        projects). Empty loads arm the 30 s post-ready backstop instead of
        starting a worker. A positive signature change still requests the
        existing worker after the startup and activity gates.
        """
        if source == MONITOR_RECONCILE_REFRESH_SOURCE:
            return
        if not getattr(self, "_startup_deferred_loads_released", True):
            self._startup_deferred_monitor_reconcile_pending = True
            self._startup_deferred_monitor_reconcile_source = source
            return
        # Incomplete test harnesses skip; AceApp always initializes these flags.
        if not hasattr(self, "_monitor_reconcile_running"):
            return
        signature = self._monitor_reconcile_signature()
        now = time.monotonic()
        completed_signature = getattr(
            self,
            "_monitor_reconcile_completed_signature",
            None,
        )
        completed_mono = float(getattr(self, "_monitor_reconcile_completed_mono", 0.0))
        if (
            signature == completed_signature
            and now - completed_mono < _MONITOR_RECONCILE_BACKSTOP_SECONDS
        ):
            return
        if not signature and not force:
            self._arm_monitor_reconcile_backstop(source=source)
            return
        self._cancel_monitor_reconcile_backstop()
        self._monitor_reconcile_pending_source = source
        if self._monitor_reconcile_running:
            if signature == getattr(
                self, "_monitor_reconcile_inflight_signature", None
            ):
                return
            self._monitor_reconcile_pending = True
            return
        self._monitor_reconcile_running = True
        self._monitor_reconcile_pending = False
        self._monitor_reconcile_scheduled_signature = signature
        self._spawn_monitor_reconcile_task()

    def _arm_monitor_reconcile_backstop(self, *, source: str) -> None:
        """Coalesce empty-roster recovery onto the existing 30 s cadence."""
        self._monitor_reconcile_backstop_source = source
        if getattr(self, "_monitor_reconcile_backstop_timer", None) is not None:
            return
        set_timer = getattr(self, "set_timer", None)
        if not callable(set_timer):
            return
        self._monitor_reconcile_backstop_timer = set_timer(
            _MONITOR_RECONCILE_BACKSTOP_SECONDS,
            self._on_monitor_reconcile_backstop,
        )

    def _on_monitor_reconcile_backstop(self) -> None:
        """Run the bounded backend query after the empty-roster delay."""
        self._monitor_reconcile_backstop_timer = None
        source = getattr(
            self, "_monitor_reconcile_backstop_source", "monitor_reconcile_backstop"
        )
        self._schedule_monitor_reconcile(source=source, force=True)

    def _cancel_monitor_reconcile_backstop(self) -> None:
        """Drop a pending empty-roster backstop timer."""
        timer = getattr(self, "_monitor_reconcile_backstop_timer", None)
        self._monitor_reconcile_backstop_timer = None
        if timer is None:
            return
        stop = getattr(timer, "stop", None)
        if callable(stop):
            try:
                stop()
            except Exception:
                pass

    def _spawn_monitor_reconcile_task(self) -> None:
        """Run monitor reconciliation outside Textual's serial message pump."""
        task = spawn_pump_free_task(
            self,
            self._run_monitor_reconcile(),
            name="sase-agents-monitor-reconcile",
            registry_attr="_monitor_reconcile_async_tasks",
        )
        if task is None:
            self._monitor_reconcile_running = False

    async def _run_monitor_reconcile(self) -> None:
        """Run one reconcile pass and coalesce any burst into one trailing pass."""
        import asyncio

        nav_gate = getattr(self, "_nav_gate", None)
        if nav_gate is not None and nav_gate.is_navigating():
            delay = nav_gate.time_until_idle() + 0.05
            self.set_timer(delay, self._spawn_monitor_reconcile_task)  # type: ignore[attr-defined]
            return
        if getattr(self, "_agents_loading", False):
            self.set_timer(0.05, self._spawn_monitor_reconcile_task)  # type: ignore[attr-defined]
            return

        source = getattr(self, "_monitor_reconcile_pending_source", "unknown")
        signature = self._monitor_reconcile_signature()
        self._monitor_reconcile_inflight_signature = signature
        self._monitor_reconcile_pending = False
        reconcile_start = time.perf_counter()
        try:
            with tui_trace("agents.monitor_reconcile", source=source):
                settled = await asyncio.to_thread(
                    _reconcile_dead_monitor_supervisors_for_tui
                )
            reconcile_elapsed = time.perf_counter() - reconcile_start
            log.debug(
                "agents monitor reconcile: elapsed=%.3fs settled=%d",
                reconcile_elapsed,
                len(settled),
            )
            self._record_slow_loader_stages(
                source=source,
                load_kind="monitor_reconcile",
                stages={"monitor_reconcile": reconcile_elapsed},
                settled=len(settled),
            )
            if settled:
                refresh = getattr(self, "_schedule_agents_async_refresh", None)
                if callable(refresh):
                    refresh(source=MONITOR_RECONCILE_REFRESH_SOURCE)
            self._monitor_reconcile_completed_signature = signature
            self._monitor_reconcile_completed_mono = time.monotonic()
        except Exception:
            log.exception("Agents monitor reconcile failed")
        finally:
            has_followup = bool(getattr(self, "_monitor_reconcile_pending", False))
            self._monitor_reconcile_running = False
            self._monitor_reconcile_inflight_signature = None
            if has_followup:
                self._monitor_reconcile_pending = False
                self._monitor_reconcile_running = True
                self._spawn_monitor_reconcile_task()

    def _monitor_reconcile_signature(self) -> _MonitorReconcileSignature:
        """Return a memory-only signature of monitor rows in the roster."""
        rows = []
        for agent in getattr(self, "_agents", ()):
            if not getattr(agent, "is_monitor", False) and not getattr(
                agent,
                "monitor_id",
                None,
            ):
                continue
            rows.append(
                (
                    getattr(agent, "identity", None),
                    getattr(agent, "monitor_id", None),
                    getattr(agent, "monitor_state", None),
                    getattr(agent, "monitor_start_status", None),
                    getattr(agent, "monitor_stop_status", None),
                    getattr(agent, "stop_time", None),
                )
            )
        return tuple(rows)

    async def _run_loader_cleanup(self) -> None:
        """Run one cleanup request and coalesce any burst into one trailing pass."""
        import asyncio

        nav_gate = getattr(self, "_nav_gate", None)
        if nav_gate is not None and nav_gate.is_navigating():
            delay = nav_gate.time_until_idle() + 0.05
            self.set_timer(delay, self._spawn_loader_cleanup_task)  # type: ignore[attr-defined]
            return

        request = getattr(self, "_loader_cleanup_pending_request", None)
        self._loader_cleanup_pending_request = None
        self._loader_cleanup_pending = False
        if request is None:
            self._loader_cleanup_running = False
            return

        dismissed_snapshot, dismissed_from_loader, source, load_kind = request
        cleanup_start = time.perf_counter()
        try:
            orphaned, cleaned_dirs = await asyncio.to_thread(
                _resolve_loader_cleanup(),
                dismissed_snapshot,
                dismissed_from_loader,
            )
            cleanup_elapsed = time.perf_counter() - cleanup_start
            if orphaned:
                removed = set(self._dismissed_agents) & orphaned
                if removed:
                    self._dismissed_agents -= removed
                    from ....dismissed_agents import remove_dismissed_agents

                    # Merge-remove only the orphans so this write cannot
                    # drop identities other writers added meanwhile.
                    try:
                        persisted = await asyncio.to_thread(
                            remove_dismissed_agents, removed
                        )
                    except OSError:
                        log.exception("Failed to remove orphaned dismissed agents")
                    else:
                        self._schedule_artifact_index_maintenance(
                            dismissed=persisted,
                            force=True,
                            source="loader_cleanup",
                        )
            if cleaned_dirs:
                _CLEANED_ARTIFACT_DIRS.update(cleaned_dirs)
            log.debug(
                "agents loader cleanup: elapsed=%.3fs orphaned=%d cleaned=%d",
                cleanup_elapsed,
                len(orphaned),
                len(cleaned_dirs),
            )
            self._record_slow_loader_stages(
                source=source,
                load_kind=load_kind,
                stages={"cleanup": cleanup_elapsed},
                orphaned=len(orphaned),
                cleaned=len(cleaned_dirs),
            )
        except Exception:
            log.exception("Agents loader cleanup failed")
        finally:
            has_followup = self._loader_cleanup_pending_request is not None
            self._loader_cleanup_running = False
            if has_followup:
                self._loader_cleanup_pending = False
                self._loader_cleanup_running = True
                self._spawn_loader_cleanup_task()

    def _record_slow_loader_stages(
        self,
        *,
        source: str,
        load_kind: str,
        stages: dict[str, float],
        disk_substages: dict[str, float] | None = None,
        **fields: Any,
    ) -> None:
        """Persist slow-stage timings without putting log I/O on the UI loop.

        The slow-stage threshold rules are unchanged: *disk_substages* is
        only written when the record itself is written, as a
        ``disk_substages`` object alongside ``stages_seconds``.
        """
        import asyncio

        threshold_seconds = _slow_loader_stage_threshold_seconds()
        slow_stages = sorted(
            name for name, elapsed in stages.items() if elapsed >= threshold_seconds
        )
        if not slow_stages:
            return
        from sase.logs import log_tui_agent_load

        record: dict[str, Any] = {
            "timestamp": datetime.now(UTC).isoformat(),
            "event": "tui_agent_load_slow",
            "pid": os.getpid(),
            "app_instance_id": getattr(self, "_app_instance_id", None),
            "source": source,
            "load_kind": load_kind,
            "threshold_seconds": threshold_seconds,
            "slow_stages": slow_stages,
            "stages_seconds": {
                name: round(elapsed, 6) for name, elapsed in stages.items()
            },
        }
        if disk_substages is not None:
            record["disk_substages"] = {
                name: round(elapsed, 6) for name, elapsed in disk_substages.items()
            }
        record.update(fields)
        spawn_pump_free_task(
            self,
            asyncio.to_thread(log_tui_agent_load, record),
            name="sase-agents-loader-telemetry",
            registry_attr="_loader_cleanup_async_tasks",
        )

    def _apply_loaded_agents(
        self,
        all_agents: list[Agent],
        dismissed_from_loader: list[Agent],
        on_agents_tab: bool,
        selected_identity: tuple[AgentType, str, str | None] | None,
        load_state: AgentLoadState | None = None,
        effective_runner_limit: int | None = None,
        dismissed_bundle_snapshot: AbstractSet[tuple[AgentType, str, str | None]]
        | None = None,
    ) -> None:
        """Apply loaded agent data to app state (main thread only).

        Sync callers own the cleanup pass. The async path prepares its data
        on a worker thread and calls ``_apply_loaded_agents_prepared`` directly.
        """
        if not self._agents_loading:
            orphaned, cleaned_dirs = _resolve_loader_cleanup()(
                set(self._dismissed_agents), dismissed_from_loader
            )
            if orphaned:
                self._dismissed_agents -= orphaned
            if cleaned_dirs:
                _CLEANED_ARTIFACT_DIRS.update(cleaned_dirs)
        else:
            orphaned = set()

        with tui_trace(
            "agents.worker_prep",
            agents=len(all_agents),
            dismissed=len(dismissed_from_loader),
        ):
            prep = compute_apply_loaded_agents(
                all_agents,
                dismissed_from_loader,
                set(self._dismissed_agents),
                bool(self.hide_non_run_agents),
                dismissed_bundle_snapshot=dismissed_bundle_snapshot,
                explicit_removals=(
                    self._explicit_removal_snapshot()  # type: ignore[attr-defined]
                    if hasattr(self, "_explicit_removal_snapshot")
                    else None
                ),
            )
        self._prepare_agent_content_search_index_sync(prep.filtered_agents)
        self._apply_loaded_agents_prepared(
            prep,
            on_agents_tab=on_agents_tab,
            selected_identity=selected_identity,
            load_state=load_state,
            persist_dismissed_changes=bool(orphaned)
            or bool(prep.recovered_bundle_identities)
            or bool(prep.auto_dismissed_identities),
            removed_dismissed_identities=orphaned or None,
            effective_runner_limit=effective_runner_limit,
        )
