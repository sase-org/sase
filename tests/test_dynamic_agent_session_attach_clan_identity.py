"""Attach resolution keeps dotted clan member names and clan identity intact."""

from __future__ import annotations

import pytest

from sase.agent.agent_session_attach import (
    AgentSessionAttachDirective,
    build_agent_session_attach_sibling_from_spawn,
    resolve_agent_session_attach_plan,
)
from sase.agent.clan_membership import (
    CLAN_MEMBERSHIP_ENV,
    ClanMembershipPlan,
    encode_clan_membership_plan,
)
from sase.agent.launch_executor_types import LaunchSpawnRequest
from tests._dynamic_agent_session_attach_helpers import (
    artifact_record,
    patch_attach_snapshot,
)


# Dotted member names a session-suffix parser could mistake for a role or a
# feedback round of the clan itself.
_CLAN_MEMBER_NAMES = (
    "research.worker",
    "research.2",
    "research.8",
    "research.11.3",
    "research.plan",
)


@pytest.mark.parametrize("member", _CLAN_MEMBER_NAMES)
def test_agent_session_attach_inherits_parent_clan_identity(
    monkeypatch: pytest.MonkeyPatch,
    member: str,
) -> None:
    patch_attach_snapshot(
        monkeypatch,
        [
            artifact_record(
                name=member,
                agent_clan="research",
                agent_clan_generation="20260701010000",
            )
        ],
    )

    plan = resolve_agent_session_attach_plan(
        AgentSessionAttachDirective(parent=member, suffix="reviewer"),
        project_name="sase",
    )

    assert plan.parent_agent_clan == "research"
    assert plan.parent_agent_clan_generation == "20260701010000"
    assert plan.parent_base == member
    assert plan.parent_needs_rename is True
    assert plan.parent_agent_session_member_name == f"{member}--0"
    assert plan.agent_name == f"{member}--reviewer"


@pytest.mark.parametrize("member", _CLAN_MEMBER_NAMES)
def test_agent_session_attach_keeps_in_batch_clan_member_name(
    monkeypatch: pytest.MonkeyPatch,
    member: str,
) -> None:
    patch_attach_snapshot(monkeypatch, [])
    sibling = build_agent_session_attach_sibling_from_spawn(
        LaunchSpawnRequest(
            cl_name="feature",
            project_file="/tmp/sase.sase",
            project_name="sase",
            workspace_dir="/tmp/sase_8",
            workspace_num=8,
            workflow_name="ace(run)-260701_010202",
            prompt="Work",
            timestamp="260701_010202",
            update_target="",
            extra_env={
                CLAN_MEMBERSHIP_ENV: encode_clan_membership_plan(
                    ClanMembershipPlan(
                        clan_name="research", generation="20260701010000"
                    )
                )
            },
        ),
        member,
    )
    assert sibling is not None

    plan = resolve_agent_session_attach_plan(
        AgentSessionAttachDirective(parent=member, suffix="reviewer"),
        project_name="sase",
        pending_agent_session_parents=[sibling],
    )

    assert sibling.agent_session_base_name == member
    assert plan.parent_agent_clan == "research"
    assert plan.parent_base == member
    assert plan.parent_agent_session_member_name == f"{member}--0"
    assert plan.agent_name == f"{member}--reviewer"
