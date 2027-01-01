"""The queue field stays right, and quiet, through every kind of refresh."""

from __future__ import annotations

from copy import deepcopy
from dataclasses import replace
from datetime import datetime
from typing import Any

import pytest

from sase.ace.tui.actions.agents._loading_compute import (
    prepare_loaded_agents_worker_boundary,
)
from sase.ace.tui.actions.agents._loading_delta_scaled import (
    try_scoped_worker_boundary,
)
from sase.ace.tui.actions.event_refresh._auto_refresh_capacity import (
    EventAutoRefreshCapacityMixin,
)
from sase.ace.tui.models._agent_status_apply import apply_status_overrides
from sase.ace.tui.models._agent_tree import project_clan_tree
from sase.ace.tui.models.agent import Agent
from sase.ace.tui.models.agent_runner_slots import refresh_runner_slot_context
from sase.ace.tui.widgets._agent_list_rendering import format_agent_option
from sase.ace.tui.widgets._queue_weight_badge import _capacity_mark_text
from sase.ace.tui.widgets.prompt_panel._agent_queue_field import build_queue_section
from tests._agents_tab_delta_copy_fast_path_support import (
    annotated_snapshot,
    hundred_row_cache,
)
from tests._agents_tab_query_helpers import FakeAgentApp

from ._agent_runner_slots_helpers import (
    _agent,
    _machine_capacity_report_for_waiter,
)
from .test_agent_capacity_accounting import _entry, _holding
from .test_agent_session_capacity_charge import _monitor, _session, _turn


class _App(EventAutoRefreshCapacityMixin, FakeAgentApp):
    """Agents tab with the first row selected and every detail repaint recorded."""

    def __init__(self, visible: list[Agent], rows: list[Agent]) -> None:
        super().__init__(query="")
        self.current_tab = "agents"
        self._agents = visible
        self._agents_with_children = rows
        self._agents_capacity_with_children = rows
        self._agents_capacity_generation = 0
        self._agents_capacity_applied_generation = 0
        self._agent_runner_capacity = refresh_runner_slot_context([])
        self.repaints = 0

    def _refresh_agent_focus_detail(self, *, render_immediate: bool = True) -> None:
        assert not render_immediate
        self.repaints += 1

    def _schedule_agents_capacity_refresh_from_roster(
        self, *, source: str = "unknown"
    ) -> None:
        del source

    def _record_capacity_gauge_telemetry(self, report: Any, capacity: Any) -> None:
        del report, capacity

    def _observe_machine_capacity_drift(self, *, source: str) -> None:
        del source

    async def install(self, report: Any) -> int:
        """Publish *report*, let the roster follow, and count the repaints."""
        self.repaints = 0
        self._install_machine_capacity_report(report)
        await self._run_agents_capacity_refresh_from_roster(
            generation=self._agents_capacity_generation, source="test"
        )
        return self.repaints


