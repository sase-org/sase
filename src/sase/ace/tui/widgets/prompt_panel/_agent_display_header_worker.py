"""App-owned, dual single-flight worker for selected-agent header enrichment."""

from __future__ import annotations

from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import dataclass, field
from threading import Event, RLock
from time import monotonic
from typing import TYPE_CHECKING, Any, cast
import weakref

from ._agent_display_header_summary_cache import (
    FAST_DETAIL_CONTEXT_LANES as FAST_DETAIL_CONTEXT_LANES,
    SLOW_DETAIL_CONTEXT_LANES as SLOW_DETAIL_CONTEXT_LANES,
)

if TYPE_CHECKING:
    from ._agent_display_async_types import DetailHeaderEnrichmentRequest
    from ._agent_display_state import DetailHeaderSummary

_HEADER_ENRICHMENT_DRAIN_TIMEOUT_SECONDS = 2.0

_HEADER_ENRICHMENT_SERVICE_CACHE: dict[
    int, weakref.ref[_AgentDetailHeaderEnrichmentService]
] = {}
_HEADER_ENRICHMENT_SERVICE_CACHE_LOCK = RLock()


@dataclass
class _HeaderEnrichmentJob:
    panel: object
    request: DetailHeaderEnrichmentRequest
    lanes: frozenset[Any]
    slot: str
    plan_key: tuple[object, ...] | None = None
    questions_key: tuple[tuple[str, str | None], ...] | None = None
    cancelled: Event = field(default_factory=Event)
    suppress_display: Event = field(default_factory=Event)


@dataclass
class _EnrichmentSlot:
    """One independent single-flight lane for fast or slow enrichment."""

    name: str
    thread_name: str
    executor: ThreadPoolExecutor | None = None
    active: _HeaderEnrichmentJob | None = None
    pending: _HeaderEnrichmentJob | None = None
    future: Future[object] | None = None


def _remember_live_service(service: _AgentDetailHeaderEnrichmentService) -> None:
    _live_services()
    ident = id(service)

    def _drop(
        _ref: weakref.ref[_AgentDetailHeaderEnrichmentService],
        *,
        key: int = ident,
    ) -> None:
        with _HEADER_ENRICHMENT_SERVICE_CACHE_LOCK:
            _HEADER_ENRICHMENT_SERVICE_CACHE.pop(key, None)

    with _HEADER_ENRICHMENT_SERVICE_CACHE_LOCK:
        _HEADER_ENRICHMENT_SERVICE_CACHE[ident] = weakref.ref(service, _drop)


def _forget_live_service(service: _AgentDetailHeaderEnrichmentService) -> None:
    with _HEADER_ENRICHMENT_SERVICE_CACHE_LOCK:
        _HEADER_ENRICHMENT_SERVICE_CACHE.pop(id(service), None)


def _live_services() -> list[_AgentDetailHeaderEnrichmentService]:
    with _HEADER_ENRICHMENT_SERVICE_CACHE_LOCK:
        live: list[_AgentDetailHeaderEnrichmentService] = []
        stale: list[int] = []
        for ident, ref in _HEADER_ENRICHMENT_SERVICE_CACHE.items():
            service = ref()
            if service is None:
                stale.append(ident)
                continue
            live.append(service)
        for ident in stale:
            _HEADER_ENRICHMENT_SERVICE_CACHE.pop(ident, None)
        return live


def _semantic_keys(
    agent: Any,
) -> tuple[tuple[object, ...] | None, tuple[tuple[str, str | None], ...] | None]:
    """Return invalidation keys identifying the enrichment's semantic subject.

    Two requests match when they render the same panel for the same agent
    identity with equal plan and question keys, the same attempt view, and
    subset lane coverage -- never by Python object identity, so fresh
    ``Agent`` instances for an unchanged row do not self-cancel.
    """
    try:
        from ...models.agent_associated_plan import associated_plan_cache_key

        plan_key: tuple[object, ...] | None = associated_plan_cache_key(agent)
    except Exception:
        plan_key = None
    try:
        from ...models.agent_question_rounds import questions_cache_key

        questions_key: tuple[tuple[str, str | None], ...] | None = questions_cache_key(
            agent
        )
    except Exception:
        questions_key = None
    return plan_key, questions_key


