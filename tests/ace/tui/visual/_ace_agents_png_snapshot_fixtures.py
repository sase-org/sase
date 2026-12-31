"""Agent fixtures shared by Agents-tab PNG visual snapshot tests."""

from __future__ import annotations

from datetime import datetime

from sase.ace.tui.models.agent import Agent, AgentType
from sase.ace.tui.models._agent_status_apply import (
    apply_status_overrides as _apply_status_overrides,
)


def plan_handoff_status_agents() -> list[Agent]:
    return [
        Agent(
            agent_type=AgentType.RUNNING,
            cl_name="visual-plan-approved",
            project_file="/workspace/sase/visual_project.sase",
            status="PLAN APPROVED",
            start_time=datetime(2026, 5, 9, 10, 0, 0),
            raw_suffix="20260509-100000-plan-approved",
            agent_name="plan.approved",
        ),
        Agent(
            agent_type=AgentType.RUNNING,
            cl_name="visual-tale-approved",
            project_file="/workspace/sase/visual_project.sase",
            status="TALE APPROVED",
            start_time=datetime(2026, 5, 9, 10, 1, 0),
            raw_suffix="20260509-100100-tale-approved",
            agent_name="tale.approved",
        ),
        Agent(
            agent_type=AgentType.RUNNING,
            cl_name="visual-working-plan",
            project_file="/workspace/sase/visual_project.sase",
            status="WORKING PLAN",
            start_time=datetime(2026, 5, 9, 10, 2, 0),
            raw_suffix="20260509-100200-working-plan",
            agent_name="working.plan",
        ),
        Agent(
            agent_type=AgentType.RUNNING,
            cl_name="visual-working-tale",
            project_file="/workspace/sase/visual_project.sase",
            status="WORKING TALE",
            start_time=datetime(2026, 5, 9, 10, 3, 0),
            raw_suffix="20260509-100300-working-tale",
            agent_name="working.tale",
        ),
    ]


def group_lane_collapse_precedence_agents() -> list[Agent]:
    """Return three Running lanes with workflow and session descendants."""
    project_file = "/workspace/sase/visual_project.sase"
    started = datetime(2026, 7, 22, 7, 0, 0)

    def workflow_lane(name: str, minute: int) -> tuple[Agent, Agent, Agent]:
        fold_key = f"2026072207{minute:02d}00"
        root = Agent(
            agent_type=AgentType.WORKFLOW,
            cl_name=f"visual-{name}",
            project_file=project_file,
            status="RUNNING",
            start_time=started.replace(minute=minute),
            raw_suffix=fold_key,
            agent_name=name,
            workflow=f"{name}-workflow",
            llm_provider="codex",
            model="gpt-5",
        )
        agent_step = Agent(
            agent_type=AgentType.WORKFLOW,
            cl_name=f"{name}-agent-step",
            project_file=project_file,
            status="RUNNING",
            start_time=root.start_time,
            raw_suffix=fold_key,
            parent_timestamp=fold_key,
            parent_workflow=root.workflow,
            step_name="implement",
            step_type="agent",
        )
        hidden_step = Agent(
            agent_type=AgentType.WORKFLOW,
            cl_name=f"{name}-prepare-step",
            project_file=project_file,
            status="DONE",
            start_time=root.start_time,
            raw_suffix=fold_key,
            parent_timestamp=fold_key,
            parent_workflow=root.workflow,
            step_name="prepare",
            step_type="python",
            is_hidden_step=True,
            is_pre_prompt_step=True,
        )
        root.runtime_children.extend([agent_step, hidden_step])
        return root, agent_step, hidden_step

    hu = workflow_lane("hu", 0)
    ht = workflow_lane("ht", 1)

    hs_root = Agent(
        agent_type=AgentType.RUNNING,
        cl_name="visual-hs",
        project_file=project_file,
        status="RUNNING",
        start_time=started.replace(minute=2),
        raw_suffix="20260722070200",
        agent_name="hs",
        agent_session="hs",
        agent_session_role="root",
        plan_chain_root=True,
        llm_provider="codex",
        model="gpt-5",
    )
    hs_member = Agent(
        agent_type=AgentType.RUNNING,
        cl_name="visual-hs-code",
        project_file=project_file,
        status="RUNNING",
        start_time=started.replace(minute=3),
        raw_suffix="20260722070300",
        parent_timestamp=hs_root.raw_suffix,
        agent_name="hs--code",
        agent_session="hs",
        agent_session_role="code",
        llm_provider="codex",
        model="gpt-5",
    )
    hs_root.followup_agents.append(hs_member)
    hs_root.runtime_children.append(hs_member)
    return [*hu, *ht, hs_root, hs_member]


