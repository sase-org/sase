"""Phase 1 (fast-enrichment): zero-I/O first paint and Fast/Slow isolation."""

from __future__ import annotations

from collections import deque
from collections.abc import Callable
from threading import Event, Lock
from time import monotonic
from typing import Any

import pytest

from sase.ace.tui.models._agent_associated_plan_cache import (
    clear_agent_plan_enrichment_peek_cache,
    peek_cached_agent_plan_enrichment,
    store_agent_plan_enrichment_peek,
)
from sase.ace.tui.models._agent_associated_plan_types import (
    AgentPlanEnrichment,
    BeadSummary,
    PlanDecisionSheetSnapshot,
)
from sase.ace.tui.models.agent import AgentType
from sase.ace.tui.models.agent_associated_plan import (
    associated_plan_cache_key,
    resolve_agent_plan_enrichment,
    select_session_plan_target,
)
from sase.ace.tui.widgets.prompt_panel._agent_display_async_types import (
    DetailHeaderEnrichmentRequest,
)
from sase.ace.tui.widgets.prompt_panel._agent_display_header_summary_cache import (
    FAST_DETAIL_CONTEXT_LANES,
    SLOW_DETAIL_CONTEXT_LANES,
    cache_detail_header_summary,
    immediate_detail_header_summary,
    paint_detail_header_summary,
    should_refresh_detail_header_summary,
)
from sase.ace.tui.widgets.prompt_panel._agent_display_header_worker import (
    _AgentDetailHeaderEnrichmentService,
)
from sase.ace.tui.widgets.prompt_panel._agent_display_state import DetailHeaderSummary
from sase.ace.tui.widgets.prompt_panel_messages import AgentDetailHeaderEnriched
from tests._sync_io_guard import forbid_sync_file_io
from tests.ace.tui.widgets._agent_display_helpers import make_agent


@pytest.fixture(autouse=True)
def _clear_peek_caches():
    clear_agent_plan_enrichment_peek_cache()
    yield
    clear_agent_plan_enrichment_peek_cache()


def _bead_summary() -> BeadSummary:
    return BeadSummary(
        id="sase-9.1",
        phase_title="Phase title",
        description="Phase description",
        actual_plan_path="/tmp/plan.md",
        display_plan_path="plan.md",
        plan_exists=True,
        plan_readable=True,
        epic_title="Epic",
        size=None,
    )


class _CacheWidget:
    """Attribute-bag stand-in for the prompt panel's widget cache."""


def _enrichment(**overrides: Any) -> AgentPlanEnrichment:
    defaults: dict[str, Any] = {
        "role": "ordinary",
        "phase_bead": None,
        "associated_plan": None,
        "resolved_plan_paths": (),
    }
    defaults.update(overrides)
    return AgentPlanEnrichment(**defaults)  # type: ignore[arg-type]


def test_peek_roundtrip_without_plan_fields() -> None:
    agent = make_agent(raw_suffix="peek-roundtrip", status="RUNNING")
    assert peek_cached_agent_plan_enrichment(agent) is None
    enrichment = _enrichment()
    store_agent_plan_enrichment_peek(agent, enrichment)
    assert peek_cached_agent_plan_enrichment(agent) is enrichment


def test_immediate_summary_peek_hit_is_zero_io() -> None:
    agent = make_agent(raw_suffix="peek-hit", status="RUNNING")
    store_agent_plan_enrichment_peek(agent, _enrichment(phase_bead=_bead_summary()))
    widget = _CacheWidget()
    with forbid_sync_file_io(
        "os.stat",
        "pathlib.Path.stat",
        "pathlib.Path.open",
        "builtins.open",
        reason="immediate first paint performs zero I/O on a peek hit",
    ):
        summary = immediate_detail_header_summary(widget, agent)
    assert "plan-bead" in summary.ready_lanes
    assert summary.phase_bead is not None


