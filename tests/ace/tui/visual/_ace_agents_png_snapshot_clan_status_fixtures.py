"""Clan runtime, monitor, queue, and failure fixtures for Agents-tab PNG snapshots."""

from __future__ import annotations

from datetime import datetime

from sase.ace.tui.models._agent_ordering import sort_and_reorder
from sase.ace.tui.models._agent_status_apply import apply_status_overrides
from sase.ace.tui.models.agent import Agent, AgentType
from sase.core.agent_scan_wire_markers import (
    FinalizerStatusInstanceWire,
    FinalizerStatusSummaryWire,
)
from sase.monitor_state import MONITOR_HELD_STATE, NOT_ADOPTED_STATUS


def running_clan_runtime_agents() -> list[Agent]:
    """Return a clan with two running lanes -- one a session -- and one settled.

    ``solo`` and the session lane are both live at snapshot time with
    different run starts, so the clan's live suffix carries the lower of
    the two. The session lane has a settled ``agent_session_review`` turn in
    addition to the running ``agent_session_coder`` turn, so the session's
    total runtime diverges from the coder's own runtime -- this is what makes
    the clan lane's contribution (the session *total*) distinguishable from the
    bug this fixture regression-tests (the coder's own runtime).
    ``settled`` is finished and contributes nothing.
    """
    generation = "20260719090000"
    solo = Agent(
        agent_type=AgentType.RUNNING,
        cl_name="visual-runtime-clan-solo",
        project_file="/workspace/sase/visual_project.sase",
        status="RUNNING",
        start_time=datetime(2026, 7, 19, 9, 0, 0),
        run_start_time=datetime(2026, 7, 19, 9, 0, 0),
        raw_suffix="20260719090000-solo",
        agent_name="runtime-clan.solo",
        agent_clan="runtime-clan",
        agent_clan_generation=generation,
        tribe="epic",
        llm_provider="codex",
        model="gpt-5",
    )
    agent_session_root = Agent(
        agent_type=AgentType.RUNNING,
        cl_name="visual-runtime-clan-family",
        project_file="/workspace/sase/visual_project.sase",
        status="DONE",
        start_time=datetime(2026, 7, 19, 9, 5, 0),
        run_start_time=datetime(2026, 7, 19, 9, 5, 0),
        stop_time=datetime(2026, 7, 19, 9, 6, 0),
        raw_suffix="20260719090500-family",
        agent_name="runtime-clan.family--0",
        agent_session="runtime-clan.family",
        agent_session_role="root",
        role_suffix="--0",
        agent_clan="runtime-clan",
        agent_clan_generation=generation,
        tribe="epic",
        llm_provider="codex",
        model="gpt-5",
    )
    agent_session_review = Agent(
        agent_type=AgentType.RUNNING,
        cl_name="visual-runtime-clan-family-review",
        project_file="/workspace/sase/visual_project.sase",
        status="DONE",
        start_time=datetime(2026, 7, 19, 9, 6, 0),
        run_start_time=datetime(2026, 7, 19, 9, 6, 0),
        stop_time=datetime(2026, 7, 19, 9, 9, 0),
        raw_suffix="20260719090600-family-review",
        parent_timestamp=agent_session_root.raw_suffix,
        role_suffix="--review",
        agent_name="runtime-clan.family--review",
        agent_session="runtime-clan.family",
        agent_session_role="review",
        agent_clan="runtime-clan",
        agent_clan_generation=generation,
        llm_provider="codex",
        model="gpt-5",
    )
    agent_session_coder = Agent(
        agent_type=AgentType.RUNNING,
        cl_name="visual-runtime-clan-family-code",
        project_file="/workspace/sase/visual_project.sase",
        status="RUNNING",
        start_time=datetime(2026, 7, 19, 9, 10, 0),
        run_start_time=datetime(2026, 7, 19, 9, 10, 0),
        raw_suffix="20260719091000-family-code",
        parent_timestamp=agent_session_root.raw_suffix,
        role_suffix="--code",
        agent_name="runtime-clan.family--code",
        agent_session="runtime-clan.family",
        agent_session_role="code",
        agent_clan="runtime-clan",
        agent_clan_generation=generation,
        llm_provider="codex",
        model="gpt-5",
    )
    settled = Agent(
        agent_type=AgentType.RUNNING,
        cl_name="visual-runtime-clan-settled",
        project_file="/workspace/sase/visual_project.sase",
        status="DONE",
        start_time=datetime(2026, 7, 19, 9, 15, 0),
        run_start_time=datetime(2026, 7, 19, 9, 15, 0),
        stop_time=datetime(2026, 7, 19, 9, 20, 0),
        raw_suffix="20260719091500-settled",
        agent_name="runtime-clan.settled",
        agent_clan="runtime-clan",
        agent_clan_generation=generation,
        tribe="epic",
        llm_provider="gemini",
        model="gemini-pro",
    )
    return sort_and_reorder(
        [solo, agent_session_root, agent_session_review, agent_session_coder, settled],
        [],
    )


