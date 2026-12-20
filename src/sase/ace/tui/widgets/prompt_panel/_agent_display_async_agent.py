"""Per-agent workers for the agent prompt panel display."""

from __future__ import annotations

import logging
import weakref
from collections.abc import Callable
from dataclasses import replace
from typing import Any, cast

from textual.worker import Worker, WorkerState

from ...models.agent import Agent
from ...models.agent_bead import cached_bead_display, resolve_bead_display
from ._agent_display_async_types import (
    AgentDetailRenderContext,
    BeadDisplayResolveRequest,
    DetailHeaderEnrichmentRequest,
    LinkedDeltaResolveRequest,
)
from ._agent_display_header_summary import (
    cache_detail_header_summary,
    get_cached_detail_header_summary,
)
from ._agent_display_header_summary_cache import FAST_DETAIL_CONTEXT_LANES
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from ._agent_display_header_worker import (
        app_header_enrichment_service as _AppHeaderService,
    )
from ._agent_display_state import (
    ALL_DETAIL_CONTEXT_LANES,
    DetailContextLane,
    DetailHeaderSummary,
)
from ._messages import AgentDetailHeaderEnriched
from ..file_panel._messages import LinkedDeltasRefreshed

log = logging.getLogger(__name__)


def _summary_is_fast_lane(summary: DetailHeaderSummary) -> bool:
    """Return whether a resolved summary carries Fast-Lane content."""
    return bool(summary.ready_lanes & frozenset(FAST_DETAIL_CONTEXT_LANES))


def _lazy_header_enrichment_service(host: object) -> Any | None:
    """Return the app-owned enrichment service without eager startup import.

    The header worker stays off the TUI startup closure: when its module is
    not yet loaded this returns None so keystroke paths keep using the
    Textual worker adapter with zero synchronous disk I/O. Callers warm the
    module off-thread via `_warm_header_worker_off_thread` so later
    selections use the dual Fast/Slow executors.
    """
    import sys

    module_name = "sase.ace.tui.widgets.prompt_panel._agent_display_header_worker"
    if module_name not in sys.modules:
        return None
    try:
        from ._agent_display_header_worker import app_header_enrichment_service

        return app_header_enrichment_service(host)
    except Exception:
        return None


def _warm_header_worker_off_thread() -> None:
    """Import the header worker off the event loop for future selections."""
    import sys
    import threading

    module_name = "sase.ace.tui.widgets.prompt_panel._agent_display_header_worker"
    if module_name in sys.modules:
        return

    def _import() -> None:
        try:
            import importlib

            importlib.import_module(module_name)
        except Exception:
            pass

    try:
        thread = threading.Thread(
            target=_import, name="sase-header-worker-warm", daemon=True
        )
        thread.start()
    except Exception:
        pass


def _weak_agent_worker[T](
    agent: Agent, work: Callable[[Agent], T]
) -> Callable[[], T | None]:
    """Run *work* on *agent* without letting a finished Worker pin the row.

    Textual keeps the worker callable after cancel/replace. A nested function
    that closes over the ``Agent`` then forms an unreachable Worker↔callable
    cycle that SAVEALL reports as leftover session graphs. The weakref lets
    roster replacement release the old row; a collected agent skips the body.
    """

    agent_ref = weakref.ref(agent)

    def body() -> T | None:
        current = agent_ref()
        if current is None:
            return None
        return work(current)

    return body