def test_immediate_summary_empty_peek_hit_stays_pending() -> None:
    agent = make_agent(raw_suffix="empty-peek-hit", status="RUNNING")
    store_agent_plan_enrichment_peek(agent, _enrichment())
    widget = _CacheWidget()
    with forbid_sync_file_io(
        "os.stat",
        "pathlib.Path.stat",
        "pathlib.Path.open",
        "builtins.open",
        reason="immediate first paint performs zero I/O on an empty peek hit",
    ):
        summary = immediate_detail_header_summary(widget, agent)
    # A peek hit with neither plan nor bead carries no first-paint content:
    # the lane stays pending so cold rows keep identical digests.
    assert "plan-bead" not in summary.ready_lanes


def test_immediate_summary_cold_miss_keeps_plan_bead_pending() -> None:
    agent = make_agent(raw_suffix="peek-miss", status="RUNNING")
    widget = _CacheWidget()
    with forbid_sync_file_io(
        "os.stat",
        "pathlib.Path.stat",
        "pathlib.Path.open",
        "builtins.open",
        reason="immediate first paint performs zero I/O on a cold miss",
    ):
        summary = immediate_detail_header_summary(widget, agent)
    assert "plan-bead" not in summary.ready_lanes


def test_paint_summary_named_proc_skips_pending_lanes() -> None:
    # Named procs never start header enrichment, so a synthesized immediate
    # summary would pin every SASE CONTEXT lane on "resolving…" forever.
    proc = make_agent(raw_suffix="named-proc", agent_type=AgentType.NAMED_PROC)
    widget = _CacheWidget()
    assert paint_detail_header_summary(widget, proc) is None

    agent = make_agent(raw_suffix="paint-agent", status="RUNNING")
    summary = paint_detail_header_summary(widget, agent)
    assert summary is not None
    assert "artifacts" in summary.ready_lanes


def test_resolve_warms_peek_under_container_key() -> None:
    agent = make_agent(raw_suffix="resolve-warms-peek", status="RUNNING")
    assert peek_cached_agent_plan_enrichment(agent) is None
    resolve_agent_plan_enrichment(agent)
    assert peek_cached_agent_plan_enrichment(agent) is not None


def test_select_session_plan_target_ignores_non_container() -> None:
    agent = make_agent(raw_suffix="ordinary-row", status="RUNNING")
    assert select_session_plan_target(agent) is agent


def _plan_member(raw_suffix: str, plan_ref: str, status: str = "RUNNING") -> Any:
    return make_agent(
        raw_suffix=raw_suffix,
        status=status,
        parent_timestamp="2024-01-02T00:00:00",
        role_suffix="--code",
        sdd_plan_path=plan_ref,
    )


def test_select_session_plan_target_prefers_newest_plan_member() -> None:
    old_member = _plan_member("old-turn", "plan:old", status="DONE")
    new_member = _plan_member("new-turn", "plan:new")
    container = make_agent(
        raw_suffix="session-root",
        status="RUNNING",
        agent_session_role="root",
        followup_agents=[old_member, new_member],
    )
    assert container.is_agent_session_container_row
    assert select_session_plan_target(container) is new_member


def test_select_session_plan_target_skips_parent_epic_reference() -> None:
    borrower = _plan_member("borrower-turn", "plan:parent-epic")
    container = make_agent(
        raw_suffix="phase-worker",
        status="RUNNING",
        agent_session_role="root",
        phase_bead_id="sase-1.2",
        epic_plan_ref="plan:parent-epic",
        followup_agents=[borrower],
    )
    assert container.is_agent_session_container_row
    assert select_session_plan_target(container) is container


def test_container_resolve_returns_member_enrichment_and_warms_peek() -> None:
    member = _plan_member("member-turn", "plan:member")
    container = make_agent(
        raw_suffix="session-root",
        status="RUNNING",
        agent_session_role="root",
        followup_agents=[member],
    )
    enrichment = resolve_agent_plan_enrichment(container)
    assert isinstance(enrichment, AgentPlanEnrichment)
    assert peek_cached_agent_plan_enrichment(container) is enrichment


def test_container_cache_key_folds_member_plan_fields() -> None:
    member = _plan_member("member-turn", "plan:member")
    container = make_agent(
        raw_suffix="session-root",
        status="RUNNING",
        agent_session_role="root",
        followup_agents=[member],
    )
    container_key = associated_plan_cache_key(container)
    member_key = associated_plan_cache_key(member)
    assert container_key[:6] == member_key[:6]
    assert "plan:member" in container_key


