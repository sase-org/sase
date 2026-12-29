"""Async worker composition for the agent prompt panel display."""

from __future__ import annotations

from collections.abc import Callable, Collection
from typing import Any

from textual.worker import Worker

from ...models._agent_clan_sections import (
    ClanDiskSection,
    ClanDiskSnapshot,
    ClanInMemorySnapshot,
)
from ...models.agent import Agent
from ...models.agent_tribe_summary import TribePanelIdentity
from ...models.agent_bead import resolve_bead_display, should_resolve_bead_display
from ._agent_clan_aggregation import build_clan_disk_snapshot
from ._agent_display_async_agent import AgentDisplayAgentWorkerMixin
from ._agent_display_async_groups import AgentDisplayGroupWorkerMixin
from ._agent_display_async_types import AgentDetailRenderContext
from ._agent_display_header_summary import (
    LANE_RESOLUTION_BATCHES,
    build_detail_header_summary,
    enrich_memory_versions,
    merge_detail_header_summary_lanes,
    should_refresh_detail_header_summary,
    with_detail_header_summary_lane_tokens,
)
from ._agent_display_state import (
    ALL_DETAIL_CONTEXT_LANES,
    DetailContextLane,
    DetailHeaderSummary,
)
from ._agent_tribe_aggregation import (
    TribeEnrichmentResult,
    TribeEnrichmentSection,
    TribeUnitSource,
    build_tribe_enrichment,
)
from ..file_panel._linked_deltas import (
    compute_linked_delta_groups,
    should_refresh_linked_delta_groups,
)


class AgentDisplayWorkerMixin(
    AgentDisplayGroupWorkerMixin,
    AgentDisplayAgentWorkerMixin,
):
    """Compose all async workers used by ``AgentPromptPanel``."""

    def set_agent_detail_render_context(
        self,
        *,
        generation: int,
        attempt_view_mode: str,
        attempt_pinned_number: int | None,
        is_current: Callable[[tuple[Any, ...], int, str, int | None], bool],
    ) -> None:
        """Capture AgentDetail state used by async prompt-panel workers."""
        self._agent_detail_render_context = AgentDetailRenderContext(  # type: ignore[attr-defined]
            generation=generation,
            attempt_view_mode=attempt_view_mode,
            attempt_pinned_number=attempt_pinned_number,
            is_current=is_current,
        )

    def _build_clan_disk_snapshot(
        self,
        agent: Agent,
        in_memory: ClanInMemorySnapshot,
        *,
        sections: Collection[ClanDiskSection],
        slow_tool_threshold_ms: int,
    ) -> ClanDiskSnapshot:
        """Keep the historical builder patch point at the composition boundary."""
        return build_clan_disk_snapshot(
            self,
            agent,
            in_memory,
            sections=sections,
            slow_tool_threshold_ms=slow_tool_threshold_ms,
        )

    def _build_tribe_enrichment(
        self,
        panel_identity: TribePanelIdentity,
        sources: tuple[TribeUnitSource, ...],
        *,
        sections: Collection[TribeEnrichmentSection],
        slow_tool_threshold_ms: int,
    ) -> TribeEnrichmentResult:
        """Keep the historical builder patch point at the composition boundary."""
        return build_tribe_enrichment(
            self,
            panel_identity,
            sources,
            sections=sections,
            slow_tool_threshold_ms=slow_tool_threshold_ms,
        )

    def _should_refresh_detail_header_summary(
        self, agent: Agent
    ) -> frozenset[DetailContextLane]:
        """Keep the historical refresh-decision patch point stable."""
        return should_refresh_detail_header_summary(self, agent)

    def _build_detail_header_summary(
        self,
        agent: Agent,
        *,
        lanes: frozenset[DetailContextLane] = ALL_DETAIL_CONTEXT_LANES,
        should_continue: Callable[[], bool] | None = None,
        publish: Callable[[DetailHeaderSummary], None] | None = None,
    ) -> object:
        """Keep the historical header-builder patch point stable.

        Resolves ``lanes`` cheapest-first across ``LANE_RESOLUTION_BATCHES``
        (bead sase-l6.4), merging each completed batch into a self-contained
        partial summary. A superseded request may stop between batches and
        return only the lanes it completed. The app-owned worker publishes
        intermediate batches and commits the final result on the UI thread.
        """
        call_from_thread = None
        if publish is None:
            try:
                app = self.app  # type: ignore[attr-defined]
            except Exception:
                app = None
            call_from_thread = getattr(app, "call_from_thread", None)

        should_continue = should_continue or (lambda: True)
        remaining = set(lanes)
        merged: DetailHeaderSummary | None = None
        for batch in LANE_RESOLUTION_BATCHES:
            if not should_continue():
                break
            batch_lanes = frozenset(batch & remaining)
            if not batch_lanes:
                continue
            remaining -= batch_lanes
            partial = build_detail_header_summary(agent, lanes=batch_lanes)
            merged = (
                partial
                if merged is None
                else merge_detail_header_summary_lanes(merged, partial)
            )
            if "memory" in batch_lanes:
                # Memory version chips resolve on the memory batch before
                # its own publish, so they ride that publish (no extra
                # publish) and row resolution is never delayed by chip I/O.
                # Only visible rows plus the launch row resolve.
                try:
                    merged = enrich_memory_versions(
                        merged, agent, history=self._memory_history()
                    )
                    merged = with_detail_header_summary_lane_tokens(
                        merged, frozenset({"memory"}), force=True
                    )
                except Exception:
                    pass
            if remaining:
                if publish is not None:
                    publish(merged)
                elif callable(call_from_thread):
                    call_from_thread(
                        self._publish_partial_detail_header_summary,  # type: ignore[attr-defined]
                        agent,
                        merged,
                    )
        if merged is None:
            return None
        return merged

    def _memory_history(self) -> Any | None:
        """Return the app-scoped history, or ``None`` outside a live app."""
        try:
            from sase.ace.tui.memory_history import ace_memory_history

            return ace_memory_history(self.app)  # type: ignore[attr-defined]
        except Exception:
            return None

    @staticmethod
    def _should_resolve_bead_display(agent: Agent) -> bool:
        return should_resolve_bead_display(agent)

    @staticmethod
    def _resolve_bead_display(agent: Agent) -> str | None:
        return resolve_bead_display(agent)

    @staticmethod
    def _should_refresh_linked_delta_groups(agent: Agent) -> bool:
        return should_refresh_linked_delta_groups(agent)

    @staticmethod
    def _compute_linked_delta_groups(agent: Agent) -> object:
        return compute_linked_delta_groups(agent)

    def on_worker_state_changed(self, event: Worker.StateChanged) -> None:
        """Dispatch the cooperative worker hook exactly once.

        Textual already invokes every ``on_worker_state_changed`` along the
        MRO, so this most-derived handler is the single dispatcher: it fans
        out to :meth:`_panel_worker_hook`, which chains cooperatively to the
        workflow display hook below.
        """
        self._panel_worker_hook(event)

    def _panel_worker_hook(self, event: Worker.StateChanged) -> None:
        """Apply async worker results while preserving later MRO handlers."""
        handler = getattr(super(), "_panel_worker_hook", None)
        if callable(handler):
            handler(event)
        self._apply_agent_bead_display_worker_result(event.worker, event.state)
        self._apply_agent_linked_delta_worker_result(event.worker, event.state)
        self._apply_agent_detail_header_enrichment_result(event.worker, event.state)
        self._apply_clan_section_enrichment_result(event.worker, event.state)
        self._apply_tribe_section_enrichment_result(event.worker, event.state)
