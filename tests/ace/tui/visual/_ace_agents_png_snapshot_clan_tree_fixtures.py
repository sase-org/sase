"""Clan tree and clan-panel section fixtures for Agents-tab PNG snapshots."""

from __future__ import annotations

from datetime import datetime

from sase.ace.tui.models._agent_ordering import sort_and_reorder
from sase.ace.tui.models.agent import Agent, AgentType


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