def test_per_lane_ttl_keeps_plan_bead_fresh_across_slow_tools_merge(
    monkeypatch,
) -> None:
    import time as time_module

    agent = make_agent(raw_suffix="per-lane-ttl", status="RUNNING")
    widget = _CacheWidget()
    now = [1000.0]
    monkeypatch.setattr(time_module, "monotonic", lambda: now[0])
    cache_detail_header_summary(
        widget,
        agent,
        DetailHeaderSummary(ready_lanes=frozenset({"plan-bead", "slow-tools"})),
    )
    # 6 s later the 5 s slow-tools lane is stale but the 30 s plan-bead lane
    # must stay fresh, and re-merging slow-tools must not reset its clock.
    now[0] += 6.0
    stale = should_refresh_detail_header_summary(widget, agent)
    assert "slow-tools" in stale
    assert "plan-bead" not in stale
    changed = cache_detail_header_summary(
        widget, agent, DetailHeaderSummary(ready_lanes=frozenset({"slow-tools"}))
    )
    # Identical content re-merges without a content change, and the merge
    # stamps only the slow-tools lane it resolved.
    assert changed is False
    now[0] += 6.0
    stale = should_refresh_detail_header_summary(widget, agent)
    assert "slow-tools" in stale
    assert "plan-bead" not in stale
    # 30 s after the plan-bead resolution its own TTL finally expires.
    now[0] += 20.0
    stale = should_refresh_detail_header_summary(widget, agent)
    assert "plan-bead" in stale


def test_identical_remerge_reports_no_content_change() -> None:
    agent = make_agent(raw_suffix="no-change-merge", status="RUNNING")
    widget = _CacheWidget()
    summary = DetailHeaderSummary(ready_lanes=frozenset({"plan-bead"}))
    assert cache_detail_header_summary(widget, agent, summary) is True
    assert cache_detail_header_summary(widget, agent, summary) is False


def test_decision_sheet_settling_bumps_plan_bead_token() -> None:
    agent = make_agent(raw_suffix="sheet-settling", status="RUNNING")
    widget = _CacheWidget()
    first = DetailHeaderSummary(
        ready_lanes=frozenset({"plan-bead"}),
        plan_decision_sheet=PlanDecisionSheetSnapshot(
            sheet={"rows": []},
            decided_by=None,
            decided_via=None,
        ),
    )
    assert cache_detail_header_summary(widget, agent, first) is True
    settled = DetailHeaderSummary(
        ready_lanes=frozenset({"plan-bead"}),
        plan_decision_sheet=PlanDecisionSheetSnapshot(
            sheet={"rows": [{"id": "size"}]},
            decided_by="reviewer",
            decided_via="tui",
        ),
    )
    assert cache_detail_header_summary(widget, agent, settled) is True


class _QueuedApp:
    def __init__(self) -> None:
        self._callbacks: deque[tuple[Callable[..., object], tuple[object, ...]]] = (
            deque()
        )
        self._lock = Lock()
        self._ready = Event()

    def call_from_thread(self, callback: Callable[..., object], *args: object) -> None:
        with self._lock:
            self._callbacks.append((callback, args))
            self._ready.set()

    def call_later(self, callback: Callable[..., object], *args: object) -> None:
        self.call_from_thread(callback, *args)

    def drain_until(self, predicate: Callable[[], bool], timeout: float = 5.0) -> None:
        deadline = monotonic() + timeout
        while not predicate():
            remaining = deadline - monotonic()
            assert remaining > 0, "timed out waiting for worker callbacks"
            self._ready.wait(remaining)
            while True:
                with self._lock:
                    if not self._callbacks:
                        self._ready.clear()
                        break
                    callback, args = self._callbacks.popleft()
                callback(*args)