def running_and_monitoring_agents() -> list[Agent]:
    """Return a mixed clan and standalone agents, some only watching a monitor.

    Two agents do work and three only wait on a live monitor, so the header,
    panel title, clan chip, and project banner each show both counts at once.
    """
    generation = "20261222090000"

    def row(name: str, minute: int, *, clan: bool, watching: bool = False) -> Agent:
        started = datetime(2026, 12, 22, 9, minute, 0)
        agent = Agent(
            agent_type=AgentType.RUNNING,
            cl_name=f"visual-watch-{name}",
            project_file="/workspace/sase/visual_project.sase",
            status="WATCHING CI" if watching else "RUNNING",
            start_time=started,
            run_start_time=started,
            raw_suffix=f"202612220900{minute:02d}-{name}",
            agent_name=f"release.{name}" if clan else name,
            agent_clan="release" if clan else None,
            agent_clan_generation=generation if clan else None,
            tribe="epic",
            llm_provider="codex",
            model="gpt-5",
        )
        if watching:
            agent.status_bucket = "Running"
            agent.monitor_start_status = "WATCHING CI"
            agent.monitor_stop_status = "WATCHED CI"
            agent.monitor_state = "running"
        return agent

    return sort_and_reorder(
        [
            row("build", 0, clan=True),
            row("verify", 5, clan=True, watching=True),
            row("publish", 10, clan=True, watching=True),
            row("docs", 15, clan=False),
            row("audit", 20, clan=False, watching=True),
        ],
        [],
    )


def clan_queue_budget_agents() -> list[Agent]:
    """Three running clans with uniform, over-limit and mixed budgets."""
    rows = []
    for minute, (clan, role, capacity) in enumerate(
        (
            ("mixed", "build", 5),
            ("mixed", "test", 7),
            ("large", "audit", 9),
            ("batch", "lint", 5),
            ("batch", "test", 5),
        )
    ):
        start = datetime(2026, 7, 24, 12, minute)
        stamp = start.strftime("%Y%m%d%H%M%S")
        rows.append(
            Agent(
                agent_type=AgentType.RUNNING,
                cl_name=f"visual-{clan}-{role}",
                project_file="/workspace/sase/visual_project.sase",
                status="RUNNING",
                start_time=start,
                run_start_time=start,
                raw_suffix=stamp,
                artifacts_dir=f"/workspace/sase/artifacts/ace-run/{stamp}",
                agent_name=f"{clan}.{role}",
                agent_clan=clan,
                agent_clan_generation="20260724120000",
                tribe="epic",
                pid=4100 + minute,
                queue_capacity=capacity,
                queue_capacity_explicit=True,
                llm_provider="codex",
                model="gpt-5",
            )
        )
    return sort_and_reorder(rows, [])


def queued_clan_agents() -> list[Agent]:
    """Return a clan with one global-cap wait and one explicit barrier."""
    generation = "20260724120000"

    def waiter(
        name: str,
        minute: int,
        *,
        explicit: bool,
        threshold: int,
    ) -> Agent:
        return Agent(
            agent_type=AgentType.RUNNING,
            cl_name=f"visual-{name}",
            project_file="/workspace/sase/visual_project.sase",
            status="WAITING",
            start_time=datetime(2026, 7, 24, 12, minute, 0),
            raw_suffix=f"2026072412{minute:02d}00-{name}",
            artifacts_dir=(
                f"/workspace/sase/artifacts/ace-run/2026072412{minute:02d}00-{name}"
            ),
            agent_name=f"queue-demo.{name}",
            agent_clan="queue-demo",
            agent_clan_generation=generation,
            tribe="epic",
            pid=4200 + minute,
            wait_runners=threshold,
            wait_runners_explicit=explicit,
            slot_requested_at=f"2026-07-24T16:{minute:02d}:00Z",
            llm_provider="codex",
            model="gpt-5",
        )

    return sort_and_reorder(
        [
            waiter("global-cap", 0, explicit=False, threshold=9),
            waiter("drain-barrier", 1, explicit=True, threshold=0),
        ],
        [],
    )


