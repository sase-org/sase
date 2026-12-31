"""Swarm-owner checks for bead return, close, and finalizer bead actions."""

from __future__ import annotations

import argparse
import json
from copy import deepcopy
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest

from sase.agent.launch_bead import (
    LAUNCH_BEAD_ID_FIELD,
    SWARM_OWNER_FIELD,
)
from sase.bead import cli as bead_cli
from sase.bead.close_provenance import (
    ARTIFACTS_DIR_ENV_VAR,
    RECOVERY_ARTIFACTS_DIR_ENV_VAR,
)
from sase.bead.model import BeadTier, Issue, IssueType, PhaseSize, Status
from sase.bead.project import BeadProject
from sase.bead.swarm_owner import swarm_owner_refusal
from sase.core.finalizer_wire import (
    FINALIZER_WIRE_SCHEMA_VERSION,
    FinalizerAssignedBeadWire,
    FinalizerContextWire,
    FinalizerInstancePolicyWire,
    FinalizerObligationWire,
    FinalizerPayloadRequirementWire,
    FinalizerPlanEntryWire,
    FinalizerPlanWire,
)
from sase.finalizers.declaration_manifest_commit import (
    validate_commit_bead_decisions_for_prepare,
    validate_provider_payloads,
)
from sase.finalizers.declaration_store import (
    FinalizerDeclarationError,
    HostRepositoryRecord,
)
from sase.main.parser import create_parser
from sase.ops.commands.bead import _run_apply_status
from sase.workflows.commit.bead_hooks import (
    BeadActionPolicyError,
    BeadCloseFacts,
    close_assigned_bead_after_commit,
    validate_bead_action_before_commit,
)


def _write_meta(directory: Path, meta: dict[str, Any]) -> Path:
    directory.mkdir(parents=True, exist_ok=True)
    (directory / "agent_meta.json").write_text(json.dumps(meta), encoding="utf-8")
    return directory


def _create_task(project_dir: Path, title: str = "Swarm task") -> Issue:
    with BeadProject(project_dir) as project:
        return project.create(
            title,
            IssueType.TASK,
            size=PhaseSize.SMALL,
            task_type="bug",
            creation_reason="Swarm owner return check test",
        )


def _run_return(issue_id: str) -> None:
    args = create_parser().parse_args(
        [
            "bead",
            "return",
            issue_id,
            "-o",
            "done",
            "-s",
            "Completed the task",
            "-v",
            "Run the targeted tests",
            "-e",
            "abcdef1",
        ]
    )
    bead_cli.handle_bead_return(args)


def _run_close(argv: list[str]) -> None:
    args = create_parser().parse_args(["bead", "close", *argv])
    bead_cli.handle_bead_close(args)


def _run_update(argv: list[str]) -> None:
    args = create_parser().parse_args(["bead", "update", *argv])
    bead_cli.handle_bead_update(args)


def _finalizer_fixtures(
    bead_id: str,
    repo_dir: Path,
    *,
    bead_action: str = "close",
) -> tuple[
    FinalizerPlanWire,
    FinalizerContextWire,
    dict[str, Any],
    list[HostRepositoryRecord],
]:
    repo_id = "main:repo"
    policy = FinalizerInstancePolicyWire(max_attempts=1)
    plan = FinalizerPlanWire(
        schema_version=FINALIZER_WIRE_SCHEMA_VERSION,
        entries=[
            FinalizerPlanEntryWire(
                instance_id="commit",
                provider_ref="builtin@commit",
                after=[],
                policy=policy,
                selector_index=0,
                resolved_index=0,
            )
        ],
        plan_digest="plan-digest-1",
    )
    context = FinalizerContextWire(
        schema_version=FINALIZER_WIRE_SCHEMA_VERSION,
        run_id="20261231010000",
        agent_id=f"{bead_id}.opus",
        turn_nonce="nonce-1",
        plan_digest="plan-digest-1",
        context_digest="ctx-digest-1",
        requirements=[
            FinalizerPayloadRequirementWire(
                instance_id="commit",
                trigger="dirty_repository",
                submission_required=True,
            )
        ],
        obligations=[
            FinalizerObligationWire(
                obligation_id=repo_id,
                kind="repository",
                paths=["file.py"],
                digest="repo-digest-1",
            )
        ],
        assigned_bead=FinalizerAssignedBeadWire(
            bead_id=bead_id,
            primary_repo_obligation_id=repo_id,
        ),
    )
    envelope = {
        "payloads": [
            {
                "instance_id": "commit",
                "payload": {
                    "repositories": [
                        {
                            "repo_id": repo_id,
                            "action": "commit",
                            "message": "feat(test): finish task",
                            "bead_action": bead_action,
                        }
                    ],
                    "deferrals": [],
                },
            }
        ]
    }
    host_records = [
        HostRepositoryRecord(
            obligation_id=repo_id,
            name="repo",
            path=str(repo_dir),
            kind="main",
        )
    ]
    return plan, context, envelope, host_records


