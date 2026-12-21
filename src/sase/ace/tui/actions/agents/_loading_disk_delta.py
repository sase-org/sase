"""Artifact-delta disk-load orchestration for :class:`AgentLoadingDiskMixin`."""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass, replace
from pathlib import Path

from ...models.agent_content_search import AgentContentSearchIndex
from ...models._agent_loader_artifacts import slow_loader_load_state_fields
from . import _loading_helpers
from ._loading_compute import (
    attach_finalize_plan_to_boundary,
    prepare_loaded_agents_worker_boundary,
)
from ._loading_graph import (
    ExactDeltaFastPath,
    classify_exact_delta_fast_path,
    exact_delta_consumed_projection_unchanged,
    share_back_boundary_fast,
)
from ._loading_compute_types import PreparedApplyBoundary, PreparedApplySnapshot
from ._loading_state import AgentLoadingStateMixin
from ._refresh_trace import (
    classify_agents_data_cost,
    normalize_refresh_source,
    record_agents_refresh_trace,
)

log = logging.getLogger(__name__)


@dataclass(frozen=True)
class _FinalizedDeltaBoundary:
    """Worker result for the finalize and exact-delta share-back step."""

    boundary: PreparedApplyBoundary
    fast_path: ExactDeltaFastPath
    shared_before: int
    shared_live: int
    share_back_seconds: float


def _finalize_delta_boundary_worker(
    boundary: PreparedApplyBoundary,
    snapshot: PreparedApplySnapshot,
    *,
    content_index: AgentContentSearchIndex | None,
) -> _FinalizedDeltaBoundary:
    """Finalize and share back in one worker step before UI-thread apply."""
    boundary = attach_finalize_plan_to_boundary(
        boundary,
        snapshot,
        content_index=content_index,
    )
    fast_path = classify_exact_delta_fast_path(snapshot)
    shared_before = len(boundary.fold.unfiltered_agents)
    shared_live = 0
    share_back_seconds = 0.0
    if fast_path.eligible:
        share_back_start = time.perf_counter()
        boundary = share_back_boundary_fast(boundary, snapshot)
        share_back_seconds = time.perf_counter() - share_back_start
        live_ids = {id(agent) for agent in snapshot.cached_agents_with_children}
        live_ids.update(id(agent) for agent in snapshot.capacity_agents_with_children)
        live_ids.update(id(agent) for agent in snapshot.fleet_rows)
        shared_live = sum(
            1 for agent in boundary.fold.unfiltered_agents if id(agent) in live_ids
        )
    return _FinalizedDeltaBoundary(
        boundary=boundary,
        fast_path=fast_path,
        shared_before=shared_before,
        shared_live=shared_live,
        share_back_seconds=share_back_seconds,
    )


