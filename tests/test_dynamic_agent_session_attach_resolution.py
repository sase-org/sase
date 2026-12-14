from __future__ import annotations

import json
from pathlib import Path
from unittest.mock import patch

import pytest

from sase.agent._agent_session_attach_candidates import agent_session_sase_plan
from sase.agent.agent_session_attach import (
    AgentSessionAttachDirective,
    AgentSessionAttachError,
    build_agent_session_attach_sibling_from_spawn,
    prepare_agent_session_attach_launch,
    resolve_agent_session_attach_plan,
)
from sase.agent.clan_membership import (
    CLAN_MEMBERSHIP_ENV,
    ClanMembershipPlan,
    encode_clan_membership_plan,
)
from sase.agent.launch_executor import LaunchExecutionContext
from sase.agent.launch_executor_types import LaunchSpawnRequest
from sase.core.agent_identity_facade import AgentIdentitySnapshot, AgentOwnerIdentity
from sase.workspace_provider.registry import record_workspace
from sase.workspace_provider.store import WorkspaceStore
from tests._dynamic_agent_session_attach_helpers import (
    _artifact_record,
    _in_batch_sibling,
    _patch_attach_snapshot,
)


def _register_workspace_checkout(primary_dir: Path, workspace_num: int) -> str:
    """Record a managed checkout in the workspace registry and return its path."""
    store = WorkspaceStore(str(primary_dir))
    workspace = store.resolve(workspace_num)
    checkout = Path(workspace.checkout_dir.rstrip("/"))
    checkout.mkdir(parents=True, exist_ok=True)
    record_workspace(store, workspace)
    return str(checkout)


