"""Exec name helper and attach-hint tests for session members.

Split from ``tests.axe.test_session_member_successor_names``; the original module
re-exports these tests so its import path keeps working.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from sase.agent.agent_session_attach import (
    AgentSessionAttachDirective,
    AgentSessionAttachError,
    resolve_agent_session_attach_plan,
)
from sase.axe.run_agent_exec_names import (
    exec_launch_member_suffix,
    exec_session_name,
    exec_turn_name,
)
from tests._dynamic_agent_session_attach_helpers import (
    artifact_record,
    patch_attach_snapshot,
)
from tests.axe._session_member_successor_names_helpers import (
    MEMBER_TS,
    ROOT_TS,
    make_exec_ctx,
    make_loop_state,
)

__all__ = [
    "test_absent_parent_that_is_a_member_names_its_session",
    "test_absent_parent_without_a_member_record_keeps_the_plain_error",
    "test_exec_names_follow_the_loop_session",
    "test_exec_names_without_an_agent_name_are_none",
    "test_exec_turn_name_uses_the_current_role_once_the_loop_moved_on",
]


@pytest.mark.parametrize(
    ("agent_name", "agent_meta", "session", "new_turn", "launch_turn"),
    [
        ("1mk", {}, "1mk", "1mk--plan1", "1mk--plan"),
        ("1mx--code", {"agent_session": "1mx"}, "1mx", "1mx--plan1", "1mx--code"),
        ("fakey-e2e.8", {}, "fakey-e2e.8", "fakey-e2e.8--1", "fakey-e2e.8--plan"),
        (
            "fakey-e2e.8",
            {"agent_session": "fakey-e2e.8"},
            "fakey-e2e.8",
            "fakey-e2e.8--1",
            "fakey-e2e.8--plan",
        ),
        (
            "foo--code",
            {"agent_session": "bar"},
            "foo--code",
            "foo--code--plan1",
            "foo--code--plan",
        ),
    ],
)
def test_exec_names_follow_the_loop_session(
    tmp_path: Path,
    agent_name: str,
    agent_meta: dict[str, Any],
    session: str,
    new_turn: str,
    launch_turn: str,
) -> None:
    from sase.plan_chain import plan_chain_agent_name

    ctx = make_exec_ctx(tmp_path, agent_name, **agent_meta)
    suffix = "--1" if "." in agent_name else "--plan1"

    assert exec_session_name(ctx) == session
    assert plan_chain_agent_name(exec_session_name(ctx) or "", suffix) == new_turn
    assert exec_turn_name(ctx, make_loop_state(tmp_path)) == launch_turn


def test_exec_turn_name_uses_the_current_role_once_the_loop_moved_on(
    tmp_path: Path,
) -> None:
    ctx = make_exec_ctx(tmp_path, "1mx--code", agent_session="1mx")

    assert exec_launch_member_suffix(ctx) == "--code"
    assert exec_turn_name(ctx, make_loop_state(tmp_path, role_suffix="--plan1")) == (
        "1mx--plan1"
    )
    assert exec_turn_name(
        make_exec_ctx(tmp_path / "root", "1mk"), make_loop_state(tmp_path)
    ) == ("1mk--plan")


def test_exec_names_without_an_agent_name_are_none(tmp_path: Path) -> None:
    ctx = make_exec_ctx(tmp_path, None, agent_session="1mx")

    assert exec_session_name(ctx) is None
    assert exec_launch_member_suffix(ctx) is None
    assert exec_turn_name(ctx, make_loop_state(tmp_path)) is None


def test_absent_parent_that_is_a_member_names_its_session(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    patch_attach_snapshot(
        monkeypatch,
        [
            artifact_record(
                name="1mx--plan",
                workflow_name="1mx",
                agent_session="1mx",
                timestamp=ROOT_TS,
            ),
            artifact_record(
                name="1mx--code",
                workflow_name="1mx",
                agent_session="1mx",
                parent_timestamp=ROOT_TS,
                timestamp=MEMBER_TS,
            ),
        ],
    )

    with pytest.raises(AgentSessionAttachError) as exc_info:
        resolve_agent_session_attach_plan(
            AgentSessionAttachDirective(parent="1mx--code", suffix="--plan1"),
            project_name="sase",
        )

    message = str(exc_info.value)
    assert "parent agent '1mx--code' was not found in project 'sase'" in message
    assert "member of agent session '1mx'" in message
    assert "session=1mx " in message


def test_absent_parent_without_a_member_record_keeps_the_plain_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    patch_attach_snapshot(monkeypatch, [])

    with pytest.raises(AgentSessionAttachError) as exc_info:
        resolve_agent_session_attach_plan(
            AgentSessionAttachDirective(parent="missing", suffix="--plan1"),
            project_name="sase",
        )

    assert "member of agent session" not in str(exc_info.value)
