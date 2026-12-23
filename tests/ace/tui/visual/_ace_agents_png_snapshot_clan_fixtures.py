"""Clan fixtures shared by Agents-tab PNG visual snapshot tests."""

from __future__ import annotations

from datetime import datetime, timedelta

from sase.ace.tui.models._agent_ordering import sort_and_reorder
from sase.ace.tui.models._agent_status_apply import apply_status_overrides
from sase.ace.tui.models.agent import Agent, AgentType
from sase.core.agent_scan_wire_markers import (
    FinalizerStatusInstanceWire,
    FinalizerStatusSummaryWire,
)
from sase.monitor_state import MONITOR_HELD_STATE, NOT_ADOPTED_STATUS


def clan_tree_agents(*, clan_summary: str | None = None) -> list[Agent]:
    generation = "20260717100000"
    agent_session = Agent(
        agent_type=AgentType.RUNNING,
        cl_name="visual-research-family",
        project_file="/workspace/sase/visual_project.sase",
        status="RUNNING",
        start_time=datetime(2026, 7, 17, 10, 2, 0),
        run_start_time=datetime(2026, 7, 17, 10, 2, 0),
        raw_suffix="20260717100200-family",
        agent_name="research.family",
        agent_clan="research",
        agent_clan_generation=generation,
        clan_summary=clan_summary,
        agent_session="research.family",
        agent_session_role="root",
        tribe="epic",
        llm_provider="codex",
        model="gpt-5",
    )
    agent_session_member = Agent(
        agent_type=AgentType.RUNNING,
        cl_name="visual-research-family-code",
        project_file="/workspace/sase/visual_project.sase",
        status="RUNNING",
        start_time=datetime(2026, 7, 17, 10, 4, 0),
        run_start_time=datetime(2026, 7, 17, 10, 4, 0),
        raw_suffix="20260717100400-family-code",
        parent_timestamp=agent_session.raw_suffix,
        role_suffix="--code",
        agent_name="research.family--code",
        agent_session="research.family",
        agent_session_role="code",
        agent_clan="research",
        agent_clan_generation=generation,
        llm_provider="codex",
        model="gpt-5",
    )
    workflow = Agent(
        agent_type=AgentType.WORKFLOW,
        cl_name="visual-research-audit",
        project_file="/workspace/sase/visual_project.sase",
        status="DONE",
        start_time=datetime(2026, 7, 17, 10, 0, 0),
        stop_time=datetime(2026, 7, 17, 10, 8, 0),
        raw_suffix="20260717100000-audit",
        workflow="audit",
        agent_name="research.audit",
        agent_clan="research",
        agent_clan_generation=generation,
        tribe="review",
    )
    workflow_step = Agent(
        agent_type=AgentType.WORKFLOW,
        cl_name="audit-prompt",
        project_file="/workspace/sase/visual_project.sase",
        status="DONE",
        start_time=datetime(2026, 7, 17, 10, 1, 0),
        run_start_time=datetime(2026, 7, 17, 10, 1, 0),
        stop_time=datetime(2026, 7, 17, 10, 7, 0),
        raw_suffix="20260717100100-audit-prompt",
        parent_workflow="audit",
        parent_timestamp=workflow.raw_suffix,
        agent_session="research.audit",
        step_name="audit",
        step_type="agent",
        step_index=0,
        total_steps=2,
        llm_provider="claude",
        model="sonnet",
    )
    hidden_step = Agent(
        agent_type=AgentType.WORKFLOW,
        cl_name="audit-setup",
        project_file="/workspace/sase/visual_project.sase",
        status="DONE",
        start_time=datetime(2026, 7, 17, 10, 0, 30),
        run_start_time=datetime(2026, 7, 17, 10, 0, 30),
        stop_time=datetime(2026, 7, 17, 10, 0, 45),
        raw_suffix="20260717100030-audit-setup",
        parent_workflow="audit",
        parent_timestamp=workflow.raw_suffix,
        agent_session="research.audit",
        step_name="setup",
        step_type="bash",
        step_index=1,
        total_steps=2,
        is_hidden_step=True,
    )
    waiting = Agent(
        agent_type=AgentType.RUNNING,
        cl_name="visual-research-waiting",
        project_file="/workspace/sase/visual_project.sase",
        status="WAITING",
        start_time=datetime(2026, 7, 17, 10, 3, 0),
        raw_suffix="20260717100300-waiting",
        agent_name="research.waiting",
        agent_clan="research",
        agent_clan_generation=generation,
        tribe="epic",
        waiting_for=["research.family"],
        llm_provider="gemini",
        model="gemini-pro",
    )
    return sort_and_reorder(
        [agent_session, agent_session_member, workflow, waiting],
        [workflow_step, hidden_step],
    )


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