def test_agent_session_attach_absent_parent_error_uses_rust_resolution(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _patch_attach_snapshot(monkeypatch, [])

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
    parent = _artifact_record(name="foo", timestamp="20260701010101")
    _patch_attach_snapshot(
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
    _patch_attach_snapshot(
        monkeypatch,
        [
            _artifact_record(
                name="foo--plan",
                workflow_name="foo",
                timestamp=timestamp,
                artifact_dir="/tmp/foo-plan",
            ),
            _artifact_record(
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
    _patch_attach_snapshot(
        monkeypatch,
        [
            _artifact_record(name="foo", timestamp="20260701010101"),
            _artifact_record(name="foo", timestamp="20260701010202"),
            _artifact_record(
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
    _patch_attach_snapshot(
        monkeypatch,
        [_artifact_record(name="foo", artifact_dir=parent_dir)],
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
    record = _artifact_record(
        name="foo",
        timestamp="20260701010101",
        has_done_marker=False,
    )
    _patch_attach_snapshot(monkeypatch, [record])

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
    _patch_attach_snapshot(monkeypatch, [_artifact_record(name="foo")])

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
    _patch_attach_snapshot(
        monkeypatch,
        [_artifact_record(name="foo", role_suffix="--plan")],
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
    _patch_attach_snapshot(
        monkeypatch,
        [
            _artifact_record(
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
    _patch_attach_snapshot(monkeypatch, [])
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


def test_agent_session_attach_resolves_in_batch_parent_without_artifact_meta(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _patch_attach_snapshot(monkeypatch, [])
    sibling = _in_batch_sibling()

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


def test_agent_session_attach_launch_repairs_a_numbered_directory_missing_its_number(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The parent's own meta can still record a numbered ``workspace_dir``
    with no ``workspace_num`` (the monitor-claim defect this epic tracks
    separately); the launch must repair the pair via the registry lookup
    rather than leaving the child paired with workspace ``0``."""
    _patch_attach_snapshot(
        monkeypatch,
        [_artifact_record(name="foo", workspace_dir="/tmp/sase_9", workspace_num=None)],
    )

    with (
        patch(
            "sase.running_field.get_workspace_directory_for_num",
            return_value=("/tmp/sase_primary", None),
        ),
        patch(
            "sase.workspace_provider.resolve_consistent_workspace_pair",
            return_value=("/tmp/sase_9", 9),
        ),
    ):
        context, _ = prepare_agent_session_attach_launch(
            "%i(reviewer, session=foo)\nReview",
            LaunchExecutionContext(
                cl_name="launcher",
                project_file="/tmp/sase.sase",
                project_name="sase",
            ),
            {},
        )

    assert context.workspace_dir == "/tmp/sase_9"
    assert context.workspace_num == 9


def test_agent_session_attach_launch_repairs_a_deferred_running_parent_pairing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _patch_attach_snapshot(
        monkeypatch,
        [
            _artifact_record(
                name="foo",
                workspace_dir="/tmp/sase_9",
                workspace_num=None,
                has_done_marker=False,
            )
        ],
    )

    with (
        patch(
            "sase.running_field.get_workspace_directory_for_num",
            return_value=("/tmp/sase_primary", None),
        ),
        patch(
            "sase.workspace_provider.resolve_consistent_workspace_pair",
            return_value=("/tmp/sase_9", 9),
        ),
    ):
        context, env = prepare_agent_session_attach_launch(
            "%i(reviewer, session=foo)\nReview",
            LaunchExecutionContext(
                cl_name="launcher",
                project_file="/tmp/sase.sase",
                project_name="sase",
            ),
            {},
        )

    assert context.deferred_workspace is True
    assert context.use_preallocated_workspace is False
    assert context.workspace_dir == "/tmp/sase_9"
    assert context.workspace_num == 9
    assert env is not None
    assert env["SASE_AGENT_DEFERRED_TARGET_WORKSPACE_DIR"] == "/tmp/sase_9"
    assert env["SASE_AGENT_DEFERRED_TARGET_WORKSPACE_NUM"] == "9"


def test_agent_session_attach_launch_fails_loudly_when_pairing_is_unresolvable(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _patch_attach_snapshot(
        monkeypatch,
        [_artifact_record(name="foo", workspace_dir="/tmp/sase_9", workspace_num=None)],
    )

    with (
        patch(
            "sase.running_field.get_workspace_directory_for_num",
            return_value=("/tmp/sase_primary", None),
        ),
        patch(
            "sase.workspace_provider.resolve_consistent_workspace_pair",
            return_value=None,
        ),
        pytest.raises(AgentSessionAttachError, match="Refusing to launch"),
    ):
        prepare_agent_session_attach_launch(
            "%i(reviewer, session=foo)\nReview",
            LaunchExecutionContext(
                cl_name="launcher",
                project_file="/tmp/sase.sase",
                project_name="sase",
            ),
            {},
        )


def test_agent_session_attach_launch_repairs_a_nested_managed_dir_to_its_owning_workspace(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A parent's own meta can record a directory nested inside a managed
    checkout -- not just the checkout root -- with no ``workspace_num``; the
    launch must repair via the real registry containment lookup to the
    owning checkout instead of raising ``AgentSessionAttachError`` (plan
    ``202609/monitor_nested_cwd_workspace_resolution.md``)."""
    monkeypatch.setenv("SASE_WORKSPACE_ROOT", str(tmp_path / "managed"))
    primary = tmp_path / "primary"
    primary.mkdir()
    workspace_dir = _register_workspace_checkout(primary, 9)
    nested = Path(workspace_dir) / "sase" / "repos" / "external" / "gh" / "x"
    nested.mkdir(parents=True)

    _patch_attach_snapshot(
        monkeypatch,
        [_artifact_record(name="foo", workspace_dir=str(nested), workspace_num=None)],
    )

    with patch(
        "sase.running_field.get_workspace_directory_for_num",
        return_value=(str(primary), None),
    ):
        context, _ = prepare_agent_session_attach_launch(
            "%i(reviewer, session=foo)\nReview",
            LaunchExecutionContext(
                cl_name="launcher",
                project_file="/tmp/sase.sase",
                project_name="sase",
            ),
            {},
        )

    assert context.workspace_dir == workspace_dir
    assert context.workspace_num == 9


def test_agent_session_attach_prefers_in_batch_parent_over_older_persisted_parent(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _patch_attach_snapshot(
        monkeypatch,
        [
            _artifact_record(
                name="foo",
                timestamp="20260701010101",
                artifact_dir="/tmp/sase/artifacts/ace-run/20260701010101",
                workspace_dir="/tmp/sase_7",
                workspace_num=7,
            )
        ],
    )
    sibling = _in_batch_sibling(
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
    _patch_attach_snapshot(monkeypatch, [])
    pending = [_in_batch_sibling()]

    first = resolve_agent_session_attach_plan(
        AgentSessionAttachDirective(parent="foo", suffix="@"),
        project_name="sase",
        pending_agent_session_parents=pending,
    )
    pending.append(
        _in_batch_sibling(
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
    _patch_attach_snapshot(monkeypatch, [_artifact_record(name="foo")])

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
    _patch_attach_snapshot(
        monkeypatch,
        [_artifact_record(name="foo", sdd_plan_path=parent_plan_path)],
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
    _patch_attach_snapshot(
        monkeypatch,
        [
            _artifact_record(
                name="other",
                agent_session=None,
                timestamp="20260701010000",
                artifact_dir="/tmp/sase/artifacts/ace-run/20260701010000",
            ),
            _artifact_record(
                name="",
                agent_session=None,
                timestamp="20260701010001",
                artifact_dir="/tmp/sase/artifacts/ace-run/20260701010001",
            ),
            _artifact_record(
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
        _artifact_record(
            name="",
            agent_session=None,
            timestamp="20260701020202",
            sdd_plan_path="sdd/plans/202609/unrelated.md",
        ),
        _artifact_record(
            name="foo",
            workflow_name="foo",
            agent_session="foo",
            timestamp="20260701010101",
            sdd_plan_path=matching_plan,
        ),
    ]

    assert agent_session_sase_plan(records, "foo") == matching_plan