class AgentDisplayAgentWorkerMixin:
    """Async enrichment workers for individual agent rows."""

    def _start_agent_bead_display_resolve_from_context(self, agent: Agent) -> None:
        context: AgentDetailRenderContext | None = getattr(
            self, "_agent_detail_render_context", None
        )
        if context is None or context.attempt_pinned_number is not None:
            return
        if not self._should_resolve_bead_display(agent):  # type: ignore[attr-defined]
            return

        self.start_agent_bead_display_resolve(
            agent,
            generation=context.generation,
            attempt_view_mode=context.attempt_view_mode,
            attempt_pinned_number=context.attempt_pinned_number,
            is_current=context.is_current,
        )

    def _start_agent_linked_delta_refresh_from_context(self, agent: Agent) -> None:
        context: AgentDetailRenderContext | None = getattr(
            self, "_agent_detail_render_context", None
        )
        if context is None or context.attempt_pinned_number is not None:
            return
        if not self._should_refresh_linked_delta_groups(agent):  # type: ignore[attr-defined]
            return

        self.start_agent_linked_delta_refresh(
            agent,
            generation=context.generation,
            attempt_view_mode=context.attempt_view_mode,
            attempt_pinned_number=context.attempt_pinned_number,
            is_current=context.is_current,
        )

    def _start_agent_detail_header_enrichment_from_context(self, agent: Agent) -> None:
        context: AgentDetailRenderContext | None = getattr(
            self, "_agent_detail_render_context", None
        )
        if context is None or context.attempt_pinned_number is not None:
            return
        stale_lanes = self._should_refresh_detail_header_summary(  # type: ignore[attr-defined]
            agent
        )
        if not stale_lanes:
            return

        self.start_agent_detail_header_enrichment(
            agent,
            lanes=stale_lanes,
            generation=context.generation,
            attempt_view_mode=context.attempt_view_mode,
            attempt_pinned_number=context.attempt_pinned_number,
            is_current=context.is_current,
        )

    def start_agent_detail_header_enrichment(
        self,
        agent: Agent,
        *,
        lanes: frozenset[DetailContextLane] = ALL_DETAIL_CONTEXT_LANES,
        generation: int,
        attempt_view_mode: str,
        attempt_pinned_number: int | None,
        is_current: Callable[[tuple[Any, ...], int, str, int | None], bool],
    ) -> None:
        """Build expensive detail-header metadata in a worker thread.

        ``lanes`` is resolved cheapest-first and published to the main
        thread batch by batch as it lands (bead sase-l6.4); see
        ``_build_detail_header_summary`` in ``_agent_display_async.py``.
        """
        request = DetailHeaderEnrichmentRequest(
            agent=agent,
            agent_identity=agent.identity,
            lanes=lanes,
            generation=generation,
            attempt_view_mode=attempt_view_mode,
            attempt_pinned_number=attempt_pinned_number,
            is_current=is_current,
        )

        service = _lazy_header_enrichment_service(self)
        if service is not None:
            self._agent_detail_header_request = request  # type: ignore[attr-defined]
            service.submit(self, request)
            return

        # Mixin-only users (including focused unit-test panels) retain the
        # Textual worker adapter. A mounted SASE app always uses its bounded,
        # app-owned executor above.
        run_worker = getattr(self, "run_worker", None)
        if not callable(run_worker):
            return

        current_worker = getattr(self, "_agent_detail_header_worker", None)
        if current_worker is not None and getattr(current_worker, "is_running", False):
            current_request: DetailHeaderEnrichmentRequest | None = getattr(
                self,
                "_agent_detail_header_request",
                None,
            )
            if (
                current_request is not None
                and current_request.agent_identity == request.agent_identity
                and current_request.attempt_view_mode == request.attempt_view_mode
                and current_request.attempt_pinned_number
                == request.attempt_pinned_number
            ):
                self._agent_detail_header_request = request  # type: ignore[attr-defined]
                return
            current_worker.cancel()

        self._agent_detail_header_request = request  # type: ignore[attr-defined]
        self._agent_detail_header_worker = run_worker(  # type: ignore[attr-defined]
            _weak_agent_worker(
                agent,
                lambda current: self._build_detail_header_summary(  # type: ignore[attr-defined,no-any-return]
                    current, lanes=lanes
                ),
            ),
            thread=True,
        )
        # Warm the dual Fast/Slow executors off the event loop so the next
        # selection can use them without a keypress-time import.
        _warm_header_worker_off_thread()

    def _cancel_agent_detail_header_worker_for_selection_change(
        self,
        agent: Agent | None,
    ) -> None:
        service = _lazy_header_enrichment_service(self)
        if service is not None:
            service.cancel(
                self,
                keep_identity=agent.identity if agent is not None else None,
            )
            return
        current_worker = getattr(self, "_agent_detail_header_worker", None)
        if current_worker is None or not getattr(current_worker, "is_running", False):
            return
        current_request: DetailHeaderEnrichmentRequest | None = getattr(
            self,
            "_agent_detail_header_request",
            None,
        )
        if (
            agent is None
            or current_request is None
            or current_request.agent_identity != agent.identity
        ):
            current_worker.cancel()

    def _publish_detail_header_summary(
        self,
        request: DetailHeaderEnrichmentRequest,
        partial: DetailHeaderSummary,
    ) -> None:
        """Cache a completed lane batch and repaint only its still-current row."""
        content_changed = cache_detail_header_summary(self, request.agent, partial)
        if not request.is_current(
            request.agent_identity,
            request.generation,
            request.attempt_view_mode,
            request.attempt_pinned_number,
        ):
            return
        post_message = getattr(self, "post_message", None)
        if callable(post_message):
            post_message(
                AgentDetailHeaderEnriched(
                    request.agent_identity,
                    fast_lane=_summary_is_fast_lane(partial),
                    content_changed=content_changed,
                )
            )

    def _finish_detail_header_summary(
        self,
        request: DetailHeaderEnrichmentRequest,
        summary: object,
        error: BaseException | None,
    ) -> None:
        """Cache completed work even after selection moves, then revalidate paint."""
        if error is not None:
            log.warning(
                "detail-header enrichment failed for %r",
                request.agent_identity,
                exc_info=error,
            )
            return
        if not isinstance(summary, DetailHeaderSummary):
            return
        content_changed = cache_detail_header_summary(self, request.agent, summary)
        if not request.is_current(
            request.agent_identity,
            request.generation,
            request.attempt_view_mode,
            request.attempt_pinned_number,
        ):
            return
        post_message = getattr(self, "post_message", None)
        if callable(post_message):
            post_message(
                AgentDetailHeaderEnriched(
                    request.agent_identity,
                    fast_lane=_summary_is_fast_lane(summary),
                    content_changed=content_changed,
                )
            )
        else:
            self._update_display_impl(request.agent)  # type: ignore[attr-defined]
        configure_slow_tick = getattr(self, "_configure_slow_tool_render_tick", None)
        if callable(configure_slow_tick):
            configure_slow_tick(request.agent)

    def start_agent_linked_delta_refresh(
        self,
        agent: Agent,
        *,
        generation: int,
        attempt_view_mode: str,
        attempt_pinned_number: int | None,
        is_current: Callable[[tuple[Any, ...], int, str, int | None], bool],
    ) -> None:
        """Refresh linked-repo deltas in a worker thread."""
        run_worker = getattr(self, "run_worker", None)
        if not callable(run_worker):
            return

        request = LinkedDeltaResolveRequest(
            agent=agent,
            agent_identity=agent.identity,
            generation=generation,
            attempt_view_mode=attempt_view_mode,
            attempt_pinned_number=attempt_pinned_number,
            is_current=is_current,
        )

        current_worker = getattr(self, "_agent_linked_delta_worker", None)
        if current_worker is not None and getattr(current_worker, "is_running", False):
            current_request: LinkedDeltaResolveRequest | None = getattr(
                self,
                "_agent_linked_delta_request",
                None,
            )
            if (
                current_request is not None
                and current_request.agent_identity == request.agent_identity
                and current_request.attempt_view_mode == request.attempt_view_mode
                and current_request.attempt_pinned_number
                == request.attempt_pinned_number
            ):
                self._agent_linked_delta_request = request  # type: ignore[attr-defined]
                return
            current_worker.cancel()

        self._agent_linked_delta_request = request  # type: ignore[attr-defined]
        self._agent_linked_delta_worker = run_worker(  # type: ignore[attr-defined]
            _weak_agent_worker(
                agent,
                lambda current: self._compute_linked_delta_groups(current),  # type: ignore[attr-defined]
            ),
            thread=True,
        )

    def _cancel_agent_linked_delta_worker_for_selection_change(
        self,
        agent: Agent,
    ) -> None:
        current_worker = getattr(self, "_agent_linked_delta_worker", None)
        if current_worker is None or not getattr(current_worker, "is_running", False):
            return
        current_request: LinkedDeltaResolveRequest | None = getattr(
            self,
            "_agent_linked_delta_request",
            None,
        )
        if current_request is None or current_request.agent_identity != agent.identity:
            current_worker.cancel()

    def start_agent_bead_display_resolve(
        self,
        agent: Agent,
        *,
        generation: int,
        attempt_view_mode: str,
        attempt_pinned_number: int | None,
        is_current: Callable[[tuple[Any, ...], int, str, int | None], bool],
    ) -> None:
        """Resolve a bead description in a worker thread and re-render on success."""
        run_worker = getattr(self, "run_worker", None)
        if not callable(run_worker):
            return

        request = BeadDisplayResolveRequest(
            agent=agent,
            agent_identity=agent.identity,
            generation=generation,
            attempt_view_mode=attempt_view_mode,
            attempt_pinned_number=attempt_pinned_number,
            is_current=is_current,
        )

        current_worker = getattr(self, "_agent_bead_display_worker", None)
        if current_worker is not None and getattr(current_worker, "is_running", False):
            current_request: BeadDisplayResolveRequest | None = getattr(
                self, "_agent_bead_display_request", None
            )
            if (
                current_request is not None
                and current_request.agent_identity == request.agent_identity
                and current_request.attempt_view_mode == request.attempt_view_mode
                and current_request.attempt_pinned_number
                == request.attempt_pinned_number
            ):
                self._agent_bead_display_request = request  # type: ignore[attr-defined]
                return
            current_worker.cancel()

        self._agent_bead_display_request = request  # type: ignore[attr-defined]
        self._agent_bead_display_worker = run_worker(  # type: ignore[attr-defined]
            _weak_agent_worker(
                agent,
                lambda current: self._resolve_bead_display(current),  # type: ignore[attr-defined]
            ),
            thread=True,
        )

    def _cancel_agent_bead_display_worker_for_selection_change(
        self, agent: Agent
    ) -> None:
        current_worker = getattr(self, "_agent_bead_display_worker", None)
        if current_worker is None or not getattr(current_worker, "is_running", False):
            return
        current_request: BeadDisplayResolveRequest | None = getattr(
            self, "_agent_bead_display_request", None
        )
        if current_request is None or current_request.agent_identity != agent.identity:
            current_worker.cancel()

    def _publish_partial_detail_header_summary(
        self,
        agent: Agent,
        partial: DetailHeaderSummary,
    ) -> None:
        """Merge one streamed batch into the cache and repaint if still current.

        Called on the main thread via ``call_from_thread`` from inside the
        still-running enrichment worker (bead sase-l6.4), so lanes render
        as they land instead of all waiting for the slowest one. Re-reads
        the request pointer rather than closing over it, matching
        ``_apply_agent_detail_header_enrichment_result`` below, so a
        selection change that replaces the request mid-run is honored on
        every batch rather than only the final one.
        """
        content_changed = cache_detail_header_summary(self, agent, partial)

        request: DetailHeaderEnrichmentRequest | None = getattr(
            self, "_agent_detail_header_request", None
        )
        if request is None or request.agent_identity != agent.identity:
            return
        if not request.is_current(
            request.agent_identity,
            request.generation,
            request.attempt_view_mode,
            request.attempt_pinned_number,
        ):
            return

        post_message = getattr(self, "post_message", None)
        if callable(post_message):
            post_message(
                AgentDetailHeaderEnriched(
                    agent.identity,
                    fast_lane=_summary_is_fast_lane(partial),
                    content_changed=content_changed,
                )
            )

    def _apply_agent_detail_header_enrichment_result(
        self, worker: Worker[Any], state: WorkerState
    ) -> None:
        current_worker = getattr(self, "_agent_detail_header_worker", None)
        if worker != current_worker:
            return

        if state in (WorkerState.SUCCESS, WorkerState.ERROR, WorkerState.CANCELLED):
            self._agent_detail_header_worker = None  # type: ignore[attr-defined]

        if state != WorkerState.SUCCESS:
            return

        request: DetailHeaderEnrichmentRequest | None = getattr(
            self,
            "_agent_detail_header_request",
            None,
        )
        if request is None:
            return
        self._finish_detail_header_summary(request, cast(Any, worker.result), None)

    def _apply_agent_linked_delta_worker_result(
        self, worker: Worker[Any], state: WorkerState
    ) -> None:
        current_worker = getattr(self, "_agent_linked_delta_worker", None)
        if worker != current_worker:
            return

        if state in (WorkerState.SUCCESS, WorkerState.ERROR, WorkerState.CANCELLED):
            self._agent_linked_delta_worker = None  # type: ignore[attr-defined]

        if state != WorkerState.SUCCESS:
            return

        request: LinkedDeltaResolveRequest | None = getattr(
            self,
            "_agent_linked_delta_request",
            None,
        )
        if request is None:
            return
        if not request.is_current(
            request.agent_identity,
            request.generation,
            request.attempt_view_mode,
            request.attempt_pinned_number,
        ):
            return

        self._update_display_impl(request.agent)  # type: ignore[attr-defined]
        self.post_message(LinkedDeltasRefreshed(request.agent_identity))  # type: ignore[attr-defined]

    def _apply_agent_bead_display_worker_result(
        self, worker: Worker[Any], state: WorkerState
    ) -> None:
        current_worker = getattr(self, "_agent_bead_display_worker", None)
        if worker != current_worker:
            return

        if state in (WorkerState.SUCCESS, WorkerState.ERROR, WorkerState.CANCELLED):
            self._agent_bead_display_worker = None  # type: ignore[attr-defined]

        if state != WorkerState.SUCCESS:
            return

        request: BeadDisplayResolveRequest | None = getattr(
            self, "_agent_bead_display_request", None
        )
        if request is None:
            return
        if not request.is_current(
            request.agent_identity,
            request.generation,
            request.attempt_view_mode,
            request.attempt_pinned_number,
        ):
            return

        summary = get_cached_detail_header_summary(self, request.agent)
        if summary is not None:
            cached_display = cached_bead_display(request.agent)
            bead_display = cached_display if isinstance(cached_display, str) else None
            if summary.bead_display != bead_display:
                cache_detail_header_summary(
                    self,
                    request.agent,
                    replace(summary, bead_display=bead_display),
                )

        self._update_display_impl(request.agent)  # type: ignore[attr-defined]