def epic_clan_agents(*, clan_summary: str | None = None) -> list[Agent]:
    generation = "20260717120000"

    def member(
        name: str,
        status: str,
        minute: int,
        *,
        stop_minute: int | None = None,
        model: str,
        provider: str,
    ) -> Agent:
        return Agent(
            agent_type=AgentType.RUNNING,
            cl_name=f"visual-{name}",
            project_file="/workspace/sase/visual_project.sase",
            status=status,
            start_time=datetime(2026, 7, 17, 12, minute, 0),
            run_start_time=datetime(2026, 7, 17, 12, minute, 0),
            stop_time=(
                datetime(2026, 7, 17, 12, stop_minute, 0)
                if stop_minute is not None
                else None
            ),
            raw_suffix=f"2026071712{minute:02d}00-{name}",
            agent_name=f"sase-6n.{name}",
            agent_clan="sase-6n",
            agent_clan_generation=generation,
            clan_summary=clan_summary if name == "phase-runtime" else None,
            agent_session_role="land" if name == "land" else "phase",
            tribe="epic",
            llm_provider=provider,
            model=model,
        )

    return sort_and_reorder(
        [
            member(
                "phase-runtime",
                "DONE",
                0,
                stop_minute=7,
                model="gpt-5",
                provider="codex",
            ),
            member(
                "phase-tui",
                "DONE",
                2,
                stop_minute=9,
                model="sonnet",
                provider="claude",
            ),
            member(
                "land",
                "RUNNING",
                9,
                model="gemini-pro",
                provider="gemini",
            ),
        ],
        [],
    )


def task_swarm_clan_agents(*, clan_summary: str) -> list[Agent]:
    """Return a Bob task's research swarm, whose planner declares the clan."""

    def member(name: str, minute: int, **overrides: str) -> Agent:
        return Agent(
            agent_type=AgentType.RUNNING,
            cl_name=f"visual-{name}",
            project_file="/workspace/sase/visual_project.sase",
            status="RUNNING",
            start_time=datetime(2026, 7, 17, 12, minute, 0),
            run_start_time=datetime(2026, 7, 17, 12, minute, 0),
            raw_suffix=f"2026071712{minute:02d}00-{name}",
            agent_name=f"research.dev-1t.{name}",
            agent_clan="research.dev-1t",
            agent_clan_generation="20260717120000",
            tribe="research",
            **overrides,  # type: ignore[arg-type]
        )

    return sort_and_reorder(
        [
            member("cdx", 0, llm_provider="codex", model="gpt-5"),
            member(
                "plan",
                2,
                llm_provider="claude",
                model="sonnet",
                clan_summary=clan_summary,
            ),
        ],
        [],
    )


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


def multi_project_clan_agents() -> list[Agent]:
    """Return one clan spanning three projects with a dominant label.

    Two members run in ``bob-cli`` with one each in ``sase`` and ``chezmoi``,
    so the clan row reads ``bob-cli, chezmoi +1`` (the one-member tie breaks
    alphabetically) and the CLAN header lists all three projects.
    """
    generation = "20261001120000"

    def member(name: str, minute: int, project: str) -> Agent:
        moment = datetime(2026, 10, 1, 12, minute, 0)
        return Agent(
            agent_type=AgentType.RUNNING,
            cl_name=f"visual-multi-{name}",
            project_file=f"/workspace/{project}/{project}.sase",
            status="RUNNING",
            start_time=moment,
            run_start_time=moment,
            raw_suffix=f"2026100112{minute:02d}00-{name}",
            agent_name=f"multi.{name}",
            agent_clan="multi",
            agent_clan_generation=generation,
            llm_provider="codex",
            model="gpt-5",
        )

    return sort_and_reorder(
        [
            member("one", 0, "bob-cli"),
            member("two", 1, "bob-cli"),
            member("three", 2, "sase"),
            member("four", 3, "chezmoi"),
        ],
        [],
    )