def runner_slot_wait_agents() -> list[Agent]:
    return [
        Agent(
            agent_type=AgentType.RUNNING,
            cl_name="visual-drain-barrier",
            project_file="/workspace/sase/visual_project.sase",
            status="WAITING",
            start_time=datetime(2026, 7, 12, 12, 1, 0),
            raw_suffix="20260712120100",
            artifacts_dir="/workspace/sase/artifacts/ace-run/20260712120100",
            agent_name="drain-barrier",
            pid=4102,
            wait_runners=0,
            wait_runners_explicit=True,
            slot_requested_at="2026-07-12T16:01:00Z",
            runner_slots_in_use=0,
            runner_slot_queue_position=2,
            runner_slot_queue_size=2,
            llm_provider="codex",
            model="gpt-5",
        ),
        Agent(
            agent_type=AgentType.RUNNING,
            cl_name="visual-global-cap",
            project_file="/workspace/sase/visual_project.sase",
            status="WAITING",
            start_time=datetime(2026, 7, 12, 12, 0, 0),
            raw_suffix="20260712120000",
            artifacts_dir="/workspace/sase/artifacts/ace-run/20260712120000",
            agent_name="global-cap",
            pid=4101,
            wait_runners=9,
            wait_runners_explicit=False,
            slot_requested_at="2026-07-12T16:00:00Z",
            runner_slots_in_use=0,
            runner_slot_queue_position=1,
            runner_slot_queue_size=2,
            llm_provider="claude",
            model="sonnet",
        ),
        Agent(
            agent_type=AgentType.RUNNING,
            cl_name="visual-dependency-wait",
            project_file="/workspace/sase/visual_project.sase",
            status="WAITING",
            start_time=datetime(2026, 7, 12, 11, 59, 0),
            raw_suffix="20260712115900",
            artifacts_dir="/workspace/sase/artifacts/ace-run/20260712115900",
            agent_name="dependency-wait",
            pid=4103,
            waiting_for=["visual-upstream"],
            llm_provider="qwen",
            model="qwen3-coder",
        ),
    ]


def reserved_tribe_wait_agents() -> list[Agent]:
    return [
        Agent(
            agent_type=AgentType.RUNNING,
            cl_name="visual-reswait",
            project_file="/workspace/sase/visual_project.sase",
            status="WAITING",
            start_time=datetime(2026, 7, 28, 12, 0, 0),
            raw_suffix="20260728120000",
            artifacts_dir="/workspace/sase/artifacts/ace-run/20260728120000",
            agent_name="reswait",
            pid=4301,
            waiting_for=["@default"],
            llm_provider="codex",
            model="gpt-5",
        ),
    ]


def runner_slot_queue_window_agents() -> list[Agent]:
    """Return a long queue with both ladder gaps and visible ordering clues."""
    rows: list[Agent] = []
    for rank in range(1, 10):
        name = (
            "drain-barrier"
            if rank == 1
            else ("queue-middle" if rank == 6 else f"waiter-{rank:02d}")
        )
        rows.append(
            Agent(
                agent_type=AgentType.RUNNING,
                cl_name=f"visual-queue-{rank:02d}",
                project_file="/workspace/sase/visual_project.sase",
                status="WAITING",
                start_time=datetime(2026, 7, 25, 12, rank, 0),
                raw_suffix=f"2026072512{rank:02d}00",
                artifacts_dir=(
                    f"/workspace/sase/artifacts/ace-run/2026072512{rank:02d}00"
                ),
                agent_name=name,
                pid=4200 + rank,
                wait_runners=0 if rank == 1 else 9,
                wait_runners_explicit=rank == 1,
                wait_priority=1 if rank == 1 else None,
                wait_priority_explicit=rank == 1,
                slot_requested_at=f"2026-07-25T16:{rank:02d}:00Z",
                llm_provider="codex",
                model="gpt-5",
            )
        )
    return rows