class AgentLoadingDiskDeltaMixin(AgentLoadingStateMixin):
    """Exact-artifact delta disk loads."""

    async def _load_agent_artifact_delta_async(
        self,
        artifact_dirs: list[Path],
        *,
        source: str = "unknown",
        deleted_artifact_dirs: list[Path] | None = None,
    ) -> bool:
        """Load and apply a bounded exact-artifact delta.

        Returns False when the exact scan could not cover every requested
        artifact dir and the caller should fall back to a broad refresh.
        """
        import asyncio

        from ....patch import find_all_patches_cached

        source = normalize_refresh_source(source)
        capacity_generation = int(getattr(self, "_agents_capacity_generation", 0))
        merge_result = await asyncio.to_thread(
            self._external_dismissal_merge_result, set(self._dismissed_agents)
        )
        self._apply_external_dismissal_merge(merge_result)
        dismissed_snapshot = set(self._dismissed_agents)
        patch_snapshot = await asyncio.to_thread(
            find_all_patches_cached,
            include_states="all",
        )
        disk_start = time.perf_counter()
        load_result = await asyncio.to_thread(
            _loading_helpers.load_agent_artifact_delta_from_disk_with_state,
            dismissed_snapshot,
            artifact_dirs,
            patch_snapshot=patch_snapshot,
            source=source,
            update_index=not getattr(self, "_artifact_index_schema_bypass", False),
            deleted_artifact_dirs=deleted_artifact_dirs or (),
        )
        dismissed_bundle_snapshot = getattr(
            load_result, "dismissed_bundle_identities", None
        )
        all_agents = load_result.all_agents
        dismissed_from_loader = load_result.dismissed_from_loader
        disk_elapsed = time.perf_counter() - disk_start
        data_cost = classify_agents_data_cost(artifact_delta=True)
        record_agents_refresh_trace(
            self,
            stage="data_loaded",
            source=source,
            data_cost=data_cost,
            agents=len(all_agents),
            dismissed=len(dismissed_from_loader),
            disk_ms=disk_elapsed * 1000.0,
            load_tier=load_result.load_state.tier,
            artifact_source=load_result.load_state.artifact_source,
            complete_history=load_result.load_state.complete_history,
        )
        if load_result.load_state.repair_recommended:
            record_agents_refresh_trace(
                self,
                stage="fallback",
                source=source,
                data_cost=data_cost,
                fallback_reason="missing_artifact_dir",
            )
            return False

        on_agents_tab, selected_identity = self._capture_agents_apply_selection()

        if getattr(self, "_agents_repro_capture", None) is not None:
            from ...repro.capture import record_agents_tab_loader_result

            record_agents_tab_loader_result(
                self,
                load_state=load_result.load_state,
                agents=all_agents,
                dismissed_from_loader=dismissed_from_loader,
                on_agents_tab=on_agents_tab,
                selected_identity=selected_identity,
                source="artifact_delta_load",
            )

        worker_snapshot = self._make_prepared_apply_snapshot(
            on_agents_tab=on_agents_tab,
            selected_identity=selected_identity,
            load_state=load_result.load_state,
        )
        worker_snapshot = replace(
            worker_snapshot,
            capacity_generation=capacity_generation,
        )

        deleted_dirs = set(load_result.load_state.deleted_artifact_dirs)
        if deleted_artifact_dirs:
            deleted_dirs.update(
                str(Path(path).expanduser()) for path in deleted_artifact_dirs
            )
        if exact_delta_consumed_projection_unchanged(
            all_agents,
            worker_snapshot.cached_agents_with_children,
            deleted_artifact_dirs=deleted_dirs,
        ):
            from ...util.trace import tui_trace

            with tui_trace(
                "agents.exact_delta_prep_unchanged",
                incoming=len(all_agents),
                cached=len(worker_snapshot.cached_agents_with_children),
                source=source,
            ):
                pass
            record_agents_refresh_trace(
                self,
                stage="delta_prep_unchanged",
                source=source,
                data_cost=data_cost,
                agents=len(all_agents),
                dismissed=len(dismissed_from_loader),
            )
            schedule_hints = getattr(self, "_schedule_live_hint_refresh", None)
            if callable(schedule_hints):
                schedule_hints(source=source)
            self._schedule_monitor_reconcile(source=source)
            return True

        prep_start = time.perf_counter()
        boundary = await asyncio.to_thread(
            prepare_loaded_agents_worker_boundary,
            all_agents,
            dismissed_from_loader,
            set(self._dismissed_agents),
            bool(self.hide_non_run_agents),
            worker_snapshot,
            dismissed_bundle_snapshot=dismissed_bundle_snapshot,
        )
        from ._loading_delta_scaled import scoped_affected_identities

        scoped_affected = scoped_affected_identities(worker_snapshot, all_agents)
        previous_index = getattr(self, "_agent_content_search_index", None)
        if scoped_affected is not None and previous_index is not None:
            content_index = (
                await self._prepare_agent_content_search_index_patched_async(
                    boundary.fold.local_unfiltered_agents,
                    scoped_affected,
                    previous_index,
                )
            )
        else:
            content_index = await self._prepare_agent_content_search_index_async(
                boundary.fold.local_unfiltered_agents
            )
        finalized = await asyncio.to_thread(
            _finalize_delta_boundary_worker,
            boundary,
            worker_snapshot,
            content_index=content_index,
        )
        boundary = finalized.boundary
        fast_path = finalized.fast_path
        if fast_path.eligible:
            ui_share_back_start = time.perf_counter()
            shared_before = finalized.shared_before
            shared_live = finalized.shared_live
            retained_new = shared_before - shared_live
            share_back_ui_seconds = time.perf_counter() - ui_share_back_start
            from ...util.trace import tui_trace

            with tui_trace(
                "agents.exact_delta_share_back",
                reason=fast_path.reason,
                roster=shared_before,
                shared_live=shared_live,
                retained_new=retained_new,
                share_back_worker_ms=finalized.share_back_seconds * 1000.0,
                share_back_ui_ms=share_back_ui_seconds * 1000.0,
            ):
                pass
            record_agents_refresh_trace(
                self,
                stage="delta_copy_fast_path",
                source=source,
                data_cost=data_cost,
                agents=shared_before,
                dismissed=len(dismissed_from_loader),
                fallback_reason=None,
            )
        else:
            record_agents_refresh_trace(
                self,
                stage="delta_copy_fallback",
                source=source,
                data_cost=data_cost,
                agents=len(all_agents),
                dismissed=len(dismissed_from_loader),
                fallback_reason=fast_path.reason,
            )
        prep_elapsed = time.perf_counter() - prep_start
        log.debug("agents artifact delta load: prep=%.3fs", prep_elapsed)

        apply_start = time.perf_counter()
        previous_active_source = getattr(
            self, "_agents_refresh_active_source", "unknown"
        )
        installed_active_source = previous_active_source == "unknown"
        if installed_active_source:
            self._agents_refresh_active_source = source
        # Re-capture the live selection synchronously at the apply seam with
        # no await between here and the apply, so navigation made during the
        # worker prep / index / finalize-plan awaits survives via the
        # finalize stale-token check.
        on_agents_tab, selected_identity = self._capture_agents_apply_selection()
        try:
            self._apply_loaded_agents_prepared(
                boundary.prep,
                on_agents_tab=on_agents_tab,
                selected_identity=selected_identity,
                load_state=load_result.load_state,
                persist_dismissed_changes=bool(
                    boundary.prep.recovered_bundle_identities
                )
                or bool(boundary.prep.auto_dismissed_identities),
                incomplete_merge_already_applied=True,
                precomputed_boundary=boundary,
                precomputed_fold_levels=worker_snapshot.fold_levels,
            )
        finally:
            if installed_active_source:
                self._agents_refresh_active_source = previous_active_source
        apply_elapsed = time.perf_counter() - apply_start
        log.debug("agents artifact delta load: apply=%.3fs", apply_elapsed)
        self._schedule_loader_cleanup(
            dismissed_snapshot,
            dismissed_from_loader,
            source=source,
            load_kind="artifact_delta",
        )
        self._schedule_monitor_reconcile(source=source)
        self._record_slow_loader_stages(
            source=source,
            load_kind="artifact_delta",
            stages={
                "disk": disk_elapsed,
                "prep": prep_elapsed,
                "apply": apply_elapsed,
            },
            disk_substages=None,
            agents=len(all_agents),
            dismissed=len(dismissed_from_loader),
            **slow_loader_load_state_fields(load_result.load_state),
        )
        return True