@pytest.fixture(autouse=True)
def _quiet_host(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("sase.config.core.get_max_running_agents", lambda: 8)
    monkeypatch.setattr(
        "sase.core.agent_hold_facade.active_agent_hold_records", lambda: []
    )


def _report(
    turn: Agent,
    *,
    shortfall: float | None = None,
    accounting: tuple[dict[str, object], ...] = (),
) -> Any:
    """Return a report under one fixed scan token.

    With *shortfall* the turn is a waiter, and without it there are no waiters.
    """
    report = _machine_capacity_report_for_waiter(turn)
    waiters: list[dict[str, object]] = []
    if shortfall is not None:
        waiters = [
            {
                **report.raw_snapshot["waiters"][0],
                "requested_weight": 4.0,
                "admission_limit": 8.0,
                "capacity_shortfall": shortfall,
                "eligible": False,
                "parked": True,
                "blockers": [{"code": "insufficient-capacity"}],
            }
        ]
    raw = {
        **report.raw_snapshot,
        "occupied_capacity": 7.0,
        "waiters": waiters,
        "accounting": list(accounting),
    }
    return replace(
        report,
        raw_snapshot=raw,
        waiters=tuple(waiters),
        accounting=accounting,
        accounting_available=True,
        occupied_capacity=7.0,
    )


def _field(row: Agent) -> list[str]:
    section = build_queue_section(row, now=datetime(2026, 7, 12, 9))
    return [] if section is None else [line.plain for line in section.lines]


def _queued_session() -> tuple[Agent, Agent]:
    turn = _turn(
        "lead--code", 1, status="WAITING", slot_requested_at="2026-07-12T12:00:00Z"
    )
    root, _ = _session(turn)
    return root, turn


@pytest.mark.asyncio
async def test_a_folded_turns_change_repaints_the_open_detail_once() -> None:
    root, turn = _queued_session()
    app = _App([root], [root, turn])
    waiting = _entry(turn.artifacts_dir or "", name="lead--code", state="waiting")

    assert await app.install(_report(turn, shortfall=3.0, accounting=(waiting,))) == 1
    assert _field(root)[1].startswith("waiting for 3 units to free up (")

    # Only the shortfall moves, under the same scan token.
    assert await app.install(_report(turn, shortfall=2.0, accounting=(waiting,))) == 1
    assert _field(root)[1].startswith("waiting for 2 units to free up (")
    assert app._agent_runner_capacity.queue[0].capacity_shortfall == 2.0

    assert await app.install(_report(turn, shortfall=2.0, accounting=(waiting,))) == 0
    # The roster apply was skipped, and the ladder is still there.
    assert [entry.identity for entry in app._agent_runner_capacity.queue] == [
        turn.identity
    ]


@pytest.mark.asyncio
async def test_a_folded_turns_new_share_repaints_the_open_detail_once() -> None:
    root, turn = _queued_session()
    turn.queue_capacity_multiplier = 0.5
    turn.queue_capacity_explicit = True
    app = _App([root], [root, turn])

    def report(share: float) -> Any:
        base = _report(turn, shortfall=3.0)
        waiter = {
            **base.waiters[0],
            "queue_capacity_multiplier": share,
            "admission_limit": 8.0 * share,
        }
        return replace(
            base,
            raw_snapshot={**base.raw_snapshot, "waiters": [waiter]},
            waiters=(waiter,),
        )

    assert await app.install(report(0.5)) == 1
    assert _field(root)[2:] == ["4* = 0.5x of the machine limit 8"]
    turn.queue_capacity_multiplier = 0.75
    assert await app.install(report(0.75)) == 1
    assert await app.install(report(0.75)) == 0


def _coder(name: str, minute: int, units: int | None = None) -> Agent:
    """Return a turn of four units under *units*, or under a role's ``0.75x``."""
    turn = _turn(name, minute, queue_weight=4.0, queue_weight_explicit=True)
    turn.set_queue_capacity(
        units,
        explicit=units is not None,
        multiplier=0.75 if units is None else None,
        role="worker",
    )
    return turn


def _running_report(turn: Agent, *accounting: dict[str, object], limit: float) -> Any:
    report = _report(turn, accounting=accounting)
    return replace(
        report,
        raw_snapshot={**report.raw_snapshot, "effective_limit": limit},
        effective_limit=limit,
    )


def _badges(row: Agent) -> str:
    return format_agent_option(row, 0, is_selected=False)[0].plain.split("(")[0]


@pytest.mark.asyncio
async def test_a_new_machine_limit_repaints_a_role_share_once() -> None:
    turn = _coder("lead--code", 1)
    root, _ = _session(turn)
    app = _App([root, turn], [root, turn])
    holding = _holding(turn.artifacts_dir or "", name="lead--code", weight=4.0)

    assert await app.install(_running_report(turn, holding, limit=32.0)) == 1
    for row in (root, turn):
        assert _badges(row).endswith("▰4 c24* ")
    for repaints in (1, 0):
        report = _running_report(turn, holding, limit=20.0)
        assert await app.install(report) == repaints
        assert _field(root) == [
            "holds 4 of the machine's 20 units · own limit 15* = 0.75x of the"
            " machine limit 20, from the worker role"
        ]
    for row in (root, turn):
        assert _badges(row).endswith("▰4 c15* ")


@pytest.mark.asyncio
async def test_a_folded_handoff_between_whole_limits_repaints_row_and_clan() -> None:
    first, second = _coder("lead--code", 1, 8), _coder("lead--more", 2, 16)
    root, *_ = _session(first, second)
    first.agent_clan = second.agent_clan = None
    root.agent_clan, root.agent_clan_generation = "research", "gen-1"
    clan = project_clan_tree([root])[0]
    assert clan.is_clan_container
    app = _App([root, clan], [clan, root, first, second])
    patched: list[Agent] = []
    app._try_patch_agent_row = lambda row, **_kwargs: patched.append(row) or True  # type: ignore[attr-defined]

    def report(holder: Agent) -> Any:
        return _running_report(
            holder,
            _holding(holder.artifacts_dir or "", name="lead", weight=4.0),
            limit=32.0,
        )

    second.status, second.stop_time = "DONE", datetime(2026, 7, 12, 12, 2)
    await app.install(report(first))
    assert _field(root)[0].endswith("· own limit 8, from the worker role")
    first.status, first.stop_time = "DONE", datetime(2026, 7, 12, 12, 2)
    second.status, second.stop_time = "RUNNING", None
    patched.clear()
    await app.install(report(second))
    assert _field(root)[0].endswith("· own limit 16, from the worker role")
    assert "▰4 c16 " in _badges(root)
    assert " c16 " in f" {_badges(clan)}"
    patched.clear()
    assert await app.install(report(second)) == 0
    assert patched == []


def test_only_a_new_source_still_changes_the_detail_signature() -> None:
    from sase.ace.tui.widgets.prompt_panel._queue_detail_signature import (
        queue_detail_signature,
    )

    turn = _coder("lead--code", 1)
    role = queue_detail_signature(turn, None)
    turn.set_queue_capacity(None, multiplier=0.75)
    assert queue_detail_signature(turn, None) != role


@pytest.mark.asyncio
async def test_the_session_mark_follows_its_turns_claim() -> None:
    monitor = _monitor()
    root, _ = _session(monitor)
    app = _App([root], [root, monitor])
    holding = _holding(monitor.artifacts_dir or "", name="lead--mon")

    assert await app.install(_report(monitor, accounting=(holding,))) == 1
    assert _capacity_mark_text(root) == "▰1"
    assert _field(root) == ["holds 1 of the machine's 8 units"]

    released = _entry(
        monitor.artifacts_dir or "", name="lead--mon", state="unknown", reason="no_pid"
    )
    assert await app.install(_report(monitor, accounting=(released,))) == 1
    assert _capacity_mark_text(root) == "▱?"
    assert _field(root) == ["units not known: no process recorded"]


@pytest.mark.asyncio
async def test_changes_elsewhere_leave_the_open_detail_alone() -> None:
    root, turn = _queued_session()
    idle = _agent("idle", status="DONE", pid=None)
    app = _App([idle, root], [idle, root, turn])
    assert await app.install(_report(turn, shortfall=3.0)) == 0
    assert _field(root)[0].startswith("#1 of 1")


def _presented(rows: list[Agent], *names: str) -> list[tuple[object, ...]]:
    by_name = {row.raw_suffix: row for row in rows}
    return [
        (
            name,
            by_name[name].status,
            by_name[name].capacity_state,
            by_name[name].capacity_charged,
            tuple(_field(by_name[name])),
        )
        for name in names
    ]


def _assert_links_stay_inside(rows: list[Agent]) -> None:
    """Every row a published row refers to is the published copy of it."""
    published = {row.identity: row for row in rows}
    for row in rows:
        linked = [
            row.wait_display_source,
            row.agent_session_container,
            *row.followup_agents,
            *row.runtime_children,
        ]
        for target in linked:
            if target is not None and target.identity in published:
                assert target is published[target.identity], (row.cl_name, target)


@pytest.mark.parametrize("change", ["weight", "finish"])
def test_scoped_and_full_refreshes_agree_on_an_unrelated_session(change: str) -> None:
    """One agent's change moves a waiter that it has nothing else to do with."""
    root, turn = _queued_session()
    busy = _agent(
        "busy",
        status="RUNNING",
        queue_weight=8.0,
        queue_weight_explicit=True,
        run_start_time=datetime(2026, 7, 12),
        runner_is_live=True,
    )
    live = [*hundred_row_cache(), busy, root, turn]
    before = annotated_snapshot(live)
    full = annotated_snapshot(live, cache_query_matches=False)
    assert "waiting for 1 unit to free up" in _field(root)[1]

    incoming = deepcopy(busy)
    if change == "weight":
        incoming.queue_weight = 7.5
    else:
        incoming.status = "DONE"
        incoming.runner_is_live = False
        incoming.stop_time = datetime(2026, 7, 12, 13)
    names = ("busy", "lead", "lead--code")
    shown = _presented(live, *names)

    scoped = try_scoped_worker_boundary([deepcopy(incoming)], [], set(), False, before)
    assert scoped is not None
    whole = prepare_loaded_agents_worker_boundary([incoming], [], set(), False, full)
    scoped_rows = scoped.prep.filtered_agents  # type: ignore[attr-defined]

    assert _presented(scoped_rows, *names) == _presented(
        whole.prep.filtered_agents, *names
    )
    expected = "waiting for 0.5 units" if change == "weight" else "ready to start"
    lead = next(row for row in scoped_rows if row.raw_suffix == "lead")
    assert _field(lead)[1].startswith(expected)
    # The live rows on screen are untouched, and no new row points back at one.
    assert _presented(live, *names) == shown
    _assert_links_stay_inside(scoped_rows)
    _assert_links_stay_inside(scoped.prep.capacity_agents)  # type: ignore[attr-defined]

    roster = deepcopy(scoped_rows)
    refresh_runner_slot_context(roster, effective_limit=8)
    assert _presented(roster, *names) == _presented(scoped_rows, *names)


def test_normalizing_cached_rows_again_keeps_a_session_on_its_queued_turn() -> None:
    root, turn = _queued_session()
    for _ in range(2):
        refresh_runner_slot_context([root, turn], effective_limit=8)
        assert (root.status, root.wait_display_source) == ("QUEUED", turn)
        apply_status_overrides([root, turn])
    turn.status, turn.stop_time = "DONE", datetime(2026, 7, 12, 13)
    apply_status_overrides([root, turn])
    assert root.wait_display_source is None
    assert root.status not in {"QUEUED", "WAITING"}
