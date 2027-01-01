"""Roster-refresh regression for queued agent sessions and their clans."""

from __future__ import annotations

from datetime import datetime
from types import SimpleNamespace

import pytest

from sase.ace.testing import AcePage
from sase.ace.tui.actions.event_refresh._auto_refresh_capacity import (
    EventAutoRefreshCapacityMixin,
)
from sase.ace.tui.models._agent_tree import project_clan_tree
from sase.ace.tui.models._agent_status_apply import (
    apply_status_overrides as _apply_status_overrides,
)
from sase.ace.tui.models.agent_runner_slots import (
    RunnerCapacitySnapshot,
    refresh_runner_slot_context,
)
from sase.ace.tui.widgets._queue_weight_badge import agent_queue_budget_badge
from sase.ace.tui.widgets.prompt_panel import AgentPromptPanel
from tests._agents_tab_query_helpers import FakeAgentApp
from tests.ace.tui.visual._ace_agents_png_snapshot_fixtures import (
    multiplier_queue_agents,
)
from tests.ace.tui.visual._ace_png_snapshot_helpers import (
    patch_startup_loaders,
    patches,
    wait_for_startup,
    wait_for_state,
    wait_for_visual_idle,
)

from tests.ace.tui.visual._ace_agents_png_snapshot_helpers import (
    prompt_header_and_body_text,
)

from ._agent_runner_slots_helpers import (
    _agent,
    _machine_capacity_report_for_waiter,
)


def _queued_clan_projected():
    root = _agent(
        "clan.root",
        status="DONE",
        pid=None,
        agent_clan="research",
        agent_clan_generation="20260712120000",
    )
    turn = _agent(
        "clan.code",
        status="WAITING",
        start_time=datetime(2026, 7, 12, 12, 1),
        parent_timestamp="clan.root",
        slot_requested_at="2026-07-12T12:00:00Z",
        agent_clan="research",
        agent_clan_generation="20260712120000",
    )
    sibling = _agent(
        "clan.sib",
        start_time=datetime(2026, 7, 12, 12, 2),
        agent_clan="research",
        agent_clan_generation="20260712120000",
    )
    rows = [root, turn, sibling]
    _apply_status_overrides(rows)
    refresh_runner_slot_context(rows, effective_limit=8)
    projected = project_clan_tree(rows)
    container = projected[0]
    assert container.is_clan_container
    live_root = next(agent for agent in projected if agent.raw_suffix == "clan.root")
    live_turn = next(
        agent for agent in projected if agent.parent_timestamp == "clan.root"
    )
    assert (container.status, live_root.status, live_turn.status) == (
        "QUEUED",
        "QUEUED",
        "QUEUED",
    )
    assert live_root.wait_display_source is live_turn
    return projected, container, live_root, live_turn


@pytest.mark.asyncio
@pytest.mark.parametrize("use_report", [True, False])
async def test_roster_refresh_keeps_queued_session_and_clan(
    monkeypatch: pytest.MonkeyPatch,
    use_report: bool,
) -> None:
    projected, container, root, turn = _queued_clan_projected()
    app = FakeAgentApp(query="")
    app.current_tab = "agents"
    app._agents = projected
    app._agents_with_children = projected
    app._agents_capacity_with_children = projected
    app._agent_runner_capacity = RunnerCapacitySnapshot()
    app._agents_capacity_generation = 1
    app._agents_capacity_applied_generation = 0
    if use_report:
        app._machine_capacity_report = _machine_capacity_report_for_waiter(turn)
    else:
        app._machine_capacity_report = None

    monkeypatch.setattr("sase.config.core.get_max_running_agents", lambda: 8)
    monkeypatch.setattr(
        "sase.core.agent_hold_facade.active_agent_hold_records",
        lambda: [],
    )

    await app._run_agents_capacity_refresh_from_roster(
        generation=1,
        source="test",
    )
    assert (container.status, root.status, turn.status) == (
        "QUEUED",
        "QUEUED",
        "QUEUED",
    )
    assert root.wait_display_source is turn

    app._agents_capacity_generation = 2
    await app._run_agents_capacity_refresh_from_roster(
        generation=2,
        source="test",
    )
    assert (container.status, root.status, turn.status) == (
        "QUEUED",
        "QUEUED",
        "QUEUED",
    )
    assert root.wait_display_source is turn