class _AgentDetailHeaderEnrichmentService:
    """Run at most one fast and one slow header compute, each latest-wins.

    The Fast-Lane slot (Batch 1 lanes, ~0 ms even cold) never waits behind
    the Slow-Lane slot (Batch 2/3 lanes parsing multi-MB stores). Each slot
    is an independent single-flight lane: at most one active compute plus
    one retained pending request, with semantic deduplication so narrower or
    equal re-requests for the same subject collapse instead of cancelling.

    The service is created lazily on the Textual app. A cancelled
    synchronous lane is allowed to finish, but the worker checks its
    cancellation event between lanes and never starts another compute until
    that lane exits.

    ``shutdown`` is nonblocking and keeps the in-flight futures so a later
    ``drain`` can wait for the resolvers to exit. Production unmount uses
    shutdown only; tests drain before invalidating config.
    """

    def __init__(self, app: object) -> None:
        self._app = app
        self._lock = RLock()
        self._fast = _EnrichmentSlot("fast", "sase-detail-header-fast")
        self._slow = _EnrichmentSlot("slow", "sase-detail-header-slow")
        self._closed = False
        self._draining = False
        _remember_live_service(self)

    @property
    def is_running(self) -> bool:
        """Match Textual worker state for the app's finite-work observers."""
        return any(
            slot.active is not None or slot.pending is not None
            for slot in (self._fast, self._slow)
        )

    def _slot_for(self, job: _HeaderEnrichmentJob) -> _EnrichmentSlot:
        return self._fast if job.slot == "fast" else self._slow

    def submit(self, panel: object, request: DetailHeaderEnrichmentRequest) -> None:
        with self._lock:
            if self._closed or self._draining:
                return
        requested = frozenset(request.lanes)
        fast_lanes = frozenset(requested & set(FAST_DETAIL_CONTEXT_LANES))
        slow_lanes = frozenset(requested - set(FAST_DETAIL_CONTEXT_LANES))
        if fast_lanes:
            self._submit_to_slot(self._fast, panel, request, fast_lanes)
        if slow_lanes:
            self._submit_to_slot(self._slow, panel, request, slow_lanes)

    def _submit_to_slot(
        self,
        slot: _EnrichmentSlot,
        panel: object,
        request: DetailHeaderEnrichmentRequest,
        slot_lanes: frozenset[Any],
    ) -> None:
        plan_key, questions_key = _semantic_keys(request.agent)
        with self._lock:
            if self._closed or self._draining:
                return
            active = slot.active
            if active is not None and self._matches(
                active, panel, request, plan_key, questions_key
            ):
                if slot_lanes <= active.lanes:
                    active.request = request
                    return

            pending = slot.pending
            if pending is not None and self._matches(
                pending, panel, request, plan_key, questions_key
            ):
                pending.lanes = frozenset(pending.lanes | slot_lanes)
                pending.request = request
                return

            job = _HeaderEnrichmentJob(
                panel,
                request,
                slot_lanes,
                slot.name,
                plan_key=plan_key,
                questions_key=questions_key,
            )
            if slot.active is None:
                self._start(slot, job)
                return

            # Textual cancellation cannot stop Python code already running in a
            # thread. Signal it cooperatively, then replace the sole waiting slot.
            slot.active.cancelled.set()
            slot.pending = job

    @staticmethod
    def _matches(
        job: _HeaderEnrichmentJob,
        panel: object,
        request: DetailHeaderEnrichmentRequest,
        plan_key: tuple[object, ...] | None,
        questions_key: tuple[tuple[str, str | None], ...] | None,
    ) -> bool:
        """Return whether *job* already covers *request*'s semantic subject."""
        return (
            not job.cancelled.is_set()
            and job.panel is panel
            and job.request.agent_identity == request.agent_identity
            and job.plan_key == plan_key
            and job.questions_key == questions_key
            and job.request.attempt_view_mode == request.attempt_view_mode
            and job.request.attempt_pinned_number == request.attempt_pinned_number
        )

    def cancel(self, panel: object, *, keep_identity: tuple[Any, ...] | None) -> None:
        with self._lock:
            for slot in (self._fast, self._slow):
                active = slot.active
                if active is not None and active.panel is panel:
                    if (
                        keep_identity is None
                        or active.request.agent_identity != keep_identity
                    ):
                        active.cancelled.set()
                        if keep_identity is None:
                            active.suppress_display.set()
                pending = slot.pending
                if pending is not None and pending.panel is panel:
                    if (
                        keep_identity is None
                        or pending.request.agent_identity != keep_identity
                    ):
                        slot.pending = None

    def shutdown(self) -> None:
        """Stop accepting work, discard pending selections, and detach the pools.

        Already-running computes keep their futures so ``drain`` can wait.
        The method is idempotent and never joins the resolvers; the Textual
        event loop must not block on worker completion.
        """
        executors: list[ThreadPoolExecutor] = []
        with self._lock:
            if self._closed:
                return
            self._closed = True
            for slot in (self._fast, self._slow):
                slot.pending = None
                active = slot.active
                if active is not None:
                    active.cancelled.set()
                    active.suppress_display.set()
                slot.active = None
                if slot.executor is not None:
                    executors.append(slot.executor)
                    slot.executor = None
        # Shutdown outside the lock: pool shutdown joins nothing (wait=False)
        # but must not serialize with in-flight `_finish_on_ui` callbacks.
        for executor in executors:
            executor.shutdown(wait=False, cancel_futures=True)

    def drain(
        self, *, timeout: float = _HEADER_ENRICHMENT_DRAIN_TIMEOUT_SECONDS
    ) -> None:
        """Wait for in-flight computes to exit without permanently closing.

        Drops pending work and suppresses late UI publication. A timeout
        keeps the live futures registered and raises rather than pretending
        the resolvers finished. Shared apps can submit again after a
        successful drain; a closed service stays closed.
        """
        deadline = monotonic() + timeout
        with self._lock:
            self._draining = True
            actives: list[_HeaderEnrichmentJob] = []
            futures: list[Future[object]] = []
            for slot in (self._fast, self._slow):
                slot.pending = None
                active = slot.active
                if active is not None:
                    active.cancelled.set()
                    active.suppress_display.set()
                    actives.append(active)
                if slot.future is not None:
                    futures.append(slot.future)
        closed = False
        in_flight = bool(futures)
        try:
            for future in futures:
                remaining = max(0.0, deadline - monotonic())
                try:
                    future.result(timeout=remaining)
                except TimeoutError:
                    raise RuntimeError(
                        "sase-agent-detail-header worker did not exit "
                        f"within {timeout}s; leaving the live future registered"
                    ) from None
                except Exception:
                    pass
            with self._lock:
                for slot in (self._fast, self._slow):
                    if slot.future in futures:
                        slot.future = None
                    if not self._closed:
                        slot.active = None
                closed = self._closed
                in_flight = any(
                    slot.future is not None for slot in (self._fast, self._slow)
                )
        finally:
            with self._lock:
                self._draining = False
        if closed and not in_flight:
            _forget_live_service(self)

    def _start(self, slot: _EnrichmentSlot, job: _HeaderEnrichmentJob) -> None:
        with self._lock:
            if self._closed or self._draining:
                return
            slot.active = job
            if slot.executor is None:
                slot.executor = ThreadPoolExecutor(
                    max_workers=1,
                    thread_name_prefix=slot.thread_name,
                )
            try:
                slot.future = slot.executor.submit(self._compute, job)
            except RuntimeError:
                slot.active = None
                slot.future = None

    def _compute(self, job: _HeaderEnrichmentJob) -> object:
        try:
            build = cast(Any, job.panel)._build_detail_header_summary

            def publish(summary: DetailHeaderSummary) -> None:
                self._call_from_worker(self._publish_on_ui, job, summary)

            summary = build(
                job.request.agent,
                lanes=job.lanes,
                should_continue=lambda: not job.cancelled.is_set(),
                publish=publish,
            )
            error: BaseException | None = None
        except BaseException as exc:  # noqa: BLE001 - reported on the UI thread
            summary = None
            error = exc
        self._call_from_worker(self._finish_on_ui, job, summary, error)
        return summary

    def _call_from_worker(self, callback: Any, *args: object) -> None:
        try:
            loop = getattr(self._app, "_loop", None)
            if loop is not None and not loop.is_running():
                return
            # Void UI callbacks must not block the worker. Drain can join the
            # future while the message loop is stopped or is itself waiting
            # for that join; ``call_from_thread`` would deadlock there.
            call_later = getattr(self._app, "call_later", None)
            if callable(call_later):
                call_later(callback, *args)
                return
            call_from_thread = getattr(self._app, "call_from_thread", None)
            if not callable(call_from_thread):
                return
            call_from_thread(callback, *args)
        except Exception:
            # App teardown may close the message loop before a synchronous
            # resolver finishes. It must not try to paint a dead widget.
            return

    def _publish_on_ui(
        self, job: _HeaderEnrichmentJob, summary: DetailHeaderSummary
    ) -> None:
        slot = self._slot_for(job)
        with self._lock:
            if self._closed or self._draining or slot.active is not job:
                return
            if job.suppress_display.is_set():
                return
        publish = getattr(job.panel, "_publish_detail_header_summary", None)
        if callable(publish):
            publish(job.request, summary)

    def _finish_on_ui(
        self,
        job: _HeaderEnrichmentJob,
        summary: object,
        error: BaseException | None,
    ) -> None:
        slot = self._slot_for(job)
        with self._lock:
            if slot.active is not job:
                return
            should_finish = (
                not self._closed
                and not self._draining
                and not job.suppress_display.is_set()
            )
            slot.active = None
            pending = None if (self._closed or self._draining) else slot.pending
            if pending is not None:
                slot.pending = None
        if should_finish:
            finish = getattr(job.panel, "_finish_detail_header_summary", None)
            if callable(finish):
                finish(job.request, summary, error)
        if pending is not None:
            pending = self._refresh_pending(slot, pending)
            if pending is not None:
                self._start(slot, pending)

    def _refresh_pending(
        self, slot: _EnrichmentSlot, pending: _HeaderEnrichmentJob
    ) -> _HeaderEnrichmentJob | None:
        """Drop a pending job whose lanes all turned fresh while queued."""
        refresh = getattr(pending.panel, "_should_refresh_detail_header_summary", None)
        if not callable(refresh):
            return pending
        try:
            stale = refresh(pending.request.agent)
        except Exception:
            return pending
        if stale is None:
            return pending
        keep = frozenset(lane for lane in pending.lanes if lane in set(stale))
        if not keep:
            return None
        pending.lanes = keep
        return pending