class _LanePanel:
    """Test double resolving fast lanes at once and slow lanes on release."""

    def __init__(self) -> None:
        self.calls: list[frozenset[Any]] = []
        self.slow_release = Event()
        self.fast_gate: Event | None = None
        self.refresh_stale: frozenset[Any] | None = None

    def _build_detail_header_summary(
        self,
        agent: Any,
        *,
        lanes: frozenset[Any],
        should_continue: Callable[[], bool],
        publish: Callable[[DetailHeaderSummary], None],
    ) -> DetailHeaderSummary:
        self.calls.append(frozenset(lanes))
        if set(lanes) <= set(FAST_DETAIL_CONTEXT_LANES):
            if self.fast_gate is not None:
                assert self.fast_gate.wait(5), "fast lane was not released"
        else:
            assert self.slow_release.wait(5), "slow lane was not released"
        return DetailHeaderSummary(ready_lanes=frozenset(lanes))

    def _publish_detail_header_summary(
        self, request: DetailHeaderEnrichmentRequest, summary: DetailHeaderSummary
    ) -> None:
        pass

    def _finish_detail_header_summary(
        self,
        request: DetailHeaderEnrichmentRequest,
        summary: object,
        error: BaseException | None,
    ) -> None:
        pass

    def _should_refresh_detail_header_summary(self, agent: Any) -> frozenset[Any]:
        if self.refresh_stale is None:
            raise AssertionError("no freshness stub configured")
        return self.refresh_stale


def _fast_request(
    agent: Any,
    generation: int,
    lanes: frozenset[Any] | None = None,
) -> DetailHeaderEnrichmentRequest:
    return DetailHeaderEnrichmentRequest(
        agent=agent,
        agent_identity=agent.identity,
        lanes=frozenset({"plan-bead", "artifacts"}) if lanes is None else lanes,
        generation=generation,
        attempt_view_mode="merged",
        attempt_pinned_number=None,
        is_current=lambda identity, requested_generation, *_: True,
    )


def test_fast_lane_finishes_while_slow_lane_blocked() -> None:
    app = _QueuedApp()
    service = _AgentDetailHeaderEnrichmentService(app)
    panel = _LanePanel()
    agent = make_agent(raw_suffix="fast-slow-split", status="RUNNING")
    try:
        service.submit(panel, _fast_request(agent, 1))
        app.drain_until(
            lambda: (
                any(
                    set(lanes) <= set(FAST_DETAIL_CONTEXT_LANES)
                    for lanes in panel.calls
                )
                and service._fast.active is None
            )
        )
        # Fast finished while the slow slot is still blocked on its barrier.
        assert service._slow.active is not None
        fast_calls = [
            lanes
            for lanes in panel.calls
            if set(lanes) <= set(FAST_DETAIL_CONTEXT_LANES)
        ]
        assert len(fast_calls) == 1
        assert fast_calls[0] == frozenset({"plan-bead"})
        panel.slow_release.set()
        app.drain_until(lambda: service._slow.active is None)
        slow_calls = [
            lanes
            for lanes in panel.calls
            if not set(lanes) <= set(FAST_DETAIL_CONTEXT_LANES)
        ]
        assert slow_calls == [frozenset({"artifacts"})]
    finally:
        panel.slow_release.set()
        service.shutdown()
        service.drain()


def _wait_for(predicate: Callable[[], bool], what: str) -> None:
    deadline = monotonic() + 5.0
    while not predicate():
        assert monotonic() < deadline, f"timed out waiting for {what}"
        Event().wait(0.005)


def test_subset_lanes_with_fresh_agent_instance_do_not_self_cancel() -> None:
    app = _QueuedApp()
    service = _AgentDetailHeaderEnrichmentService(app)
    panel = _LanePanel()
    panel.fast_gate = Event()
    first = make_agent(raw_suffix="same-row", status="RUNNING")
    try:
        service.submit(
            panel,
            _fast_request(
                first, 1, frozenset({"plan-bead", "questions", "wait-beads"})
            ),
        )
        _wait_for(lambda: len(panel.calls) == 1, "fast compute to start")
        # A fresh Agent instance for the unchanged row narrows the lanes:
        # equal identity plus equal semantic keys must not cancel the work.
        second = make_agent(raw_suffix="same-row", status="RUNNING")
        assert second.identity == first.identity
        assert associated_plan_cache_key(second) == associated_plan_cache_key(first)
        service.submit(panel, _fast_request(second, 2, frozenset({"plan-bead"})))
        assert panel.fast_gate is not None
        panel.fast_gate.set()
        app.drain_until(lambda: service._fast.active is None)
        assert len(panel.calls) == 1
    finally:
        if panel.fast_gate is not None:
            panel.fast_gate.set()
        service.shutdown()
        service.drain()