# --- Shared refusal function ----------------------------------------------


def test_refuses_non_owner_member_with_exact_message(tmp_path: Path) -> None:
    meta_dir = _write_meta(
        tmp_path / "opus",
        {
            "name": "dev-9.opus",
            LAUNCH_BEAD_ID_FIELD: "dev-9",
            SWARM_OWNER_FIELD: "dev-9.land",
        },
    )
    assert swarm_owner_refusal("dev-9", artifacts_dir=meta_dir) == (
        "dev-9.opus is part of the swarm for dev-9. "
        "Its owner, dev-9.land, returns the task."
    )


@pytest.mark.parametrize(
    ("caller_name", "owner_name"),
    [
        ("dev-9.opus.r0", "dev-9.land"),
        ("dev-9.opus--mon_1", "dev-9.land"),
        ("dev-9.opus.r0--code", "dev-9.land"),
        ("dev-9.land.opus", "dev-9.land"),
        ("dev-9.r2", "dev-9.r1"),
        ("dev-9.r2.r0", "dev-9.r1"),
    ],
)
def test_refuses_non_owner_variants_and_sibling_retry_shaped_steps(
    tmp_path: Path,
    caller_name: str,
    owner_name: str,
) -> None:
    meta_dir = _write_meta(
        tmp_path / "member",
        {
            "name": caller_name,
            LAUNCH_BEAD_ID_FIELD: "dev-9",
            SWARM_OWNER_FIELD: owner_name,
        },
    )
    assert swarm_owner_refusal("dev-9", artifacts_dir=meta_dir) == (
        f"{caller_name} is part of the swarm for dev-9. "
        f"Its owner, {owner_name}, returns the task."
    )


def test_allows_unrelated_bead_from_non_owner_member(tmp_path: Path) -> None:
    meta_dir = _write_meta(
        tmp_path / "opus",
        {
            "name": "dev-9.opus",
            LAUNCH_BEAD_ID_FIELD: "dev-9",
            SWARM_OWNER_FIELD: "dev-9.land",
        },
    )
    assert swarm_owner_refusal("dev-10", artifacts_dir=meta_dir) is None


def test_uses_recovery_artifacts_dir_env_when_present(tmp_path: Path) -> None:
    source_dir = _write_meta(
        tmp_path / "source",
        {
            "name": "dev-9.opus",
            LAUNCH_BEAD_ID_FIELD: "dev-9",
            SWARM_OWNER_FIELD: "dev-9.land",
        },
    )
    monitor_dir = _write_meta(tmp_path / "monitor", {"name": "dev-9.land--mon_1"})
    env = {
        ARTIFACTS_DIR_ENV_VAR: str(monitor_dir),
        RECOVERY_ARTIFACTS_DIR_ENV_VAR: str(source_dir),
    }
    assert swarm_owner_refusal("dev-9", env=env) == (
        "dev-9.opus is part of the swarm for dev-9. "
        "Its owner, dev-9.land, returns the task."
    )


def test_metadata_name_wins_over_ambient_agent_name_env(tmp_path: Path) -> None:
    meta_dir = _write_meta(
        tmp_path / "opus",
        {
            "name": "dev-9.opus",
            LAUNCH_BEAD_ID_FIELD: "dev-9",
            SWARM_OWNER_FIELD: "dev-9.land",
        },
    )
    env = {
        ARTIFACTS_DIR_ENV_VAR: str(meta_dir),
        "SASE_AGENT_NAME": "dev-9.land",
    }
    assert swarm_owner_refusal("dev-9", env=env) == (
        "dev-9.opus is part of the swarm for dev-9. "
        "Its owner, dev-9.land, returns the task."
    )