def wave_clan_agents() -> list[Agent]:
    """Return the layered clan shapes used by the wave-gutter snapshot."""
    generation = "20261015120000"

    def member(
        clan: str,
        suffix: str,
        minute: int,
        status: str,
        *,
        waits: tuple[str, ...] = (),
        parent: Agent | None = None,
        session: str | None = None,
        role: str | None = None,
        provider: str = "codex",
        model: str = "gpt-5",
        epic_bead: str | None = None,
    ) -> Agent:
        name = f"{clan}.{suffix}"
        moment = datetime(2026, 10, 15, 12, minute, 0)
        row = Agent(
            agent_type=AgentType.RUNNING,
            cl_name=f"visual-{clan}-{suffix}",
            project_file="/workspace/sase/visual_project.sase",
            status=status,
            start_time=moment,
            run_start_time=moment if status == "RUNNING" else None,
            stop_time=moment + timedelta(minutes=2) if status == "DONE" else None,
            raw_suffix=f"2026101512{minute:02d}00-{clan}-{suffix}",
            agent_name=name,
            agent_clan=clan if parent is None else None,
            agent_clan_generation=generation if parent is None else None,
            parent_timestamp=parent.raw_suffix if parent is not None else None,
            role_suffix=f"--{role}" if role else None,
            agent_session=session,
            agent_session_role=("root" if session and role is None else role),
            source_machine="athena",
            tribe="epic",
            epic_bead_id=epic_bead,
            llm_provider=provider,
            model=model,
        )
        row.waiting_for = list(waits)
        return row

    family_name = "wave-epic.family"
    family = member(
        "wave-epic",
        "family",
        0,
        "RUNNING",
        session=family_name,
        provider="codex",
    )
    family_code = member(
        "wave-epic",
        "family--code",
        1,
        "DONE",
        parent=family,
        session=family_name,
        role="code",
        provider="claude",
        model="sonnet",
    )
    family_review = member(
        "wave-epic",
        "family--review",
        2,
        "RUNNING",
        parent=family,
        session=family_name,
        role="review",
        provider="gemini",
        model="gemini-pro",
    )
    epic_parallel = member("wave-epic", "parallel", 3, "DONE")
    epic_implement = member(
        "wave-epic",
        "implement",
        4,
        "WAITING",
        waits=(family_name,),
    )
    epic_verify = member(
        "wave-epic",
        "verify",
        5,
        "WAITING",
        waits=("wave-epic.implement",),
    )
    epic_land = member(
        "wave-epic",
        "land",
        6,
        "WAITING",
        waits=("wave-epic.verify",),
        epic_bead="sase-wave-epic",
    )

    research_linker = member("wave-research", "linker", 10, "RUNNING", provider="codex")
    research_image = member(
        "wave-research",
        "image",
        11,
        "WAITING",
        waits=("wave-research.linker",),
        provider="openai",
        model="image-gen",
    )
    research_audio = member(
        "wave-research",
        "audio",
        12,
        "WAITING",
        waits=("wave-research.linker",),
        provider="google",
        model="audio-preview",
    )

    chain = [
        member(
            "wave-chain",
            str(index),
            20 + index,
            "DONE" if index < 5 else "RUNNING" if index == 5 else "WAITING",
            waits=(f"wave-chain.{index - 1}",) if index > 1 else (),
        )
        for index in range(1, 15)
    ]
    flat = [
        member("wave-flat", "brief", 40, "DONE"),
        member("wave-flat", "review", 41, "RUNNING"),
    ]
    cycle = [
        member("wave-cycle", "a", 50, "RUNNING", waits=("wave-cycle.b",)),
        member("wave-cycle", "b", 51, "WAITING", waits=("wave-cycle.a",)),
    ]
    return sort_and_reorder(
        [
            family,
            epic_parallel,
            epic_implement,
            epic_verify,
            epic_land,
            research_linker,
            research_image,
            research_audio,
            family_code,
            family_review,
            *chain,
            *flat,
            *cycle,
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


def decorate_clan_panel_sections(rows: list[Agent]) -> list[Agent]:
    """Give panel-only fixtures representative in-memory aggregate sections."""
    container = next(row for row in rows if row.is_clan_container)
    members = [container]
    for direct_member in container.runtime_children:
        members.append(direct_member)
        members.extend(
            row
            for row in rows
            if row.agent_clan is not None
            and row.tree_parent_key == direct_member.raw_suffix
        )
    assert len(members) >= 3
    for index, member in enumerate(members, start=1):
        member.output_variables = {
            "summary": f"member {index} complete\nfull visual detail",
        }
        member.workspace_num = index
    members[1].error_message = "Snapshot review found a rendering mismatch"
    members[1].error_traceback = "VisualDiffError: expected clan section glyph"
    members[1].step_output = {
        "meta_review": "check fold indicators\ninspect every level",
    }
    members[-1].activity = "integrating clan summary"
    return rows