def multiplier_queue_agents() -> list[Agent]:
    """Return 16 occupied units, then two ``0.6x`` waiters and a fixed ``c3``."""
    rows = [
        Agent(
            agent_type=AgentType.RUNNING,
            cl_name=f"visual-multiplier-busy-{index}",
            project_file="/workspace/sase/visual_project.sase",
            status="RUNNING",
            start_time=datetime(2026, 7, 30, 12, index, 0),
            run_start_time=datetime(2026, 7, 30, 12, index, 0),
            raw_suffix=f"202607301200{index:02d}",
            artifacts_dir=f"/workspace/sase/artifacts/ace-run/202607301200{index:02d}",
            agent_name=f"busy-{index}",
            pid=5100 + index,
            queue_weight=weight,
            queue_weight_explicit=True,
            llm_provider="codex",
            model="gpt-5",
        )
        for index, weight in enumerate((8.0, 6.0, 2.0))
    ]
    budgets: tuple[tuple[str, int | None, float | None], ...] = (
        ("scaled-first", None, 0.6),
        ("fixed-three", 3, None),
        ("scaled-second", None, 0.6),
    )
    for index, (name, capacity, multiplier) in enumerate(budgets):
        rows.append(
            Agent(
                agent_type=AgentType.RUNNING,
                cl_name=f"visual-multiplier-{name}",
                project_file="/workspace/sase/visual_project.sase",
                status="WAITING",
                start_time=datetime(2026, 7, 30, 12, 4 + index, 0),
                raw_suffix=f"202607301204{index:02d}",
                artifacts_dir=(
                    f"/workspace/sase/artifacts/ace-run/202607301204{index:02d}"
                ),
                agent_name=name,
                pid=5110 + index,
                queue_capacity=capacity,
                queue_capacity_explicit=True,
                queue_capacity_multiplier=multiplier,
                slot_requested_at=f"2026-07-30T16:{4 + index:02d}:00Z",
                llm_provider="codex",
                model="gpt-5",
            )
        )
    return rows


def queued_session_turn_agents() -> list[Agent]:
    """Return 23 units in use, a small waiter, and a session whose coder waits."""
    from sase.ace.tui.models._agent_status_apply import apply_status_overrides

    def row(name: str, minute: int, **fields: object) -> Agent:
        stamp = f"2026123010{minute:02d}00"
        values: dict[str, object] = {
            "agent_type": AgentType.RUNNING,
            "cl_name": f"visual-{name}",
            "project_file": "/workspace/sase/visual_project.sase",
            "status": "WAITING",
            "start_time": datetime(2026, 12, 30, 10, minute, 0),
            "raw_suffix": stamp,
            "artifacts_dir": f"/workspace/sase/artifacts/ace-run/{stamp}",
            "agent_name": name,
            "pid": 6200 + minute,
            "llm_provider": "claude",
            "model": "opus",
            **fields,
        }
        return Agent(**values)  # type: ignore[arg-type]

    busy = [
        row(
            f"busy-{index}",
            index,
            status="RUNNING",
            run_start_time=datetime(2026, 12, 30, 10, index, 0),
            queue_weight=weight,
            queue_weight_explicit=True,
        )
        for index, weight in enumerate((12.0, 8.0, 3.0))
    ]
    small = row(
        "small-waiter",
        4,
        queue_capacity=22,
        queue_capacity_explicit=True,
        slot_requested_at="2026-12-30T17:20:00Z",
    )
    root = row(
        "queue-field--plan",
        5,
        status="DONE",
        pid=None,
        agent_session="queue-field",
        agent_session_role="root",
        plan_chain_root=True,
        stop_time=datetime(2026, 12, 30, 10, 0, 30),
    )
    coder = row(
        "queue-field--code",
        6,
        agent_session="queue-field",
        agent_session_role="code",
        parent_timestamp=root.raw_suffix,
        queue_weight=4.0,
        queue_weight_explicit=True,
        queue_capacity=16,
        queue_capacity_explicit=True,
        slot_requested_at="2026-12-30T15:01:00Z",
    )
    rows = [*busy, small, root, coder]
    apply_status_overrides(rows)
    return rows