# --- CLI return, close, update, apply-status refusals ---------------------


def test_cli_return_refuses_non_owner_full_and_shorthand_without_writing(
    project_dir: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    issue = _create_task(project_dir)
    owner = f"{issue.id}.land"
    member = f"{issue.id}.opus"
    meta_dir = _write_meta(
        tmp_path / "opus",
        {
            "name": member,
            LAUNCH_BEAD_ID_FIELD: issue.id,
            SWARM_OWNER_FIELD: owner,
        },
    )
    monkeypatch.setenv(ARTIFACTS_DIR_ENV_VAR, str(meta_dir))
    shorthand = issue.id.rsplit("-", 1)[-1]
    expected = (
        f"Error: {member} is part of the swarm for {issue.id}. "
        f"Its owner, {owner}, returns the task."
    )

    with patch("sase.bead.cli_crud_return.auto_commit_bead_store") as auto_commit:
        for target in (issue.id, shorthand):
            with pytest.raises(SystemExit) as exc_info:
                _run_return(target)
            assert exc_info.value.code == 1
            assert capsys.readouterr().err.strip() == expected

    auto_commit.assert_not_called()
    with BeadProject(project_dir) as project:
        assert project.show(issue.id).return_record is None


def test_cli_close_refuses_non_owner_full_shorthand_and_canceled(
    project_dir: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    issue = _create_task(project_dir)
    other = _create_task(project_dir, title="Unrelated sibling task")
    owner = f"{issue.id}.land"
    member = f"{issue.id}.opus"
    meta_dir = _write_meta(
        tmp_path / "opus",
        {
            "name": member,
            LAUNCH_BEAD_ID_FIELD: issue.id,
            SWARM_OWNER_FIELD: owner,
        },
    )
    monkeypatch.setenv(ARTIFACTS_DIR_ENV_VAR, str(meta_dir))
    shorthand = issue.id.rsplit("-", 1)[-1]
    expected = (
        f"Error: {member} is part of the swarm for {issue.id}. "
        f"Its owner, {owner}, returns the task."
    )

    with patch("sase.bead.cli_crud_lifecycle.auto_commit_bead_store") as auto_commit:
        for argv in (
            [issue.id],
            [shorthand],
            [other.id, issue.id],
            [issue.id, "--resolution", "canceled", "--reason", "nope"],
            [issue.id, "--note", "trying to close"],
        ):
            with pytest.raises(SystemExit) as exc_info:
                _run_close(argv)
            assert exc_info.value.code == 1
            assert capsys.readouterr().err.strip() == expected

    auto_commit.assert_not_called()
    with BeadProject(project_dir) as project:
        stored = project.show(issue.id)
        assert stored.status is Status.OPEN
        assert stored.notes == []
        assert project.show(other.id).status is Status.OPEN


def test_cli_close_phases_refuses_non_owner_for_selected_phase(
    project_dir: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    with BeadProject(project_dir) as project:
        epic = project.create(
            "Epic",
            IssueType.PLAN,
            tier=BeadTier.EPIC,
            creation_reason="Phase close test",
        )
        phase = project.create(
            "Phase 1",
            IssueType.PHASE,
            parent_id=epic.id,
            description="p1: work",
            creation_reason="Phase close test",
        )
    owner = f"{phase.id}.land"
    member = f"{phase.id}.opus"
    meta_dir = _write_meta(
        tmp_path / "opus",
        {
            "name": member,
            LAUNCH_BEAD_ID_FIELD: phase.id,
            SWARM_OWNER_FIELD: owner,
        },
    )
    monkeypatch.setenv(ARTIFACTS_DIR_ENV_VAR, str(meta_dir))

    with pytest.raises(SystemExit) as exc_info:
        _run_close([epic.id, "--phases", "1"])

    assert exc_info.value.code == 1
    assert capsys.readouterr().err.strip() == (
        f"Error: {member} is part of the swarm for {phase.id}. "
        f"Its owner, {owner}, returns the task."
    )
    with BeadProject(project_dir) as project:
        assert project.show(phase.id).status is Status.OPEN


def test_cli_update_closed_and_apply_status_closed_refuse_non_owner(
    project_dir: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    issue = _create_task(project_dir)
    owner = f"{issue.id}.land"
    member = f"{issue.id}.opus"
    meta_dir = _write_meta(
        tmp_path / "opus",
        {
            "name": member,
            LAUNCH_BEAD_ID_FIELD: issue.id,
            SWARM_OWNER_FIELD: owner,
        },
    )
    monkeypatch.setenv(ARTIFACTS_DIR_ENV_VAR, str(meta_dir))
    expected_msg = (
        f"{member} is part of the swarm for {issue.id}. "
        f"Its owner, {owner}, returns the task."
    )

    from sase.main.bead_fast_path import try_handle_bead_fast_path

    assert try_handle_bead_fast_path(["update", issue.id, "-s", "closed"]) is None
    with monkeypatch.context() as mp:
        mp.setenv("SASE_BEAD_EVENT_ORIGIN", "host")
        assert try_handle_bead_fast_path(["update", issue.id, "-s", "closed"]) is None

    shorthand = issue.id.rsplit("-", 1)[-1]
    for target in (issue.id, shorthand):
        with pytest.raises(SystemExit) as exc_info:
            _run_update([target, "--status", "closed"])
        assert exc_info.value.code == 1
        assert capsys.readouterr().err.strip() == f"Error: {expected_msg}"

        apply_result = _run_apply_status(
            argparse.Namespace(bead_id=target, status="closed")
        )
        assert not isinstance(apply_result, tuple)
        assert apply_result.success is False
        assert apply_result.exit_code == 1
        assert apply_result.message == expected_msg

    # Non-close updates are unaffected by the swarm-owner return/close guard.
    _run_update([issue.id, "--note", "Intermediate finding from opus"])
    with BeadProject(project_dir) as project:
        stored = project.show(issue.id)
        assert stored.status is Status.OPEN
        assert len(stored.notes) == 1


# --- Finalizer bead action & commit bead hooks ----------------------------


def test_finalizer_validation_refuses_close_for_non_owner_and_allows_keep(
    tmp_path: Path,
) -> None:
    meta_dir = _write_meta(
        tmp_path / "opus",
        {
            "name": "dev-9.opus",
            LAUNCH_BEAD_ID_FIELD: "dev-9",
            SWARM_OWNER_FIELD: "dev-9.land",
        },
    )
    plan, context, envelope, host_records = _finalizer_fixtures(
        "dev-9", tmp_path, bead_action="close"
    )
    expected = (
        "dev-9.opus is part of the swarm for dev-9. "
        "Its owner, dev-9.land, returns the task."
    )

    with pytest.raises(FinalizerDeclarationError) as submit_exc:
        validate_provider_payloads(
            plan,
            context,
            envelope,
            host_records=host_records,
            artifacts_dir=meta_dir,
        )
    assert submit_exc.value.code == "commit_bead_action_invalid"
    assert str(submit_exc.value) == expected

    with pytest.raises(FinalizerDeclarationError) as prepare_exc:
        validate_commit_bead_decisions_for_prepare(
            plan,
            context,
            envelope,
            host_records=host_records,
            artifacts_dir=meta_dir,
        )
    assert prepare_exc.value.code == "commit_bead_action_invalid"
    assert str(prepare_exc.value) == expected

    keep_envelope = deepcopy(envelope)
    keep_envelope["payloads"][0]["payload"]["repositories"][0]["bead_action"] = "keep"
    validate_provider_payloads(
        plan,
        context,
        keep_envelope,
        host_records=host_records,
        artifacts_dir=meta_dir,
    )
    validate_commit_bead_decisions_for_prepare(
        plan,
        context,
        keep_envelope,
        host_records=host_records,
        artifacts_dir=meta_dir,
    )


def test_commit_bead_hooks_refuse_close_for_non_owner(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    meta_dir = _write_meta(
        tmp_path / "opus",
        {
            "name": "dev-9.opus",
            LAUNCH_BEAD_ID_FIELD: "dev-9",
            SWARM_OWNER_FIELD: "dev-9.land",
        },
    )
    monkeypatch.setenv(ARTIFACTS_DIR_ENV_VAR, str(meta_dir))
    monkeypatch.setenv("SASE_ACTIVE_PROJECT_DIR", str(tmp_path))
    payload = {
        "message": "feat(test): work",
        "bead_id": "dev-9",
        "bead_action": "close",
    }

    with (
        patch(
            "sase.workflows.commit.bead_hooks.get_repo_root",
            return_value=str(tmp_path),
        ),
        patch("sase.workflows.commit.bead_hooks.bead_close_facts") as facts,
        patch("sase.workflows.commit.bead_hooks.print_status") as status,
    ):
        assert validate_bead_action_before_commit(payload, str(tmp_path)) is False
        with pytest.raises(
            BeadActionPolicyError,
            match=(
                r"dev-9\.opus is part of the swarm for dev-9\. "
                r"Its owner, dev-9\.land, returns the task\."
            ),
        ):
            close_assigned_bead_after_commit(
                payload, str(tmp_path), method="create_commit", strict=True
            )
    facts.assert_not_called()
    assert any(
        "dev-9.opus is part of the swarm for dev-9. Its owner, dev-9.land, returns the task."
        in str(call.args[0])
        for call in status.call_args_list
    )


@pytest.mark.parametrize(
    "caller_name",
    ["dev-9.land", "dev-9.land--code", "dev-9.land.r0"],
)
def test_finalizer_and_commit_hooks_allow_close_for_owner_turns_and_retries(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caller_name: str,
) -> None:
    meta_dir = _write_meta(
        tmp_path / f"owner_{caller_name}",
        {
            "name": caller_name,
            LAUNCH_BEAD_ID_FIELD: "dev-9",
            SWARM_OWNER_FIELD: "dev-9.land",
        },
    )
    plan, context, envelope, host_records = _finalizer_fixtures(
        "dev-9", tmp_path, bead_action="close"
    )
    ready_facts = BeadCloseFacts(
        "in_progress", return_required=False, return_present=True
    )
    with patch(
        "sase.finalizers.declaration_manifest_commit._assigned_bead_close_facts",
        return_value=ready_facts,
    ):
        validate_provider_payloads(
            plan,
            context,
            envelope,
            host_records=host_records,
            artifacts_dir=meta_dir,
        )
        validate_commit_bead_decisions_for_prepare(
            plan,
            context,
            envelope,
            host_records=host_records,
            artifacts_dir=meta_dir,
        )

    monkeypatch.setenv(ARTIFACTS_DIR_ENV_VAR, str(meta_dir))
    monkeypatch.setenv("SASE_ACTIVE_PROJECT_DIR", str(tmp_path))
    payload = {
        "message": "feat(test): finish task",
        "bead_id": "dev-9",
        "bead_action": "close",
    }
    with (
        patch(
            "sase.workflows.commit.bead_hooks.get_repo_root",
            return_value=str(tmp_path),
        ),
        patch(
            "sase.workflows.commit.bead_hooks.bead_close_facts",
            return_value=ready_facts,
        ),
    ):
        assert validate_bead_action_before_commit(payload, str(tmp_path)) is True


def test_owner_check_handles_qualified_owner_and_member_spellings(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from sase.core.agent_identity_facade import AgentOwnerIdentity

    monkeypatch.setattr(
        "sase.config.get_agent_owner_identity",
        lambda: AgentOwnerIdentity(username="alice", machine_name="athena"),
    )
    owner_dir = _write_meta(
        tmp_path / "qualified_owner",
        {
            "name": "alice.athena.dev-9.land--code",
            LAUNCH_BEAD_ID_FIELD: "dev-9",
            SWARM_OWNER_FIELD: "dev-9.land",
        },
    )
    assert swarm_owner_refusal("dev-9", artifacts_dir=owner_dir) is None

    retried_owner_dir = _write_meta(
        tmp_path / "qualified_retried_owner",
        {
            "name": "alice.athena.dev-9.land.r0",
            LAUNCH_BEAD_ID_FIELD: "dev-9",
            SWARM_OWNER_FIELD: "dev-9.land",
        },
    )
    assert swarm_owner_refusal("dev-9", artifacts_dir=retried_owner_dir) is None

    member_dir = _write_meta(
        tmp_path / "qualified_member",
        {
            "name": "alice.athena.dev-9.opus",
            LAUNCH_BEAD_ID_FIELD: "dev-9",
            SWARM_OWNER_FIELD: "alice.athena.dev-9.land",
        },
    )
    assert swarm_owner_refusal("dev-9", artifacts_dir=member_dir) == (
        "dev-9.opus is part of the swarm for dev-9. "
        "Its owner, dev-9.land, returns the task."
    )
