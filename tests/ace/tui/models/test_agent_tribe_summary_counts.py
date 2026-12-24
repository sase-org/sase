"""Tribe-panel summary lane, nested, and per-status counts."""

from __future__ import annotations

from sase.ace.tui.models._agent_tree import project_clan_tree
from sase.ace.tui.models.agent import Agent, AgentType
from sase.ace.tui.models.agent_runner_slots import refresh_runner_slot_context
from sase.ace.tui.models.agent_tribe_summary import build_agent_tribe_summary_snapshot

from ._agent_tribe_summary_helpers import NOW, make_agent


def test_agent_session_unit_counts_and_children_use_concrete_planner_projection() -> (
    None
):
    root = make_agent(
        "build--plan",
        "WORKING TALE",
        start_minute=0,
        agent_session="build",
        role="plan",
    )
    planner = make_agent(
        "build--plan-step",
        "TALE APPROVED",
        start_minute=0,
        agent_session="build",
        role="plan",
        parent=root.raw_suffix,
    )
    planner.agent_session_role = "plan"
    planner.parent_workflow = "ace-run"
    planner.step_type = "agent"
    planner.model = "claude/opus"
    coder = make_agent(
        "build--code",
        "WORKING TALE",
        start_minute=10,
        agent_session="build",
        role="code",
        parent=root.raw_suffix,
    )
    coder.model = "codex/gpt-5"
    root.runtime_children = [planner, coder]
    root.followup_agents = [coder]

    snapshot = build_agent_tribe_summary_snapshot(
        "epic",
        [root, planner, coder],
        panel_collapsed=True,
        unread_ids={root.identity, coder.identity},
        now=NOW,
    )

    agent_session = snapshot.units[0]
    assert agent_session.identity == root.identity
    assert agent_session.status == "WORKING TALE"
    assert [child.identity for child in agent_session.children] == [
        planner.identity,
        coder.identity,
    ]
    assert [child.status for child in agent_session.children] == [
        "TALE APPROVED",
        "WORKING TALE",
    ]
    assert [child.model for child in agent_session.children] == [
        "claude/opus",
        "codex/gpt-5",
    ]
    assert agent_session.status_counts is None
    assert agent_session.is_unread is True
    assert [child.is_unread for child in agent_session.children] == [False, False]
    assert [child.effective_bucket for child in agent_session.children] == [
        "Done",
        "Running",
    ]
    assert snapshot.lane_count == 1
    assert snapshot.nested_count == 2


def test_tribe_queue_count_is_scoped_and_aggregate_is_queued() -> None:
    implicit = make_agent(
        "research.implicit",
        "WAITING",
        start_minute=0,
        clan="research",
        generation="gen-1",
    )
    explicit = make_agent(
        "research.explicit",
        "WAITING",
        start_minute=1,
        clan="research",
        generation="gen-1",
    )
    dependency = make_agent(
        "research.dependency",
        "WAITING",
        start_minute=2,
        clan="research",
        generation="gen-1",
    )
    for agent in (implicit, explicit, dependency):
        agent.pid = 100
    implicit.wait_runners = 9
    implicit.slot_requested_at = "2026-07-18T14:00:00Z"
    explicit.wait_runners = 0
    explicit.wait_runners_explicit = True
    explicit.slot_requested_at = "2026-07-18T14:00:01Z"
    dependency.waiting_for = ["research.other"]
    refresh_runner_slot_context([implicit, explicit, dependency], effective_limit=10)
    projected = project_clan_tree([implicit, explicit, dependency])

    snapshot = build_agent_tribe_summary_snapshot(
        "epic",
        projected,
        panel_collapsed=True,
        now=NOW,
    )
    unrelated_dependency = make_agent(
        "review.dependency",
        "WAITING",
        start_minute=3,
    )
    unrelated_dependency.waiting_for = ["review.other"]
    unrelated = build_agent_tribe_summary_snapshot(
        "review",
        [unrelated_dependency],
        panel_collapsed=True,
        now=NOW,
    )

    assert (snapshot.counts.queued, snapshot.counts.waiting) == (2, 1)
    assert snapshot.status == "QUEUED"
    assert snapshot.units[0].status == "QUEUED"
    assert snapshot.attention == ()
    assert snapshot.units[0].status_counts is not None
    assert (
        snapshot.units[0].status_counts.queued,
        snapshot.units[0].status_counts.waiting,
    ) == (2, 1)
    assert (unrelated.counts.queued, unrelated.counts.waiting) == (0, 1)