def weighted_runner_capacity_agents() -> list[Agent]:
    """Return weighted capacity rows covering sessions, terminals, and waiters."""
    project_file = "/workspace/sase/visual_project.sase"
    root_started = datetime(2026, 7, 30, 12, 0, 0)
    default_started = datetime(2026, 7, 30, 12, 1, 0)
    root = Agent(
        agent_type=AgentType.RUNNING,
        cl_name="visual-weighted-family",
        project_file=project_file,
        status="RUNNING",
        start_time=root_started,
        run_start_time=root_started,
        raw_suffix="20260730120000",
        artifacts_dir="/workspace/sase/artifacts/ace-run/20260730120000",
        agent_name="weighted-family",
        agent_session="weighted-family",
        agent_session_role="root",
        plan_chain_root=True,
        pid=5001,
        queue_weight=2.0,
        queue_weight_explicit=True,
        llm_provider="codex",
        model="gpt-5",
    )
    serial_child = Agent(
        agent_type=AgentType.RUNNING,
        cl_name="visual-weighted-family--code",
        project_file=project_file,
        status="RUNNING",
        start_time=datetime(2026, 7, 30, 12, 2, 0),
        run_start_time=datetime(2026, 7, 30, 12, 2, 0),
        raw_suffix="20260730120200",
        artifacts_dir="/workspace/sase/artifacts/ace-run/20260730120200",
        parent_timestamp=root.raw_suffix,
        agent_name="weighted-family--code",
        agent_session="weighted-family",
        agent_session_role="code",
        pid=5002,
        queue_weight=2.0,
        llm_provider="codex",
        model="gpt-5",
    )
    gate_child = Agent(
        agent_type=AgentType.RUNNING,
        cl_name="visual-weighted-family--gate",
        project_file=project_file,
        status="WAITING INPUT",
        start_time=datetime(2026, 7, 30, 12, 3, 0),
        raw_suffix="20260730120300",
        artifacts_dir="/workspace/sase/artifacts/ace-run/20260730120300",
        parent_timestamp=root.raw_suffix,
        agent_name="weighted-family--gate",
        agent_session="weighted-family",
        agent_session_role="gate",
        gate_id="weighted-family-gate",
        queue_weight=2.0,
        queue_weight_explicit=True,
        llm_provider="codex",
        model="gpt-5",
    )
    default_running = Agent(
        agent_type=AgentType.RUNNING,
        cl_name="visual-default-capacity",
        project_file=project_file,
        status="RUNNING",
        start_time=default_started,
        run_start_time=default_started,
        raw_suffix="20260730120100",
        artifacts_dir="/workspace/sase/artifacts/ace-run/20260730120100",
        agent_name="default-capacity",
        pid=5003,
        queue_weight=1.0,
        queue_weight_explicit=True,
        llm_provider="qwen",
        model="qwen3-coder",
    )
    done_weighted = Agent(
        agent_type=AgentType.RUNNING,
        cl_name="visual-done-heavy",
        project_file=project_file,
        status="DONE",
        start_time=datetime(2026, 7, 30, 11, 50, 0),
        stop_time=datetime(2026, 7, 30, 11, 58, 0),
        raw_suffix="20260730115000",
        artifacts_dir="/workspace/sase/artifacts/ace-run/20260730115000",
        agent_name="done-heavy",
        queue_weight=2.0,
        queue_weight_explicit=True,
        llm_provider="claude",
        model="sonnet",
    )
    light_waiter = Agent(
        agent_type=AgentType.RUNNING,
        cl_name="visual-light-queue",
        project_file=project_file,
        status="WAITING",
        start_time=datetime(2026, 7, 30, 12, 4, 0),
        raw_suffix="20260730120400",
        artifacts_dir="/workspace/sase/artifacts/ace-run/20260730120400",
        agent_name="light-queue",
        pid=5004,
        slot_requested_at="2026-07-30T16:04:00Z",
        queue_weight=0.25,
        queue_weight_explicit=True,
        llm_provider="codex",
        model="gpt-5-mini",
    )
    heavy_waiter = Agent(
        agent_type=AgentType.RUNNING,
        cl_name="visual-heavy-queue",
        project_file=project_file,
        status="WAITING",
        start_time=datetime(2026, 7, 30, 12, 5, 0),
        raw_suffix="20260730120500",
        artifacts_dir="/workspace/sase/artifacts/ace-run/20260730120500",
        agent_name="heavy-queue",
        pid=5005,
        slot_requested_at="2026-07-30T16:05:00Z",
        wait_priority=3,
        wait_priority_explicit=True,
        queue_weight=2.0,
        queue_weight_explicit=True,
        llm_provider="claude",
        model="sonnet",
    )
    root.followup_agents.extend([serial_child, gate_child])
    root.runtime_children.extend([serial_child, gate_child])
    return [
        root,
        serial_child,
        gate_child,
        default_running,
        light_waiter,
        heavy_waiter,
        done_weighted,
    ]