def _capacity_app(rows: list, monkeypatch: pytest.MonkeyPatch, limits: list[int]):
    """Return an Agents-tab app that records what one capacity refresh repaints."""
    app = FakeAgentApp(query="")
    app.current_tab = "agents"
    app._agents = rows
    app._agents_with_children = rows
    app._agents_capacity_with_children = rows
    app._agent_runner_capacity = RunnerCapacitySnapshot()
    app._agents_capacity_generation = 0
    app._agents_capacity_applied_generation = 0
    app._machine_capacity_report = None
    app.patched, app.rebuilt, app.detail = [], [], []
    app.declined = set()

    def _try_patch(row, **_kwargs) -> bool:
        app.patched.append(row.cl_name)
        return row.cl_name not in app.declined

    app._try_patch_agent_row = _try_patch
    app._agent_panel_index = lambda: SimpleNamespace(
        keys_per_agent=[f"panel-{row.cl_name}" for row in rows]
    )
    app._refresh_affected_panel_widgets = lambda keys: app.rebuilt.append(keys) or True
    app._refresh_agent_focus_detail = lambda **kwargs: app.detail.append(kwargs)
    monkeypatch.setattr("sase.config.core.get_max_running_agents", lambda: limits[0])
    monkeypatch.setattr(
        "sase.core.agent_hold_facade.active_agent_hold_records", lambda: []
    )

    async def _refresh() -> None:
        app.patched.clear()
        app.rebuilt.clear()
        app.detail.clear()
        app._agents_capacity_generation += 1
        await app._run_agents_capacity_refresh_from_roster(
            generation=app._agents_capacity_generation, source="test"
        )

    app.refresh = _refresh
    return app