def test_pending_dropped_when_no_stale_lanes_remain() -> None:
    app = _QueuedApp()
    service = _AgentDetailHeaderEnrichmentService(app)
    panel = _LanePanel()
    first = make_agent(raw_suffix="first-row", status="RUNNING")
    second = make_agent(raw_suffix="second-row", status="RUNNING")
    panel.refresh_stale = frozenset()
    try:
        service.submit(panel, _fast_request(first, 1, frozenset({"artifacts"})))
        _wait_for(lambda: service._slow.active is not None, "slow compute to start")
        service.submit(panel, _fast_request(second, 2, frozenset({"artifacts"})))
        panel.slow_release.set()
        app.drain_until(
            lambda: service._slow.active is None and service._slow.pending is None
        )
        # The queued second-row request found no stale lanes on recheck, so
        # only the first row ever computed.
        assert list(panel.calls) == [frozenset({"artifacts"})]
    finally:
        panel.slow_release.set()
        service.shutdown()
        service.drain()


def test_worker_error_is_logged(caplog: pytest.LogCaptureFixture) -> None:
    import logging

    from sase.ace.tui.widgets.prompt_panel import (
        _agent_display_async_agent as async_mod,
    )

    agent = make_agent(raw_suffix="failing-row", status="RUNNING")

    class _Host:
        def __init__(self) -> None:
            self.messages: list[AgentDetailHeaderEnriched] = []

        def post_message(self, message: AgentDetailHeaderEnriched) -> None:
            self.messages.append(message)

    host = _Host()
    request = _fast_request(agent, 1, frozenset({"plan-bead"}))
    with caplog.at_level(logging.WARNING, logger=async_mod.log.name):
        async_mod.AgentDisplayAgentWorkerMixin._finish_detail_header_summary(
            host, request, None, RuntimeError("boom")
        )
    assert any(
        "detail-header enrichment failed" in record.message for record in caplog.records
    )
    assert host.messages == []


def test_shutdown_and_drain_cover_both_slots() -> None:
    app = _QueuedApp()
    service = _AgentDetailHeaderEnrichmentService(app)
    panel = _LanePanel()
    agent = make_agent(raw_suffix="both-slots", status="RUNNING")
    try:
        service.submit(panel, _fast_request(agent, 1))
        assert service._fast.active is not None or service._slow.active is not None
        service.shutdown()
        assert not service.is_running
        panel.slow_release.set()
        service.drain()
        app.drain_until(
            lambda: service._fast.future is None and service._slow.future is None
        )
    finally:
        panel.slow_release.set()
        service.shutdown()
        service.drain()


def test_fast_and_slow_lane_sets_cover_every_lane_exactly_once() -> None:
    from sase.ace.tui.widgets.prompt_panel._agent_display_state import (
        ALL_DETAIL_CONTEXT_LANES,
    )

    assert FAST_DETAIL_CONTEXT_LANES & SLOW_DETAIL_CONTEXT_LANES == frozenset()
    assert FAST_DETAIL_CONTEXT_LANES | SLOW_DETAIL_CONTEXT_LANES == (
        ALL_DETAIL_CONTEXT_LANES
    )


def test_enriched_message_defaults_to_legacy_shape() -> None:
    message = AgentDetailHeaderEnriched(("a",))
    assert message.fast_lane is False
    assert message.content_changed is True
    stamped = AgentDetailHeaderEnriched(("a",), fast_lane=True, content_changed=False)
    assert stamped.fast_lane is True
    assert stamped.content_changed is False


