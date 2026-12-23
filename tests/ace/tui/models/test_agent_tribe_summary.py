"""Pure tribe-panel summary projection tests."""

from __future__ import annotations

from datetime import datetime

import pytest

import sase.ace.tui.models.tribe_display as tribe_display
from sase.ace.tui.agent_completion import collect_agent_wait_status_maps
from sase.ace.tui.models._agent_tree import project_clan_tree
from sase.ace.tui.models.agent import Agent, AgentType
from sase.ace.tui.models.agent_runner_slots import refresh_runner_slot_context
from sase.ace.tui.models.agent_tribe_summary import (
    build_agent_tribe_summary_snapshot,
    _tribe_panel_identity,
)
from sase.agent.status_buckets import agent_status_bucket
from sase.core.agent_identity_facade import (
    AgentIdentitySnapshot,
    AgentOwnerIdentity,
)

_NOW = datetime(2026, 7, 18, 15, 0, 0)


def _agent(
    name: str,
    status: str,
    *,
    start_minute: int,
    clan: str | None = None,
    generation: str | None = None,
    agent_session: str | None = None,
    role: str | None = None,
    parent: str | None = None,
) -> Agent:
    start = datetime(2026, 7, 18, 14, start_minute, 0)
    return Agent(
        agent_type=AgentType.RUNNING,
        cl_name=name,
        project_file="/tmp/demo.sase",
        status=status,
        start_time=start,
        run_start_time=start,
        stop_time=_NOW if status in {"DONE", "FAILED"} else None,
        raw_suffix=f"suffix-{name}",
        agent_name=name,
        agent_clan=clan,
        agent_clan_generation=generation,
        agent_session=agent_session,
        agent_session_role="root" if role == "plan" else role,
        role_suffix=f"--{role}" if role else None,
        plan_chain_root=role == "plan",
        parent_timestamp=parent,
        model="gpt-5",
    )


def _mixed_roots() -> tuple[list[Agent], dict[str, Agent]]:
    clan_member = _agent(
        "research.failed",
        "FAILED",
        start_minute=0,
        clan="research",
        generation="gen-1",
    )
    clan_member.error_message = "Build failed\nfull diagnostic"
    clan_member.output_variables = {
        "report": {
            "passed": True,
            "files": ["a.py", "b.py"],
        }
    }
    clan_container = project_clan_tree([clan_member])[0]

    agent_session_root = _agent(
        "build--plan",
        "RUNNING",
        start_minute=5,
        agent_session="build",
        role="plan",
    )
    agent_session_child = _agent(
        "build--code",
        "WAITING",
        start_minute=10,
        agent_session="build",
        role="code",
        parent=agent_session_root.raw_suffix,
    )
    agent_session_child.activity = "waiting on review"
    agent_session_root.followup_agents = [agent_session_child]

    standalone = _agent("standalone", "DONE", start_minute=20)
    standalone.step_output = {"meta_release_notes": "ready\nfull notes"}
    return [clan_container, agent_session_root, agent_session_child, standalone], {
        "clan": clan_container,
        "clan_member": clan_member,
        "session": agent_session_root,
        "agent_session_child": agent_session_child,
        "standalone": standalone,
    }


def test_snapshot_preserves_mixed_unit_order_and_aggregates_loaded_rows() -> None:
    roots, rows = _mixed_roots()

    snapshot = build_agent_tribe_summary_snapshot(
        "epic",
        roots,
        panel_collapsed=True,
        unread_ids={rows["standalone"].identity},
        marked_ids={rows["agent_session_child"].identity},
        now=_NOW,
    )

    assert snapshot.container_identity == _tribe_panel_identity("epic")
    assert snapshot.label == "▲ @epic"
    assert snapshot.panel_collapsed is True
    assert [unit.kind for unit in snapshot.units] == ["clan", "session", "agent"]
    assert [unit.label for unit in snapshot.units] == [
        "research",
        "build",
        "standalone",
    ]
    assert snapshot.clan_count == 1
    assert snapshot.session_count == 1
    assert snapshot.lane_count == 3
    assert snapshot.nested_count == 2
    assert snapshot.runtime_span == "1h"
    assert snapshot.counts.failed == 1
    assert snapshot.counts.running == 1
    assert snapshot.counts.unread == 1
    assert snapshot.units[1].is_marked is True
    assert snapshot.units[2].is_unread is True
    assert [child.label for child in snapshot.units[1].children] == ["--code"]
    assert [entry.preview for entry in snapshot.errors] == ["Build failed"]
    assert [entry.name for entry in snapshot.output_variables] == ["report"]
    assert snapshot.output_variables[0].value == {
        "passed": True,
        "files": ["a.py", "b.py"],
    }
    assert [entry.name for entry in snapshot.workflow_variables] == ["Release Notes"]