def app_header_enrichment_service(
    widget: object,
) -> _AgentDetailHeaderEnrichmentService | None:
    """Get the lazy app-owned service, or ``None`` for mixin-only test doubles."""
    try:
        app = widget.app  # type: ignore[attr-defined]
    except Exception:
        return None
    try:
        from textual.app import App

        if not isinstance(app, App):
            return None
    except Exception:
        return None
    service = getattr(app, "_agent_detail_header_enrichment_service", None)
    if isinstance(service, _AgentDetailHeaderEnrichmentService) and not service._closed:
        return service
    if (
        isinstance(service, _AgentDetailHeaderEnrichmentService)
        and service._closed
        and not getattr(app, "is_running", False)
    ):
        return None
    service = _AgentDetailHeaderEnrichmentService(app)
    app._agent_detail_header_enrichment_service = service  # type: ignore[attr-defined]
    return service


def shutdown_app_header_enrichment_service(app: object) -> None:
    """Shut down the app's worker if it was created."""
    service = getattr(app, "_agent_detail_header_enrichment_service", None)
    if service is not None:
        service.shutdown()


__all__ = [
    "FAST_DETAIL_CONTEXT_LANES",
    "SLOW_DETAIL_CONTEXT_LANES",
    "app_header_enrichment_service",
    "shutdown_app_header_enrichment_service",
]
