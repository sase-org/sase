"""Attach resolution against parents launched earlier in the same batch."""

from __future__ import annotations

import pytest

from sase.agent.agent_session_attach import (
    AgentSessionAttachDirective,
    AgentSessionAttachError,
    resolve_agent_session_attach_plan,
)
from tests._dynamic_agent_session_attach_helpers import (
    artifact_record,
    in_batch_sibling,
    patch_attach_snapshot,
)


def test_agent_session_attach_resolves_in_batch_parent_without_artifact_meta(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    patch_attach_snapshot(monkeypatch, [])
    sibling = in_batch_sibling()

    plan = resolve_agent_session_attach_plan(
        AgentSessionAttachDirective(parent="foo", suffix="reviewer"),
        project_name="sase",
        pending_agent_session_parents=[sibling],
    )

    assert plan.parent_is_running is True
    assert plan.parent_name == "foo"
    assert plan.parent_base == "foo"
    assert plan.parent_timestamp == sibling.timestamp
    assert plan.parent_artifacts_dir == sibling.artifact_dir
    assert plan.parent_cl_name == "feature"
    assert plan.parent_workspace_dir == "/tmp/sase_8"
    assert plan.parent_workspace_num == 8
    assert plan.agent_name == "foo--reviewer"


def test_agent_session_attach_prefers_in_batch_parent_over_older_persisted_parent(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    patch_attach_snapshot(
        monkeypatch,
        [
            artifact_record(
                name="foo",
                timestamp="20260701010101",
                artifact_dir="/tmp/sase/artifacts/ace-run/20260701010101",
                workspace_dir="/tmp/sase_7",
                workspace_num=7,
            )
        ],
    )
    sibling = in_batch_sibling(
        timestamp="20260701010202",
        artifact_dir="/tmp/sase/artifacts/ace-run/20260701010202",
        workspace_dir="/tmp/sase_8",
        workspace_num=8,
    )

    plan = resolve_agent_session_attach_plan(
        AgentSessionAttachDirective(parent="foo", suffix="reviewer"),
        project_name="sase",
        pending_agent_session_parents=[sibling],
    )

    assert plan.parent_artifacts_dir == sibling.artifact_dir
    assert plan.parent_workspace_num == 8


def test_agent_session_attach_auto_suffix_and_collision_include_in_batch_members(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    patch_attach_snapshot(monkeypatch, [])
    pending = [in_batch_sibling()]

    first = resolve_agent_session_attach_plan(
        AgentSessionAttachDirective(parent="foo", suffix="@"),
        project_name="sase",
        pending_agent_session_parents=pending,
    )
    pending.append(
        in_batch_sibling(
            name=first.agent_name,
            timestamp="20260701010303",
            artifact_dir="/tmp/sase/artifacts/ace-run/20260701010303",
            can_attach_parent=True,
        )
    )
    second = resolve_agent_session_attach_plan(
        AgentSessionAttachDirective(parent="foo", suffix="@"),
        project_name="sase",
        pending_agent_session_parents=pending,
    )

    assert first.role_suffix == "--1"
    assert second.role_suffix == "--2"
    assert second.parent_name == "foo--1"
    assert second.parent_timestamp == "20260701010303"
    with pytest.raises(AgentSessionAttachError, match=r"%i\(@, session=foo\)"):
        resolve_agent_session_attach_plan(
            AgentSessionAttachDirective(parent="foo", suffix="1"),
            project_name="sase",
            pending_agent_session_parents=pending,
        )