def failed_clan_incident_agents() -> list[Agent]:
    """Incident-shaped clan: failed session, held monitor, blocked waiter."""
    generation = "20261122120000"
    project = "/workspace/sase/visual_project.sase"
    started = datetime(2026, 11, 22, 12, 0, 0)
    failed_start = datetime(2026, 11, 22, 12, 0, 0)
    failed_stop = datetime(2026, 11, 22, 12, 8, 32)

    root = Agent(
        agent_type=AgentType.RUNNING,
        cl_name="visual-research-8",
        project_file=project,
        status="DONE",
        start_time=started,
        run_start_time=started,
        stop_time=failed_stop,
        raw_suffix="20261122120000-8",
        agent_name="research.8",
        agent_clan="research",
        agent_clan_generation=generation,
        agent_session="research.8",
        agent_session_role="root",
        role_suffix="--plan",
        plan_chain_root=True,
        tribe="epic",
        llm_provider="codex",
        model="gpt-5",
    )
    failed = Agent(
        agent_type=AgentType.RUNNING,
        cl_name="visual-research-8-1",
        project_file=project,
        status="FAILED",
        status_bucket="Failed",
        start_time=failed_start,
        run_start_time=failed_start,
        stop_time=failed_stop,
        raw_suffix="20261122120000-8-1",
        parent_timestamp=root.raw_suffix,
        agent_name="research.8--1",
        agent_clan="research",
        agent_clan_generation=generation,
        agent_session="research.8",
        agent_session_role="attempt",
        role_suffix="--1",
        llm_provider="codex",
        model="gpt-5",
    )
    failed.finalizer_status = FinalizerStatusSummaryWire(
        phase="complete",
        status="failed",
        instances=[FinalizerStatusInstanceWire(id="commit", status="failed")],
    )
    held = Agent(
        agent_type=AgentType.RUNNING,
        cl_name="visual-research-8-mon",
        project_file=project,
        status=NOT_ADOPTED_STATUS,
        status_bucket="Failed",
        start_time=datetime(2026, 11, 22, 12, 8, 40),
        run_start_time=datetime(2026, 11, 22, 12, 8, 40),
        raw_suffix="20261122120840-8-mon",
        parent_timestamp=failed.raw_suffix,
        agent_name="research.8--mon-0",
        agent_clan="research",
        agent_clan_generation=generation,
        agent_session="research.8",
        agent_session_role="monitor",
        role_suffix="--mon-0",
        monitor_id="m-held",
        monitor_state=MONITOR_HELD_STATE,
        monitor_label="just check",
        monitor_command="just check",
        monitor_start_status="MONITORING",
    )
    waiter = Agent(
        agent_type=AgentType.RUNNING,
        cl_name="visual-research-waiter",
        project_file=project,
        status="WAITING",
        status_bucket="Waiting",
        start_time=datetime(2026, 11, 22, 12, 9, 0),
        raw_suffix="20261122120900-waiter",
        agent_name="research.waiter",
        agent_clan="research",
        agent_clan_generation=generation,
        agent_session="research.waiter",
        agent_session_role="root",
        tribe="epic",
        llm_provider="codex",
        model="gpt-5",
    )
    waiter.waiting_for = ["research.8"]
    done = Agent(
        agent_type=AgentType.RUNNING,
        cl_name="visual-research-done",
        project_file=project,
        status="DONE",
        start_time=started,
        run_start_time=started,
        stop_time=datetime(2026, 11, 22, 12, 4, 0),
        raw_suffix="20261122120000-done",
        agent_name="research.done",
        agent_clan="research",
        agent_clan_generation=generation,
        agent_session="research.done",
        agent_session_role="root",
        tribe="epic",
        llm_provider="codex",
        model="gpt-5",
    )
    failed.runtime_children = [held]
    root.runtime_children = [failed]
    rows = [root, failed, held, waiter, done]
    apply_status_overrides(rows)
    return sort_and_reorder(rows, [])