@pytest.mark.asyncio
async def test_a_limit_change_repaints_multiplier_rows_and_detail_once(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    scaled = _agent("scaled", queue_capacity_multiplier=0.6)
    fixed = _agent("fixed", queue_capacity=3, queue_capacity_explicit=True)
    limits = [20]
    app = _capacity_app([scaled, fixed], monkeypatch, limits)

    app.declined = {"scaled", "fixed"}
    await app.refresh()
    assert scaled.runner_effective_limit == 20.0
    # Only the row that draws units needs its panel rebuilt for the new width.
    assert app.rebuilt == [{"panel-scaled"}]
    assert app.detail == [{"render_immediate": False}]

    app.declined = set()
    await app.refresh()
    assert (app.patched, app.rebuilt, app.detail) == ([], [], [])

    limits[0] = 10
    await app.refresh()
    assert scaled.runner_effective_limit == 10.0
    assert sorted(app.patched) == ["fixed", "scaled"]
    assert app.rebuilt == []
    assert app.detail == [{"render_immediate": False}]


def test_units_that_move_between_turns_repaint_the_session_row() -> None:
    """The session's own fields stay the same, and only the turns' charges change."""
    from copy import copy

    def turn(name: str, share: float, state: str):
        return _agent(
            name,
            status="RUNNING",
            parent_timestamp="lead",
            agent_session="lead",
            agent_session_role="code",
            queue_capacity_multiplier=share,
            runner_effective_limit=32.0,
            capacity_state=state,
            capacity_charged=1.0 if state == "holding" else None,
        )

    first, second = turn("first", 0.25, "holding"), turn("second", 0.5, "not_holding")
    session = _agent(
        "lead",
        status="RUNNING",
        agent_session="lead",
        agent_session_role="root",
        plan_chain_root=True,
        runner_effective_limit=32.0,
        capacity_state="holding",
        capacity_charged=1.0,
    )
    session.followup_agents = [first, second]
    app = FakeAgentApp(query="")
    app.current_tab = "agents"
    app._agents = [session]
    app._agents_with_children = [session, first, second]
    patched: list[str] = []
    rebuilt: list[set[str]] = []
    app._try_patch_agent_row = lambda row, **_kwargs: patched.append(row.cl_name)
    app._agent_panel_index = lambda: SimpleNamespace(keys_per_agent=["panel-lead"])
    app._refresh_affected_panel_widgets = lambda keys: rebuilt.append(keys)
    badge = agent_queue_budget_badge(session)
    assert badge is not None and badge.plain == "c8*"

    released, taken = copy(first), copy(second)
    released.capacity_state, released.capacity_charged = "not_holding", None
    taken.capacity_state, taken.capacity_charged = "holding", 1.0
    app._apply_agents_capacity_row_updates([released, taken])
    badge = agent_queue_budget_badge(session)
    assert badge is not None and badge.plain == "c16*"
    assert "lead" in patched
    # The badge is wider, so the declined patch falls back to that one panel.
    assert rebuilt == [{"panel-lead"}]

    patched.clear()
    rebuilt.clear()
    app._apply_agents_capacity_row_updates([released, taken])
    assert (patched, rebuilt) == ([], [])


@pytest.mark.asyncio
async def test_a_limit_change_without_multipliers_leaves_the_detail_alone(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fixed = _agent("fixed", queue_capacity=3, queue_capacity_explicit=True)
    app = _capacity_app([fixed], monkeypatch, [20])
    app.declined = {"fixed"}
    await app.refresh()
    assert app.patched == ["fixed"]
    assert (app.rebuilt, app.detail) == ([], [])


@pytest.mark.asyncio
async def test_a_limit_change_updates_the_open_row_and_detail_in_place(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    limits = [20]
    monkeypatch.setattr("sase.config.core.get_max_running_agents", lambda: limits[0])
    # A real capacity report would replace the limit under test.
    monkeypatch.setattr(
        EventAutoRefreshCapacityMixin,
        "_start_machine_capacity_report_feed",
        lambda _self: None,
    )
    patch_startup_loaders(monkeypatch, agents=multiplier_queue_agents())

    async with AcePage(query='"visual"', patches=patches(), size=(180, 40)) as page:
        await wait_for_startup(page)
        await page.press("shift+tab")
        await page.expect_state("tab", "agents")
        await page.expect_state("agent_count", 6)
        await wait_for_visual_idle(page)
        for _ in range(6):
            if page.app._agents[page.app.current_idx].agent_name == "scaled-first":
                break
            await page.press("j")
            await wait_for_visual_idle(page)
        assert page.app._agents[page.app.current_idx].agent_name == "scaled-first"
        prompt = page.app.query_one("#agent-prompt-panel", AgentPromptPanel)

        def shows(badge: str, detail: str) -> bool:
            text = prompt_header_and_body_text(prompt) or ""
            ladder = text.partition("❖ QUEUE")[2]
            return (
                badge in _row_text(page.app, "scaled-first")
                and badge in ladder
                and detail in text
            )

        await wait_for_state(
            page,
            lambda: shows("c12* ", "12* = 0.6x of the machine limit 20"),
            description="units at a limit of 20",
        )

        limits[0] = 10
        page.app._schedule_agents_capacity_refresh_from_roster(source="test")
        await wait_for_state(
            page,
            lambda: shows("c6* ", "6* = 0.6x of the machine limit 10"),
            description="units at a limit of 10",
        )
        assert page.app._agents[page.app.current_idx].agent_name == "scaled-first"


def _row_text(app, name: str) -> str:
    """Return the painted agent row for *name*, not its group heading."""
    from sase.ace.tui.widgets import AgentList

    for widget in app.query(AgentList):
        for option in widget._options:
            text = getattr(option.prompt, "plain", str(option.prompt))
            if name in text and "(QUEUED" in text:
                return text
    return ""