def test_workflow_unit_counts_agent_steps_once_and_never_as_nested() -> None:
    root = make_agent("workflow", "DONE", start_minute=0)
    root.agent_type = AgentType.WORKFLOW
    root.workflow = "demo"
    main = make_agent("workflow-main", "DONE", start_minute=1)
    main.parent_timestamp = root.raw_suffix
    main.parent_workflow = "demo"
    main.step_type = "agent"
    python_step = make_agent("workflow-python", "DONE", start_minute=2)
    python_step.parent_timestamp = root.raw_suffix
    python_step.parent_workflow = "demo"
    python_step.step_type = "python"
    root.runtime_children = [main, python_step]

    snapshot = build_agent_tribe_summary_snapshot(
        "epic",
        [root, main, python_step],
        panel_collapsed=True,
        now=NOW,
    )

    assert snapshot.lane_count == 1
    assert snapshot.nested_count == 0
    assert snapshot.counts.done == 1
    assert [child.identity for child in snapshot.units[0].children] == [
        main.identity,
        python_step.identity,
    ]


def test_finished_agent_session_projects_all_members_to_done() -> None:
    planner = make_agent(
        "build--plan",
        "TALE DONE",
        start_minute=0,
        agent_session="build",
        role="plan",
    )
    coder = make_agent(
        "build--code",
        "TALE DONE",
        start_minute=10,
        agent_session="build",
        role="code",
        parent=planner.raw_suffix,
    )
    planner.followup_agents = [coder]

    snapshot = build_agent_tribe_summary_snapshot(
        "epic",
        [planner, coder],
        panel_collapsed=True,
        now=NOW,
    )

    agent_session = snapshot.units[0]
    assert agent_session.status_counts is None
    assert snapshot.counts.running == 0
    assert snapshot.counts.done == 1
    assert snapshot.lane_count == 1
    assert snapshot.nested_count == 1


def test_reference_tribe_counts_six_lane_statuses_and_eight_nested() -> None:
    agents: list[Agent] = []
    for index in range(4):
        root = make_agent(
            f"session-{index}--plan",
            "WORKING TALE" if index < 2 else "TALE DONE",
            start_minute=index * 5,
            agent_session=f"session-{index}",
            role="plan",
        )
        planner = make_agent(
            f"session-{index}--plan-step",
            "TALE APPROVED",
            start_minute=index * 5,
            agent_session=f"session-{index}",
            role="plan",
            parent=root.raw_suffix,
        )
        planner.agent_session_role = "plan"
        planner.parent_workflow = "ace-run"
        planner.step_type = "agent"
        coder = make_agent(
            f"session-{index}--code",
            "WORKING TALE" if index < 2 else "TALE DONE",
            start_minute=index * 5 + 1,
            agent_session=f"session-{index}",
            role="code",
            parent=root.raw_suffix,
        )
        root.runtime_children = [planner, coder]
        root.followup_agents = [coder]
        agents.extend((root, planner, coder))

    for index in range(2):
        root = make_agent(f"workflow-{index}", "DONE", start_minute=30 + index * 2)
        root.agent_type = AgentType.WORKFLOW
        root.workflow = f"workflow-{index}"
        main = make_agent(
            f"workflow-{index}-main",
            "DONE",
            start_minute=31 + index * 2,
        )
        main.parent_timestamp = root.raw_suffix
        main.parent_workflow = root.workflow
        main.step_type = "agent"
        root.runtime_children = [main]
        agents.extend((root, main))

    snapshot = build_agent_tribe_summary_snapshot(
        None,
        agents,
        panel_collapsed=True,
        now=NOW,
    )

    assert snapshot.session_count == 4
    assert snapshot.lane_count == 6
    assert snapshot.nested_count == 8
    assert snapshot.counts.running == 2
    assert snapshot.counts.done == 4


def test_tribe_and_nested_clan_counts_split_monitoring() -> None:
    watcher = make_agent(
        "research.watcher",
        "WATCHING CI",
        start_minute=0,
        clan="research",
        generation="gen-1",
    )
    watcher.status_bucket = "Running"
    watcher.monitor_start_status = "WATCHING CI"
    watcher.monitor_stop_status = "WATCHED CI"
    watcher.monitor_state = "running"
    busy = make_agent(
        "research.busy",
        "RUNNING",
        start_minute=1,
        clan="research",
        generation="gen-1",
    )
    container = project_clan_tree([watcher, busy])[0]

    snapshot = build_agent_tribe_summary_snapshot(
        "epic", [container], panel_collapsed=False, now=NOW
    )

    assert (snapshot.counts.running, snapshot.counts.monitoring) == (1, 1)
    nested = snapshot.units[0].status_counts
    assert nested is not None
    assert (nested.running, nested.monitoring) == (1, 1)