def test_render_handler_skips_repaint_without_content_change(monkeypatch) -> None:
    import sase.ace.tui.actions.agents._display_detail_render as render_mod
    import sase.ace.tui.actions.agents._display_detail_events as events_mod

    monkeypatch.setattr(events_mod, "agents_inbox_detail_allowed", lambda owner: True)
    scheduled: list[object] = []
    monkeypatch.setattr(
        events_mod, "schedule_owned_inbox_detail_update", scheduled.append
    )
    repaints: list[object] = []
    monkeypatch.setattr(
        render_mod.AgentDetailRenderMixin,
        "_apply_agent_detail_update",
        lambda self, *args: repaints.append(args),
    )

    host = render_mod.AgentDetailRenderMixin()
    host.current_tab = "agents"  # type: ignore[attr-defined]
    host._hint_mode_active = False  # type: ignore[attr-defined]
    agent = make_agent(raw_suffix="no-change-row", status="RUNNING")
    host._get_selected_agent = lambda: agent  # type: ignore[attr-defined]
    host.query_one = lambda *args, **kwargs: object()  # type: ignore[attr-defined]

    message = AgentDetailHeaderEnriched(
        agent.identity, fast_lane=True, content_changed=False
    )
    stopped: list[bool] = []
    message.stop = lambda: stopped.append(True)  # type: ignore[method-assign]
    host.on_agent_detail_header_enriched(message)
    assert stopped == [True]
    assert scheduled == []
    assert repaints == []


def test_render_handler_direct_fast_lane_repaint_coalesces(monkeypatch) -> None:
    import sase.ace.tui.actions.agents._display_detail_render as render_mod
    import sase.ace.tui.actions.agents._display_detail_events as events_mod

    monkeypatch.setattr(events_mod, "agents_inbox_detail_allowed", lambda owner: True)
    scheduled: list[object] = []
    monkeypatch.setattr(
        events_mod, "schedule_owned_inbox_detail_update", scheduled.append
    )
    repaints: list[object] = []
    monkeypatch.setattr(
        render_mod.AgentDetailRenderMixin,
        "_apply_agent_detail_update",
        lambda self, *args: repaints.append(args),
    )

    host = render_mod.AgentDetailRenderMixin()
    host.current_tab = "agents"  # type: ignore[attr-defined]
    host._hint_mode_active = False  # type: ignore[attr-defined]
    host._fast_lane_repaint_scheduled = False  # type: ignore[attr-defined]
    agent = make_agent(raw_suffix="fast-row", status="RUNNING")
    host._get_selected_agent = lambda: agent  # type: ignore[attr-defined]
    host.query_one = lambda *args, **kwargs: object()  # type: ignore[attr-defined]
    refresh_calls: list[object] = []
    host.call_after_refresh = refresh_calls.append  # type: ignore[attr-defined]

    for _ in range(2):
        message = AgentDetailHeaderEnriched(
            agent.identity, fast_lane=True, content_changed=True
        )
        message.stop = lambda: None  # type: ignore[method-assign]
        host.on_agent_detail_header_enriched(message)
    assert len(refresh_calls) == 1
    assert scheduled == []
    refresh_calls[0]()
    assert len(repaints) == 1


def test_render_handler_slow_lane_keeps_debounced_path(monkeypatch) -> None:
    import sase.ace.tui.actions.agents._display_detail_render as render_mod
    import sase.ace.tui.actions.agents._display_detail_events as events_mod

    monkeypatch.setattr(events_mod, "agents_inbox_detail_allowed", lambda owner: True)
    scheduled: list[object] = []
    monkeypatch.setattr(
        events_mod, "schedule_owned_inbox_detail_update", scheduled.append
    )

    host = render_mod.AgentDetailRenderMixin()
    host.current_tab = "agents"  # type: ignore[attr-defined]
    host._hint_mode_active = False  # type: ignore[attr-defined]
    host._fast_lane_repaint_scheduled = False  # type: ignore[attr-defined]
    agent = make_agent(raw_suffix="slow-row", status="RUNNING")
    host._get_selected_agent = lambda: agent  # type: ignore[attr-defined]
    host.query_one = lambda *args, **kwargs: object()  # type: ignore[attr-defined]
    host.call_after_refresh = lambda callback: None  # type: ignore[attr-defined]

    message = AgentDetailHeaderEnriched(
        agent.identity, fast_lane=False, content_changed=True
    )
    message.stop = lambda: None  # type: ignore[method-assign]
    host.on_agent_detail_header_enriched(message)
    assert len(scheduled) == 1
