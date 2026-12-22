"""Agents-tab `l` on a clan jumps to failed, then stopped, then running members."""

from __future__ import annotations

from datetime import datetime, timedelta

import pytest

from sase.ace.tui.models._agent_clan import (
    clan_members,
    clan_running_lane_rows,
    clan_running_members,
)
from sase.ace.tui.models._agent_tree import agent_fold_key, project_clan_tree
from sase.ace.tui.models.agent import Agent, AgentType
from sase.ace.tui.models.fold_state import FoldLevel
from tests.ace.tui._agent_fold_transition_helpers import make_sequential_agent_session
from tests.ace.tui._agent_jump_clan_helpers import (
    CLAN_NAME,
    ClanLJumpHarness,
    make_clan_l_jump_app,
    make_realistic_agent,
)
from tests.ace.tui._member_jump_navigation_helpers import make_agent


def _fold_key(agent: Agent) -> str:
    key = agent_fold_key(agent)
    assert key is not None
    return key


def _selected(app: ClanLJumpHarness) -> Agent:
    return app._agents[app.current_idx]


@pytest.mark.parametrize(
    ("statuses", "winner", "label"),
    [
        (["DONE", "WAITING", "QUESTION"], 2, "stopped member"),
        (["RUNNING", "QUESTION"], 1, "stopped member"),
        (["QUESTION", "FAILED"], 1, "failed member"),
        (["RUNNING", "QUESTION", "FAILED"], 2, "failed member"),
        (["RUNNING", "FAILED"], 1, "failed member"),
        (["STARTING", "FAILED"], 1, "failed member"),
    ],
)
def test_clan_jump_priority_is_failed_stopped_running(
    statuses: list[str],
    winner: int,
    label: str,
) -> None:
    app, _container, members = make_clan_l_jump_app(statuses)

    target = app._resolve_member_jump_target()

    assert target is not None
    assert target.row.identity == members[winner].identity
    assert target.label == label

    app.action_expand_or_layout()

    assert _selected(app).identity == members[winner].identity


def test_collapsed_clan_jumps_to_question_opening_only_its_fold() -> None:
    app, container, members = make_clan_l_jump_app(["DONE", "WAITING", "QUESTION"])
    key = _fold_key(container)
    assert app._fold_manager.get(key) is FoldLevel.COLLAPSED
    before = dict(app._fold_manager._states)
    anchors_before = len(app._entry_jump_agents_anchor_stack)

    app.action_expand_or_layout()

    assert _selected(app).identity == members[2].identity
    after = dict(app._fold_manager._states)
    assert after.pop(key) is not FoldLevel.COLLAPSED
    before.pop(key, None)
    assert after == before
    assert len(app._entry_jump_agents_anchor_stack) == anchors_before + 1
    assert app.notifications == []


def test_expanded_clan_jumps_to_question_without_fold_change() -> None:
    app, container, members = make_clan_l_jump_app(["DONE", "WAITING", "QUESTION"])
    app._fold_manager.expand(_fold_key(container))
    app._refilter_agents()
    app.current_idx = next(
        index
        for index, agent in enumerate(app._agents)
        if agent.identity == container.identity
    )
    before = dict(app._fold_manager._states)
    anchors_before = len(app._entry_jump_agents_anchor_stack)

    app.action_expand_or_layout()

    assert _selected(app).identity == members[2].identity
    assert dict(app._fold_manager._states) == before
    assert len(app._entry_jump_agents_anchor_stack) == anchors_before + 1
    assert app.notifications == []


def test_layered_clan_jumps_to_first_stopped_in_display_order() -> None:
    start = datetime(2026, 10, 15, 12, 0, 0)

    def _wave_member(suffix: str, index: int, *, waits: tuple[str, ...] = ()) -> Agent:
        row = Agent(
            agent_type=AgentType.RUNNING,
            cl_name=f"research.{suffix}",
            project_file="/tmp/waves/project.sase",
            status="QUESTION",
            start_time=start + timedelta(seconds=index),
            raw_suffix=f"20261015{index:06d}",
            agent_name=f"research.{suffix}",
            agent_clan="research",
            agent_clan_generation="generation-1",
        )
        row.waiting_for = list(waits)
        return row

    wave2 = _wave_member("image", 1, waits=("research.plan",))
    wave1 = _wave_member("plan", 2)
    complete = project_clan_tree([wave2, wave1])
    container = next(agent for agent in complete if agent.is_clan_container)
    assert clan_members(container)[0].identity == wave2.identity
    app = ClanLJumpHarness(complete, container)
    target = app._resolve_member_jump_target()
    assert target is not None
    assert target.label == "first stopped member"

    app.action_expand_or_layout()

    assert _selected(app).identity == wave1.identity


def test_stopped_session_member_is_selected_with_its_fold_closed() -> None:
    complete, session, _turn = make_sequential_agent_session(
        clan="research", status="QUESTION"
    )
    container = next(agent for agent in complete if agent.is_clan_container)
    app = ClanLJumpHarness(complete, container)
    target = app._resolve_member_jump_target()
    assert target is not None
    assert target.label == "stopped member"

    app.action_expand_or_layout()

    assert _selected(app).identity == session.identity
    assert app._fold_manager.get(_fold_key(container)) is not FoldLevel.COLLAPSED
    assert app._fold_manager.get(_fold_key(session)) is FoldLevel.COLLAPSED


def _in_flight_done_leaf() -> list[Agent]:
    leaf = make_agent("masked", clan="research")
    leaf.status_bucket = "Done"
    return [leaf]