def test_attention_digest_and_default_identity_use_unit_statuses() -> None:
    roots, _rows = _mixed_roots()
    snapshot = build_agent_tribe_summary_snapshot(
        None,
        roots,
        panel_collapsed=False,
        now=_NOW,
    )

    assert snapshot.label == "⌂ @default"
    assert snapshot.container_identity == ("panel", None)
    assert snapshot.panel_collapsed is False
    assert [(entry.unit_label, entry.preview) for entry in snapshot.attention] == [
        ("research", "Build failed")
    ]


def test_agent_session_unit_counts_and_children_use_concrete_planner_projection() -> (
    None
):
    root = _agent(
        "build--plan",
        "WORKING TALE",
        start_minute=0,
        agent_session="build",
        role="plan",
    )
    planner = _agent(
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
    coder = _agent(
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
        now=_NOW,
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
    implicit = _agent(
        "research.implicit",
        "WAITING",
        start_minute=0,
        clan="research",
        generation="gen-1",
    )
    explicit = _agent(
        "research.explicit",
        "WAITING",
        start_minute=1,
        clan="research",
        generation="gen-1",
    )
    dependency = _agent(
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
        now=_NOW,
    )
    unrelated_dependency = _agent(
        "review.dependency",
        "WAITING",
        start_minute=3,
    )
    unrelated_dependency.waiting_for = ["review.other"]
    unrelated = build_agent_tribe_summary_snapshot(
        "review",
        [unrelated_dependency],
        panel_collapsed=True,
        now=_NOW,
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
    root = _agent("workflow", "DONE", start_minute=0)
    root.agent_type = AgentType.WORKFLOW
    root.workflow = "demo"
    main = _agent("workflow-main", "DONE", start_minute=1)
    main.parent_timestamp = root.raw_suffix
    main.parent_workflow = "demo"
    main.step_type = "agent"
    python_step = _agent("workflow-python", "DONE", start_minute=2)
    python_step.parent_timestamp = root.raw_suffix
    python_step.parent_workflow = "demo"
    python_step.step_type = "python"
    root.runtime_children = [main, python_step]

    snapshot = build_agent_tribe_summary_snapshot(
        "epic",
        [root, main, python_step],
        panel_collapsed=True,
        now=_NOW,
    )

    assert snapshot.lane_count == 1
    assert snapshot.nested_count == 0
    assert snapshot.counts.done == 1
    assert [child.identity for child in snapshot.units[0].children] == [
        main.identity,
        python_step.identity,
    ]


def test_finished_agent_session_projects_all_members_to_done() -> None:
    planner = _agent(
        "build--plan",
        "TALE DONE",
        start_minute=0,
        agent_session="build",
        role="plan",
    )
    coder = _agent(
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
        now=_NOW,
    )

    agent_session = snapshot.units[0]
    assert agent_session.status_counts is None
    assert snapshot.counts.running == 0
    assert snapshot.counts.done == 1
    assert snapshot.lane_count == 1
    assert snapshot.nested_count == 1


def test_machine_qualified_children_compact_against_presented_containers() -> None:
    identity = AgentIdentitySnapshot(
        AgentOwnerIdentity("alice", "athena"),
        ("athena", "zeus"),
    )
    local_clan_member = _agent(
        "athena.research.worker",
        "DONE",
        start_minute=0,
        clan="athena.research",
        generation="local",
    )
    foreign_clan_member = _agent(
        "zeus.review.peer",
        "DONE",
        start_minute=1,
        clan="zeus.review",
        generation="foreign",
    )
    agent_session_root = _agent(
        "athena.build--plan",
        "RUNNING",
        start_minute=2,
        agent_session="athena.build",
        role="plan",
    )
    agent_session_child = _agent(
        "athena.build--code",
        "WAITING",
        start_minute=3,
        agent_session="athena.build",
        role="code",
        parent=agent_session_root.raw_suffix,
    )
    agent_session_root.followup_agents = [agent_session_child]

    projected = project_clan_tree(
        [
            local_clan_member,
            foreign_clan_member,
            agent_session_root,
            agent_session_child,
        ]
    )
    for agent in projected:
        agent.refresh_presented_agent_name(identity)

    snapshot = build_agent_tribe_summary_snapshot(
        "epic",
        projected,
        panel_collapsed=True,
        now=_NOW,
    )

    units = {unit.label: unit for unit in snapshot.units}
    assert [child.label for child in units["research"].children] == [".worker"]
    assert [child.label for child in units["build"].children] == ["--code"]
    assert "zeus.review" in units
    assert [child.label for child in units["zeus.review"].children] == [".peer"]


def test_local_machine_clan_with_agent_session_projects_to_one_presented_unit() -> None:
    identity = AgentIdentitySnapshot(
        AgentOwnerIdentity("alice", "athena"),
        ("athena", "zeus"),
    )
    agent_session_root = _agent(
        "athena.sase-8t.1--plan",
        "RUNNING",
        start_minute=0,
        clan="athena.sase-8t",
        generation="gen",
        agent_session="athena.sase-8t.1",
        role="plan",
    )
    agents = [
        agent_session_root,
        _agent(
            "athena.sase-8t.2",
            "WAITING",
            start_minute=1,
            clan="athena.sase-8t",
            generation="gen",
        ),
        _agent(
            "athena.sase-8t.land",
            "WAITING",
            start_minute=2,
            clan="athena.sase-8t",
            generation="gen",
        ),
    ]
    foreign_agent_session_root = _agent(
        "zeus.review.1--plan",
        "RUNNING",
        start_minute=3,
        clan="zeus.review",
        generation="foreign",
        agent_session="zeus.review.1",
        role="plan",
    )

    for agent in (*agents, foreign_agent_session_root):
        agent.refresh_presented_agent_name(identity)

    assert agent_session_root.presented_clan_reference_name() == "sase-8t"
    assert foreign_agent_session_root.presented_clan_reference_name() == "zeus.review"

    projected = project_clan_tree(agents)
    containers = [agent for agent in projected if agent.is_clan_container]
    assert len(containers) == 1
    assert containers[0].presented_clan_reference_name() == "sase-8t"

    snapshot = build_agent_tribe_summary_snapshot(
        "epic",
        projected,
        panel_collapsed=True,
        now=_NOW,
    )

    assert [unit.label for unit in snapshot.units] == ["sase-8t"]


def test_reference_tribe_counts_six_lane_statuses_and_eight_nested() -> None:
    agents: list[Agent] = []
    for index in range(4):
        root = _agent(
            f"session-{index}--plan",
            "WORKING TALE" if index < 2 else "TALE DONE",
            start_minute=index * 5,
            agent_session=f"session-{index}",
            role="plan",
        )
        planner = _agent(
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
        coder = _agent(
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
        root = _agent(f"workflow-{index}", "DONE", start_minute=30 + index * 2)
        root.agent_type = AgentType.WORKFLOW
        root.workflow = f"workflow-{index}"
        main = _agent(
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
        now=_NOW,
    )

    assert snapshot.session_count == 4
    assert snapshot.lane_count == 6
    assert snapshot.nested_count == 8
    assert snapshot.counts.running == 2
    assert snapshot.counts.done == 4


def test_snapshot_carries_description(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    tribe_display._tribe_displays_for_token.cache_clear()
    monkeypatch.setattr(
        tribe_display,
        "load_merged_config",
        lambda: {
            "ace": {
                "tribes": {
                    "epic": {"description": "Epic phase workers."},
                    "blank": {"icon": "X"},
                }
            }
        },
    )
    monkeypatch.setattr(tribe_display, "current_config_token", lambda: ("test", 1))
    try:
        documented = build_agent_tribe_summary_snapshot(
            "epic", [], panel_collapsed=True, now=_NOW
        )
        missing = build_agent_tribe_summary_snapshot(
            "blank", [], panel_collapsed=True, now=_NOW
        )
        unconfigured = build_agent_tribe_summary_snapshot(
            "unknown", [], panel_collapsed=True, now=_NOW
        )
    finally:
        tribe_display._tribe_displays_for_token.cache_clear()

    assert documented.description == "Epic phase workers."
    assert missing.description == ""
    assert unconfigured.description == ""


def _settled_failed_monitor(name: str, root, *, start_minute: int):
    monitor = _agent(
        name,
        "TESTED",
        start_minute=start_minute,
        clan="research",
        generation="gen-1",
        agent_session="build",
        role="monitor",
        parent=root.raw_suffix,
    )
    monitor.status_bucket = "Failed"
    monitor.monitor_id = f"m-{name}"
    monitor.monitor_state = "failed"
    monitor.monitor_followup_outcome = "launched"
    monitor.stop_time = _NOW
    return monitor


def test_settled_failed_monitor_with_followup_does_not_fail_tribe() -> None:
    from sase.ace.tui.models._agent_status_apply import (
        apply_status_overrides as _apply_status_overrides,
    )

    root = _agent(
        "build--plan",
        "DONE",
        start_minute=0,
        clan="research",
        generation="gen-1",
        agent_session="build",
        role="plan",
    )
    starter = _agent(
        "build--0",
        "DONE",
        start_minute=1,
        clan="research",
        generation="gen-1",
        agent_session="build",
        role="code",
        parent=root.raw_suffix,
    )
    monitor = _settled_failed_monitor("build--mon", root, start_minute=2)
    cont = _agent(
        "build--1",
        "DONE",
        start_minute=3,
        clan="research",
        generation="gen-1",
        agent_session="build",
        role="code",
        parent=root.raw_suffix,
    )
    root.runtime_children = [starter, monitor, cont]
    rows = [root, starter, monitor, cont]
    _apply_status_overrides(rows)
    projected = project_clan_tree(rows)

    snapshot = build_agent_tribe_summary_snapshot(
        "epic",
        projected,
        panel_collapsed=True,
        now=_NOW,
    )

    assert snapshot.status != "FAILED"
    assert snapshot.status_bucket != "Failed"


def test_real_failed_agent_still_fails_tribe() -> None:
    failed = _agent("oops", "FAILED", start_minute=0)

    snapshot = build_agent_tribe_summary_snapshot(
        "epic",
        [failed],
        panel_collapsed=True,
        now=_NOW,
    )

    assert snapshot.status == "FAILED"
    assert snapshot.status_bucket == "Failed"


def test_tribe_and_nested_clan_counts_split_monitoring() -> None:
    watcher = _agent(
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
    busy = _agent(
        "research.busy",
        "RUNNING",
        start_minute=1,
        clan="research",
        generation="gen-1",
    )
    container = project_clan_tree([watcher, busy])[0]

    snapshot = build_agent_tribe_summary_snapshot(
        "epic", [container], panel_collapsed=False, now=_NOW
    )

    assert (snapshot.counts.running, snapshot.counts.monitoring) == (1, 1)
    nested = snapshot.units[0].status_counts
    assert nested is not None
    assert (nested.running, nested.monitoring) == (1, 1)


def _research_clan(*members: tuple[str, str]) -> list[Agent]:
    return project_clan_tree(
        [
            _agent(
                f"research.{name}",
                status,
                start_minute=minute,
                clan="research",
                generation="gen-1",
            )
            for minute, (name, status) in enumerate(members)
        ]
    )


@pytest.mark.parametrize("sibling", ["DONE", "RUNNING", "FAILED"])
def test_clan_with_lone_hijacked_member_is_stopped_on_every_surface(
    sibling: str,
) -> None:
    rows = _research_clan(("held", "HIJACKED"), ("other", sibling))
    clan = rows[0]

    snapshot = build_agent_tribe_summary_snapshot(
        "epic", rows, panel_collapsed=True, now=_NOW
    )

    assert (clan.status, agent_status_bucket(clan)) == ("HIJACKED", "Stopped")
    unit = snapshot.units[0]
    assert (unit.status, unit.status_bucket) == ("HIJACKED", "Stopped")
    assert (snapshot.status, snapshot.status_bucket) == ("HIJACKED", "Stopped")
    assert collect_agent_wait_status_maps(rows).buckets["research"] == "Stopped"


@pytest.mark.parametrize("label", ["QUESTION", "WAITING INPUT"])
def test_clan_live_monitor_label_stays_running_on_every_surface(label: str) -> None:
    rows = _research_clan(("monitor", label), ("other", "DONE"))
    monitor = next(row for row in rows if row.agent_name == "research.monitor")
    monitor.status_bucket = "Running"
    monitor.monitor_start_status = label
    monitor.monitor_stop_status = "ANSWERED"
    monitor.monitor_state = "running"
    rows = project_clan_tree(rows)

    snapshot = build_agent_tribe_summary_snapshot(
        "epic", rows, panel_collapsed=True, now=_NOW
    )

    assert agent_status_bucket(rows[0]) == "Running"
    assert snapshot.units[0].status_bucket == "Running"
    assert (snapshot.status, snapshot.status_bucket) == ("RUNNING", "Running")
    assert collect_agent_wait_status_maps(rows).buckets["research"] == "Running"
