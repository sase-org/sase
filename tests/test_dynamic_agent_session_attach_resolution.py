"""Attach resolution against persisted parents: lookup, suffixes, and inheritance."""

from __future__ import annotations

import json

import pytest

from sase.agent._agent_session_attach_candidates import agent_session_sase_plan
from sase.agent.agent_session_attach import (
    AgentSessionAttachDirective,
    AgentSessionAttachError,
    prepare_agent_session_attach_launch,
    resolve_agent_session_attach_plan,
)
from sase.agent.launch_executor import LaunchExecutionContext
from sase.core.agent_identity_facade import AgentIdentitySnapshot, AgentOwnerIdentity
from tests._dynamic_agent_session_attach_helpers import (
    artifact_record,
    patch_attach_snapshot,
)


def test_agent_session_attach_absent_parent_error_uses_rust_resolution(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    patch_attach_snapshot(monkeypatch, [])

    with pytest.raises(AgentSessionAttachError) as exc_info:
        resolve_agent_session_attach_plan(
            AgentSessionAttachDirective(parent="missing", suffix="reviewer"),
            project_name="sase",
        )

    assert "parent agent 'missing' was not found in project 'sase'" in str(
        exc_info.value
    )


def test_agent_session_attach_dismissed_parent_error_names_revive_path(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    parent = artifact_record(name="foo", timestamp="20260701010101")
    patch_attach_snapshot(
        monkeypatch,
        [parent],
        dismissed=[
            {
                "agent_type": "workflow",
                "cl_name": "feature",
                "raw_suffix": "20260701010101",
            }
        ],
    )

    with pytest.raises(AgentSessionAttachError) as exc_info:
        resolve_agent_session_attach_plan(
            AgentSessionAttachDirective(parent="foo", suffix="reviewer"),
            project_name="sase",
        )

    message = str(exc_info.value)
    assert "dismissed parent 'foo'" in message
    assert "Revive the parent from the Agents tab" in message


def test_agent_session_attach_ambiguous_parent_error_lists_candidates(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    timestamp = "20260701010101"
    patch_attach_snapshot(
        monkeypatch,
        [
            artifact_record(
                name="foo--plan",
                workflow_name="foo",
                timestamp=timestamp,
                artifact_dir="/tmp/foo-plan",
            ),
            artifact_record(
                name="foo--code",
                workflow_name="foo",
                timestamp=timestamp,
                artifact_dir="/tmp/foo-code",
            ),
        ],
    )

    with pytest.raises(AgentSessionAttachError) as exc_info:
        resolve_agent_session_attach_plan(
            AgentSessionAttachDirective(parent="foo", suffix="reviewer"),
            project_name="sase",
        )

    message = str(exc_info.value)
    assert "multiple newest parent candidates matched" in message
    assert f"foo--plan@{timestamp}" in message
    assert f"foo--code@{timestamp}" in message


def test_agent_session_attach_resolution_uses_newest_match_with_project_scope(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    patch_attach_snapshot(
        monkeypatch,
        [
            artifact_record(name="foo", timestamp="20260701010101"),
            artifact_record(name="foo", timestamp="20260701010202"),
            artifact_record(
                name="foo",
                timestamp="20260701030303",
                project_name="other",
                artifact_dir="/tmp/other/foo",
            ),
        ],
    )

    plan = resolve_agent_session_attach_plan(
        AgentSessionAttachDirective(parent="foo", suffix="reviewer"),
        project_name="sase",
    )

    assert plan.parent_project_name == "sase"
    assert plan.parent_timestamp == "20260701010202"
    assert plan.parent_artifacts_dir != "/tmp/other/foo"


def test_agent_session_attach_inherits_parent_model_alias_overrides(
    tmp_path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    parent_dir = tmp_path / "parent"
    parent_dir.mkdir()
    (parent_dir / "agent_meta.json").write_text(
        json.dumps({"model_alias_overrides": {"coder": "sonnet"}}),
        encoding="utf-8",
    )
    patch_attach_snapshot(
        monkeypatch,
        [artifact_record(name="foo", artifact_dir=parent_dir)],
    )

    plan = resolve_agent_session_attach_plan(
        AgentSessionAttachDirective(parent="foo", suffix="reviewer"),
        project_name="sase",
    )
    _, env = prepare_agent_session_attach_launch(
        "%i(reviewer, session=foo)\nReview",
        LaunchExecutionContext(
            cl_name="feature",
            project_file="/tmp/sase.sase",
            project_name="sase",
        ),
        {},
    )

    assert plan.model_alias_overrides == {"coder": "sonnet"}
    assert json.loads((env or {})["SASE_MODEL_ALIAS_OVERRIDES"]) == {"coder": "sonnet"}


def test_agent_session_attach_running_parent_builds_queued_plan(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    record = artifact_record(
        name="foo",
        timestamp="20260701010101",
        has_done_marker=False,
    )
    patch_attach_snapshot(monkeypatch, [record])

    plan = resolve_agent_session_attach_plan(
        AgentSessionAttachDirective(parent="foo", suffix="reviewer"),
        project_name="sase",
    )

    assert plan.parent_is_running is True
    assert plan.parent_project_name == "sase"
    assert plan.parent_timestamp == "20260701010101"
    assert plan.agent_name == "foo--reviewer"
    assert plan.parent_needs_rename is True
    assert plan.parent_agent_session_member_name == "foo--0"
    assert plan.parent_agent_session_role_suffix == "--0"
    assert plan.parent_workspace_num == 7


def test_agent_session_attach_reserves_original_parent_zero_slot(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    patch_attach_snapshot(monkeypatch, [artifact_record(name="foo")])

    with pytest.raises(
        AgentSessionAttachError, match="reserved for the original parent"
    ):
        resolve_agent_session_attach_plan(
            AgentSessionAttachDirective(parent="foo", suffix="0"),
            project_name="sase",
        )


def test_agent_session_attach_reserves_original_plan_parent_slot(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    patch_attach_snapshot(
        monkeypatch,
        [artifact_record(name="foo", role_suffix="--plan")],
    )

    with pytest.raises(
        AgentSessionAttachError, match="reserved for the original parent"
    ):
        resolve_agent_session_attach_plan(
            AgentSessionAttachDirective(parent="foo", suffix="plan"),
            project_name="sase",
        )

    plan = resolve_agent_session_attach_plan(
        AgentSessionAttachDirective(parent="foo", suffix="code"),
        project_name="sase",
    )
    assert plan.parent_agent_session_member_name == "foo--plan"
    assert plan.parent_agent_session_role_suffix == "--plan"


@pytest.mark.parametrize(
    ("suffix", "expected_role"),
    [
        ("plan", "plan"),
        ("q", "q"),
        ("code", "code"),
        ("epic", "epic"),
        ("commit", "commit"),
        ("reviewer", "reviewer"),
        ("security_review", "security_review"),
    ],
)
def test_agent_session_attach_role_mapping_through_attach_path(
    monkeypatch: pytest.MonkeyPatch,
    suffix: str,
    expected_role: str,
) -> None:
    patch_attach_snapshot(monkeypatch, [artifact_record(name="foo")])

    plan = resolve_agent_session_attach_plan(
        AgentSessionAttachDirective(parent="foo", suffix=suffix),
        project_name="sase",
    )

    assert plan.role_suffix == f"--{suffix}"
    assert plan.agent_session_role == expected_role


@pytest.mark.parametrize(
    ("suffix", "parent_plan_path", "expected_sase_plan"),
    [
        ("code", "sdd/plans/202607/foo.md", "sdd/plans/202607/foo.md"),
        ("q", "sdd/plans/202607/foo.md", None),
        ("code", None, None),
    ],
)
def test_agent_session_attach_sase_plan_env_only_for_code_with_parent_plan(
    monkeypatch: pytest.MonkeyPatch,
    suffix: str,
    parent_plan_path: str | None,
    expected_sase_plan: str | None,
) -> None:
    patch_attach_snapshot(
        monkeypatch,
        [artifact_record(name="foo", sdd_plan_path=parent_plan_path)],
    )
    _, env = prepare_agent_session_attach_launch(
        f"%i({suffix}, session=foo)\nDo work",
        LaunchExecutionContext(
            cl_name="launcher",
            project_file="/tmp/sase.sase",
            project_name="sase",
            is_home_mode=True,
        ),
        {},
    )

    assert env is not None
    if expected_sase_plan is None:
        assert "SASE_PLAN" not in env
    else:
        assert env["SASE_PLAN"] == expected_sase_plan


def _configured_owner_identity() -> AgentIdentitySnapshot:
    return AgentIdentitySnapshot(
        AgentOwnerIdentity("alice", "athena"),
        ("athena",),
    )


def test_agent_session_attach_coder_resolves_when_snapshot_has_empty_agent_names(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        "sase.core.agent_identity_facade.AgentIdentitySnapshot.current",
        _configured_owner_identity,
    )
    parent_plan = "sdd/plans/202609/foo.md"
    patch_attach_snapshot(
        monkeypatch,
        [
            artifact_record(
                name="other",
                agent_session=None,
                timestamp="20260701010000",
                artifact_dir="/tmp/sase/artifacts/ace-run/20260701010000",
            ),
            artifact_record(
                name="",
                agent_session=None,
                timestamp="20260701010001",
                artifact_dir="/tmp/sase/artifacts/ace-run/20260701010001",
            ),
            artifact_record(
                name="foo",
                timestamp="20260701010101",
                sdd_plan_path=parent_plan,
            ),
        ],
    )

    plan = resolve_agent_session_attach_plan(
        AgentSessionAttachDirective(parent="foo", suffix="code"),
        project_name="sase",
    )

    assert plan.agent_session_role == "code"
    assert plan.agent_name == "foo--code"
    assert plan.sase_plan == parent_plan


def test_agent_session_sase_plan_skips_empty_identity_fields(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        "sase.core.agent_identity_facade.AgentIdentitySnapshot.current",
        _configured_owner_identity,
    )
    matching_plan = "sdd/plans/202609/foo.md"
    records = [
        artifact_record(
            name="",
            agent_session=None,
            timestamp="20260701020202",
            sdd_plan_path="sdd/plans/202609/unrelated.md",
        ),
        artifact_record(
            name="foo",
            workflow_name="foo",
            agent_session="foo",
            timestamp="20260701010101",
            sdd_plan_path=matching_plan,
        ),
    ]

    assert agent_session_sase_plan(records, "foo") == matching_plan