def _done_session_with_running_turn() -> list[Agent]:
    session = make_agent("alpha", clan="research", session="alpha", role="root")
    session.status = "DONE"
    session.status_bucket = "Done"
    session.stop_time = datetime(2026, 7, 18, 12, 5, 0)
    turn = make_agent("alpha--code", clan="research", session="alpha", role="code")
    turn.parent_timestamp = session.raw_suffix
    session.followup_agents = [turn]
    session.runtime_children = [turn]
    return [session, turn]


@pytest.mark.parametrize("with_stopped", [False, True])
@pytest.mark.parametrize(
    "make_in_flight", [_in_flight_done_leaf, _done_session_with_running_turn]
)
def test_failure_wins_while_a_done_member_is_still_in_flight(
    make_in_flight,  # type: ignore[no-untyped-def]
    with_stopped: bool,
) -> None:
    in_flight = make_in_flight()
    failed = make_agent("broken", clan="research")
    failed.status = "FAILED"
    rows = [*in_flight, failed]
    if with_stopped:
        stopped = make_agent("asking", clan="research")
        stopped.status = "QUESTION"
        rows.insert(0, stopped)
    complete = project_clan_tree(rows)
    container = next(agent for agent in complete if agent.is_clan_container)
    # The fixture really is in flight although no member is bucketed Running.
    assert in_flight[0].identity in {
        row.identity for row in clan_running_lane_rows(container)
    }
    assert clan_running_members(container) == ()
    app = ClanLJumpHarness(complete, container)

    target = app._resolve_member_jump_target()

    assert target is not None
    assert target.row.identity == failed.identity
    assert target.label == "failed member"


async def test_real_app_footer_and_l_jump_prefer_question_over_running(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from sase.ace.testing import AcePage
    from sase.ace.tui.widgets import KeybindingFooter
    from tests.ace.tui.visual._ace_png_snapshot_startup import (
        patch_startup_loaders,
        wait_for_startup,
    )
    from tests.ace.tui.visual._ace_png_snapshot_waits import wait_for_visual_idle

    running = make_realistic_agent(
        f"{CLAN_NAME}.land",
        clan=CLAN_NAME,
        artifacts_dir=f"/{CLAN_NAME}.land",
    )
    running.status = "RUNNING"
    question = make_realistic_agent(
        f"{CLAN_NAME}.plan",
        clan=CLAN_NAME,
        artifacts_dir=f"/{CLAN_NAME}.plan",
    )
    question.status = "QUESTION"
    patch_startup_loaders(monkeypatch, agents=[running, question])

    async with AcePage(initial_tab="agents") as page:
        await wait_for_startup(page)
        app = page.app
        container = next(
            agent for agent in app._agents_with_children if agent.is_clan_container
        )
        target = next(
            agent
            for agent in app._agents_with_children
            if agent.artifacts_dir == f"/{CLAN_NAME}.plan"
        )
        app.current_idx = next(
            index
            for index, agent in enumerate(app._agents)
            if agent.identity == container.identity
        )
        await wait_for_visual_idle(page)
        footer = app.query_one(KeybindingFooter)
        assert footer._last_layout_inputs is not None
        assert ("l", "stopped member") in footer._last_layout_inputs[0]

        await page.press("l")
        await wait_for_visual_idle(page)

        assert app._agents[app.current_idx].identity == target.identity


def _watch(member: Agent) -> None:
    member.status = member.monitor_start_status = "WATCHING CI"
    member.monitor_stop_status = "WATCHED CI"
    member.monitor_state = "running"
    member.status_bucket = "Running"


@pytest.mark.parametrize(
    ("statuses", "winner", "label"),
    [
        (["DONE", "WATCH"], 1, "monitoring member"),
        (["WATCH", "WATCH"], 0, "first monitoring member"),
        # Chip order wins over list order: R comes before M.
        (["WATCH", "RUNNING"], 1, "running member"),
        (["WATCH", "FAILED"], 1, "failed member"),
        (["WATCH", "QUESTION"], 1, "stopped member"),
    ],
)
def test_clan_jump_names_monitoring_members_last(
    statuses: list[str],
    winner: int,
    label: str,
) -> None:
    members = [make_agent(f"member-{i}", clan="research") for i in range(len(statuses))]
    for member, status in zip(members, statuses, strict=True):
        member.status = status
        member.status_bucket = None
        if status == "WATCH":
            _watch(member)
    complete = project_clan_tree(members)
    container = next(agent for agent in complete if agent.is_clan_container)
    app = ClanLJumpHarness(complete, container)

    target = app._resolve_member_jump_target()

    assert target is not None
    assert target.label == label
    app.action_expand_or_layout()
    assert _selected(app).identity == members[winner].identity


def test_second_l_enters_the_monitoring_members_lone_monitor() -> None:
    session = make_agent("alpha", clan="research", session="alpha", role="root")
    _watch(session)
    session.stop_time = datetime(2026, 7, 18, 12, 5, 0)
    monitor = make_agent("alpha--mon", clan="research", session="alpha", role="monitor")
    _watch(monitor)
    monitor.monitor_id = "m-lone"
    monitor.parent_timestamp = session.raw_suffix
    session.followup_agents = [monitor]
    session.runtime_children = [monitor]
    complete = project_clan_tree([session, monitor])
    container = next(agent for agent in complete if agent.is_clan_container)
    app = ClanLJumpHarness(complete, container)
    target = app._resolve_member_jump_target()
    assert target is not None
    assert target.label == "monitoring member"

    app.action_expand_or_layout()
    assert _selected(app).identity == session.identity

    app.action_expand_or_layout()
    assert _selected(app).identity == monitor.identity