def capacity_budget_accent_agents() -> list[Agent]:
    """Return an occupant, a quiet c1 waiter, and a gold c100 bypass admit.

    Under a global limit of 1, the occupant alone already saturates the
    limit; the explicit capacity=100 launch is admitted anyway (an authored
    budget replaces the global limit for its own admission), pushing
    occupancy over the limit for the header's pressure accent.
    """
    project_file = "/workspace/sase/visual_project.sase"
    occupant = Agent(
        agent_type=AgentType.RUNNING,
        cl_name="visual-capacity-occupant",
        project_file=project_file,
        status="RUNNING",
        start_time=datetime(2026, 8, 3, 9, 0, 0),
        run_start_time=datetime(2026, 8, 3, 9, 0, 0),
        raw_suffix="20260803090000",
        artifacts_dir="/workspace/sase/artifacts/ace-run/20260803090000",
        agent_name="capacity-occupant",
        pid=6001,
        llm_provider="claude",
        model="sonnet",
    )
    quiet_waiter = Agent(
        agent_type=AgentType.RUNNING,
        cl_name="visual-capacity-quiet",
        project_file=project_file,
        status="WAITING",
        start_time=datetime(2026, 8, 3, 9, 1, 0),
        raw_suffix="20260803090100",
        artifacts_dir="/workspace/sase/artifacts/ace-run/20260803090100",
        agent_name="capacity-quiet",
        pid=6002,
        slot_requested_at="2026-08-03T13:01:00Z",
        wait_runners=1,
        wait_runners_explicit=True,
        runner_effective_limit=1.0,
        llm_provider="codex",
        model="gpt-5-mini",
    )
    gold_admitted = Agent(
        agent_type=AgentType.RUNNING,
        cl_name="visual-capacity-gold",
        project_file=project_file,
        status="RUNNING",
        start_time=datetime(2026, 8, 3, 9, 2, 0),
        run_start_time=datetime(2026, 8, 3, 9, 2, 0),
        raw_suffix="20260803090200",
        artifacts_dir="/workspace/sase/artifacts/ace-run/20260803090200",
        agent_name="capacity-gold",
        pid=6003,
        wait_runners=100,
        wait_runners_explicit=True,
        runner_effective_limit=1.0,
        llm_provider="qwen",
        model="qwen3-coder",
    )
    return [occupant, quiet_waiter, gold_admitted]


def output_variable_agent_session_agents() -> list[Agent]:
    parent = Agent(
        agent_type=AgentType.RUNNING,
        cl_name="visual-output-vars",
        project_file="/workspace/sase/visual_project.sase",
        status="DONE",
        start_time=datetime(2026, 7, 8, 9, 0, 0),
        stop_time=datetime(2026, 7, 8, 9, 9, 0),
        raw_suffix="20260708090000",
        role_suffix="--plan",
        agent_name="visual-output-vars",
        agent_session="visual-output-vars",
        agent_session_role="root",
        plan_chain_root=True,
        llm_provider="codex",
        model="gpt-5",
    )
    coder = Agent(
        agent_type=AgentType.RUNNING,
        cl_name="visual-output-vars--code",
        project_file="/workspace/sase/visual_project.sase",
        status="DONE",
        start_time=datetime(2026, 7, 8, 9, 1, 0),
        stop_time=datetime(2026, 7, 8, 9, 7, 0),
        raw_suffix="20260708090100",
        parent_timestamp=parent.raw_suffix,
        role_suffix="--code",
        agent_name="visual-output-vars--code",
        agent_session="visual-output-vars",
        agent_session_role="code",
        output_variables={
            "build_report": "/workspace/sase/out/build-report.md",
            "summary": "tests passed\ncoverage updated",
        },
        llm_provider="codex",
        model="gpt-5",
    )
    continuation = Agent(
        agent_type=AgentType.RUNNING,
        cl_name="visual-output-vars--1",
        project_file="/workspace/sase/visual_project.sase",
        status="DONE",
        start_time=datetime(2026, 7, 8, 9, 3, 0),
        stop_time=datetime(2026, 7, 8, 9, 5, 0),
        raw_suffix="20260708090300",
        parent_timestamp=parent.raw_suffix,
        role_suffix="--1",
        agent_name="visual-output-vars--1",
        agent_session="visual-output-vars",
        agent_session_role="review",
        output_variables={
            "answer_path": "/workspace/sase/out/user-answer.md",
            "summary": "approval captured",
        },
        llm_provider="codex",
        model="gpt-5",
    )
    rows = [parent, coder, continuation]
    _apply_status_overrides(rows)
    return rows
