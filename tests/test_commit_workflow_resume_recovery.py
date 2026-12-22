"""Tests for CommitWorkflow.resume() recovery and idempotency paths."""

from __future__ import annotations

import json
import os
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from sase.workflows.commit import checkpoint
from sase.workflows.commit.workflow import CommitWorkflow, RunResult
from tests._commit_workflow_fixtures import (
    commit_artifacts_dir,  # noqa: F401 (imported for fixture discovery)
    no_commit_hooks,  # noqa: F401 (imported for fixture discovery)
)
from tests._commit_workflow_resume_helpers import (
    PROVIDER_TARGET,
    make_resume_provider,
    save_resume_checkpoint,
)


@pytest.fixture(autouse=True)
def _no_commit_hooks(no_commit_hooks):  # type: ignore[no-untyped-def]  # noqa: F811
    """Keep resume tracking independent of project hooks and shell PATH."""
    yield


@patch("sase.workflows.utils.get_project_from_workspace", return_value=None)
@patch(PROVIDER_TARGET)
def test_resume_handles_pull_request_path(
    mock_get: MagicMock,
    _mock_proj: MagicMock,
    artifacts_dir: Path,
    tmp_path: Path,
) -> None:
    provider = make_resume_provider(head_subject="feat: x")
    mock_get.return_value = provider

    save_resume_checkpoint(
        cwd=str(tmp_path),
        method="create_pull_request",
        payload={"name": "feat", "message": "feat: x"},
    )

    with (
        patch(
            "sase.workflows.commit._workflow_tracking.create_patch",
            return_value="proj_feat_1",
        ) as mock_cs,
        patch(
            "sase.workflows.commit._workflow_tracking.append_commits_entry"
        ) as mock_append,
        patch(
            "sase.workflows.commit._workflow_tracking.write_result_marker"
        ) as mock_marker,
    ):
        assert CommitWorkflow.resume() == RunResult.OK

    mock_cs.assert_called_once()
    mock_append.assert_not_called()
    assert mock_marker.call_count == 1


@patch(PROVIDER_TARGET)
def test_resume_is_idempotent_across_repeated_invocations(
    mock_get: MagicMock,
    artifacts_dir: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # The shared fixture must prevent an ambient after-commit hook from trying
    # to resolve an installed ``sase`` command during resume.
    monkeypatch.setenv("PATH", str(tmp_path / "empty-bin"))
    provider = make_resume_provider(head_subject="fix: bug")
    mock_get.return_value = provider

    save_resume_checkpoint(cwd=str(tmp_path), payload={"message": "fix: bug"})

    with (
        patch(
            "sase.workflows.commit._workflow_tracking.append_commits_entry",
            return_value="1",
        ),
        patch("sase.workflows.commit._workflow_tracking.write_result_marker"),
    ):
        assert CommitWorkflow.resume() == RunResult.OK

    # Second call has no checkpoint left — nothing to resume.
    assert CommitWorkflow.resume() == RunResult.FAILED


@patch(PROVIDER_TARGET)
def test_resume_tolerates_hg_missing_finalize_commit(
    mock_get: MagicMock, artifacts_dir: Path, tmp_path: Path
) -> None:
    provider = make_resume_provider(head_subject="fix: bug", finalize_raises=True)
    mock_get.return_value = provider

    save_resume_checkpoint(cwd=str(tmp_path), payload={"message": "fix: bug"})

    with (
        patch(
            "sase.workflows.commit._workflow_tracking.append_commits_entry",
            return_value="1",
        ),
        patch("sase.workflows.commit._workflow_tracking.write_result_marker"),
    ):
        assert CommitWorkflow.resume() == RunResult.OK

    assert not (artifacts_dir / "commit_state.json").exists()


@patch(PROVIDER_TARGET)
def test_resume_failed_finalize_returns_failed(
    mock_get: MagicMock, artifacts_dir: Path, tmp_path: Path
) -> None:
    provider = make_resume_provider(
        head_subject="fix: bug", finalize_result=(False, "push rejected")
    )
    mock_get.return_value = provider

    save_resume_checkpoint(cwd=str(tmp_path), payload={"message": "fix: bug"})

    assert CommitWorkflow.resume() == RunResult.FAILED
    # Tracking should NOT run when finalize fails.
    assert (artifacts_dir / "commit_state.json").exists()


@patch(PROVIDER_TARGET)
def test_resume_push_failure_records_unpushed_marker(
    mock_get: MagicMock, artifacts_dir: Path, tmp_path: Path
) -> None:
    provider = make_resume_provider(
        head_subject="fix: bug",
        finalize_result=(
            False,
            "commit " + "1" * 40 + " created locally; git push failed: refused",
        ),
    )
    provider.revision_id.side_effect = ["1" * 40, "2" * 40]
    mock_get.return_value = provider
    save_resume_checkpoint(
        cwd=str(tmp_path),
        payload={"message": "fix: bug"},
        primary_revision="0" * 40,
        operation_id="op-resume-1",
    )

    with patch(
        "sase.workflows.commit.commit_tracking._resolve_commit_created_at",
        return_value=None,
    ):
        assert CommitWorkflow.resume() == RunResult.FAILED

    loaded = checkpoint.checkpoint_load(str(artifacts_dir / "commit_state.json"))
    assert loaded is not None
    assert loaded.pre_dispatch_revision is None
    assert loaded.primary_revision == "0" * 40
    assert loaded.pushed is False
    assert loaded.commit_sha == "1" * 40
    assert loaded.commit_tree == "2" * 40
    assert loaded.operation_id == "op-resume-1"
    markers = json.loads((artifacts_dir / "commit_results.json").read_text())
    assert len(markers) == 1
    assert markers[0]["pushed"] is False
    assert markers[0]["commit_sha"] == "1" * 40
    assert markers[0]["operation_id"] == "op-resume-1"
    assert not (artifacts_dir / "commit_result.json").exists()


@patch(PROVIDER_TARGET)
def test_resume_updates_unpushed_marker_after_finalize(
    mock_get: MagicMock, artifacts_dir: Path, tmp_path: Path
) -> None:
    provider = make_resume_provider(head_subject="fix: bug")
    provider.revision_id.side_effect = ["a" * 40, "b" * 40]
    mock_get.return_value = provider
    marker = {
        "method": "create_commit",
        "run_id": artifacts_dir.name,
        "cwd": str(tmp_path),
        "result": "a" * 40,
        "commit_result": "a" * 40,
        "message": "fix: bug",
        "pushed": False,
        "dispatch_error": "git push failed: refused",
    }
    (artifacts_dir / "commit_results.json").write_text(
        json.dumps([marker]),
        encoding="utf-8",
    )

    save_resume_checkpoint(
        cwd=str(tmp_path),
        payload={"message": "fix: bug"},
        dispatch_result="a" * 40,
        pushed=False,
        dispatch_error="git push failed: refused",
    )

    with (
        patch(
            "sase.workflows.commit._workflow_tracking.append_commits_entry",
            return_value="1",
        ),
        patch(
            "sase.workflows.commit.commit_tracking._resolve_commit_created_at",
            return_value=None,
        ),
    ):
        assert CommitWorkflow.resume() == RunResult.OK

    results = json.loads((artifacts_dir / "commit_results.json").read_text())
    assert len(results) == 1
    assert results[0]["cwd"] == str(tmp_path)
    assert results[0]["result"] == "a" * 40
    assert results[0]["commit_sha"] == "a" * 40
    assert results[0]["commit_tree"] == "b" * 40
    assert results[0]["pushed"] is True
    assert "dispatch_error" not in results[0]
    assert not (artifacts_dir / "commit_state.json").exists()


def test_append_commits_entry_idempotent_on_resume(
    tmp_path: Path, artifacts_dir: Path
) -> None:
    """When the COMMITS drawer already has the expected entry, resume is a no-op."""
    from sase.workflows.commit.commit_tracking import append_commits_entry

    project_file = tmp_path / "proj.sase"
    initial = (
        "NAME: test-cl\n"
        "DESCRIPTION:\n  desc\n"
        "COMMITS:\n"
        "  (99) existing note\n"
        "STATUS: Pending\n"
    )
    project_file.write_text(initial)

    result = append_commits_entry(
        str(project_file),
        "test-cl",
        {"message": "fix: bug"},
        "create_commit",
        None,
        expected_entry_id="99",
    )
    assert result == "99"
    assert project_file.read_text() == initial


@patch(PROVIDER_TARGET)
def test_resume_detects_existing_patch_in_project_file(
    mock_get: MagicMock, artifacts_dir: Path, tmp_path: Path
) -> None:
    """Observation-level idempotency: skip create_patch if the name exists."""
    provider = make_resume_provider(head_subject="feat: x")
    mock_get.return_value = provider

    project_file = tmp_path / "proj.sase"
    project_file.write_text("NAME: proj_feat_1\nDESCRIPTION:\n  desc\nSTATUS: Draft\n")

    cp = checkpoint.CommitCheckpoint(
        method="create_pull_request",
        payload={"name": "feat", "message": "feat: x"},
        cwd=str(tmp_path),
        project_file=str(project_file),
        reserved_name="proj_feat_1",
    )
    checkpoint.checkpoint_save(cp)

    with (
        patch("sase.workflows.commit._workflow_tracking.create_patch") as mock_cs,
        patch("sase.workflows.commit._workflow_tracking.write_result_marker"),
    ):
        assert CommitWorkflow.resume() == RunResult.OK

    mock_cs.assert_not_called()


@patch(PROVIDER_TARGET)
def test_resume_attributes_markers_to_checkpointed_repo_not_process_cwd(
    mock_get: MagicMock,
    artifacts_dir: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A resume launched outside the checkpointed repo still records that repo."""
    provider = make_resume_provider(head_subject="fix: bug")
    provider.revision_id.return_value = "c" * 40
    mock_get.return_value = provider

    checkpoint_cwd = tmp_path / "plans"
    launch_dir = tmp_path / "workspace"
    checkpoint_cwd.mkdir()
    launch_dir.mkdir()
    monkeypatch.chdir(launch_dir)
    assert os.getcwd() != str(checkpoint_cwd)

    save_resume_checkpoint(cwd=str(checkpoint_cwd), payload={"message": "fix: bug"})

    with patch(
        "sase.workflows.commit._workflow_tracking.append_commits_entry",
        return_value="42",
    ):
        assert CommitWorkflow.resume() == RunResult.OK

    latest = json.loads((artifacts_dir / "commit_result.json").read_text())
    assert latest["cwd"] == str(checkpoint_cwd)
    assert latest["commit_sha"] == "c" * 40
    assert latest["commit_tree"] == "c" * 40
    assert latest["entry_id"] == "42"

    results = json.loads((artifacts_dir / "commit_results.json").read_text())
    assert len(results) == 1
    assert results[0]["cwd"] == str(checkpoint_cwd)
    assert results[0]["commit_sha"] == "c" * 40
    assert results[0]["commit_tree"] == "c" * 40
    assert results[0]["entry_id"] == "42"


def _init_bare_remote(remote: Path) -> None:
    import subprocess

    subprocess.run(["git", "init", "--bare", "-q", str(remote)], check=True)
    subprocess.run(
        ["git", "symbolic-ref", "HEAD", "refs/heads/main"],
        cwd=str(remote),
        capture_output=True,
        check=False,
    )


def _git(repo: Path, *args: str) -> None:
    import subprocess

    result = subprocess.run(
        ["git", "-C", str(repo), *args], capture_output=True, text=True
    )
    assert result.returncode == 0, f"git {args} failed: {result.stderr}"


def _init_live_repo(repo: Path, remote: Path) -> None:
    repo.mkdir(parents=True, exist_ok=True)
    _git(repo, "init", "-b", "main", "-q")
    _git(repo, "config", "user.name", "SASE Test")
    _git(repo, "config", "user.email", "sase-test@example.invalid")
    (repo / "f.txt").write_text("a\n", encoding="utf-8")
    _git(repo, "add", "f.txt")
    _git(repo, "commit", "-q", "-m", "initial")
    _git(repo, "remote", "add", "origin", str(remote))
    _git(repo, "push", "-q", "-u", "origin", "HEAD")


@patch(PROVIDER_TARGET)
def test_resume_adopts_unpushed_rebased_head(
    mock_get: MagicMock, artifacts_dir: Path, tmp_path: Path
) -> None:
    """The sase-1h7.3 case: a rebased HEAD left unpushed is published, not stranded."""

    remote = tmp_path / "remote.git"
    _init_bare_remote(remote)
    repo = tmp_path / "repo"
    _init_live_repo(repo, remote)
    message = (
        "fix: bug\n\nSASE_BEAD=sase-1h9.2\nSASE_TYPE=stitch\nSASE_AGENT=test.agent"
    )
    (repo / "f.txt").write_text("b\n", encoding="utf-8")
    _git(repo, "add", "f.txt")
    _git(repo, "commit", "-q", "-m", message)

    provider = make_resume_provider(head_subject="fix: bug", head_message=message)
    provider.revision_id.return_value = "c" * 40
    mock_get.return_value = provider
    save_resume_checkpoint(
        cwd=str(repo), payload={"message": message}, no_commit_dispatched=True
    )

    with (
        patch(
            "sase.workflows.commit.workflow_resume.git_changed_files",
            return_value=[],
        ),
        patch(
            "sase.workflows.commit._workflow_tracking.append_commits_entry",
            return_value="1",
        ),
        patch(
            "sase.workflows.commit._workflow_tracking.write_result_marker"
        ) as mock_marker,
    ):
        assert CommitWorkflow.resume() == RunResult.OK

    provider.finalize_commit.assert_called_once()
    provider.amend.assert_not_called()
    assert mock_marker.call_count == 2
    assert not (artifacts_dir / "commit_state.json").exists()


@patch(PROVIDER_TARGET)
def test_resume_adopts_agent_only_unpushed_head(
    mock_get: MagicMock, artifacts_dir: Path, tmp_path: Path
) -> None:
    """A new-style agent checkpoint with no TYPE adopts a matching unpushed stitch."""

    remote = tmp_path / "remote.git"
    _init_bare_remote(remote)
    repo = tmp_path / "repo"
    _init_live_repo(repo, remote)
    message = "fix: bug\n\nSASE_AGENT=test.agent"
    (repo / "f.txt").write_text("b\n", encoding="utf-8")
    _git(repo, "add", "f.txt")
    _git(repo, "commit", "-q", "-m", message)

    provider = make_resume_provider(head_subject="fix: bug", head_message=message)
    provider.revision_id.return_value = "c" * 40
    mock_get.return_value = provider
    save_resume_checkpoint(
        cwd=str(repo), payload={"message": message}, no_commit_dispatched=True
    )

    with (
        patch(
            "sase.workflows.commit.workflow_resume.git_changed_files",
            return_value=[],
        ),
        patch(
            "sase.workflows.commit._workflow_tracking.append_commits_entry",
            return_value="1",
        ),
        patch("sase.workflows.commit._workflow_tracking.write_result_marker"),
    ):
        assert CommitWorkflow.resume() == RunResult.OK

    provider.finalize_commit.assert_called_once()
    provider.amend.assert_not_called()
    assert not (artifacts_dir / "commit_state.json").exists()


@patch(PROVIDER_TARGET)
def test_resume_rejects_same_agent_type_sdd_at_head(
    mock_get: MagicMock,
    artifacts_dir: Path,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Same AGENT/MODEL with an explicit non-stitch TYPE is not adopted."""

    remote = tmp_path / "remote.git"
    _init_bare_remote(remote)
    repo = tmp_path / "repo"
    _init_live_repo(repo, remote)
    (repo / "f.txt").write_text("b\n", encoding="utf-8")
    _git(repo, "add", "f.txt")
    _git(
        repo,
        "commit",
        "-q",
        "-m",
        "fix: bug\n\nSASE_AGENT=test.agent\nSASE_TYPE=sdd",
    )

    provider = make_resume_provider(head_subject="fix: bug")
    mock_get.return_value = provider
    save_resume_checkpoint(
        cwd=str(repo),
        payload={"message": "fix: bug\n\nSASE_AGENT=test.agent"},
        no_commit_dispatched=True,
    )

    with patch(
        "sase.workflows.commit.workflow_resume.git_changed_files",
        return_value=[],
    ):
        assert CommitWorkflow.resume() == RunResult.FAILED

    provider.finalize_commit.assert_not_called()
    provider.amend.assert_not_called()
    assert (artifacts_dir / "commit_state.json").exists()
    assert "sase stitch create --resume" in capsys.readouterr().out


@patch(PROVIDER_TARGET)
def test_resume_rejects_same_agent_type_sdd_earlier_in_range(
    mock_get: MagicMock,
    artifacts_dir: Path,
    tmp_path: Path,
) -> None:
    """A conflicting TYPE earlier in the unpushed range fails closed."""

    remote = tmp_path / "remote.git"
    _init_bare_remote(remote)
    repo = tmp_path / "repo"
    _init_live_repo(repo, remote)
    (repo / "f.txt").write_text("b\n", encoding="utf-8")
    _git(repo, "add", "f.txt")
    _git(
        repo,
        "commit",
        "-q",
        "-m",
        "fix: bug\n\nSASE_AGENT=test.agent\nSASE_TYPE=sdd",
    )
    (repo / "f.txt").write_text("c\n", encoding="utf-8")
    _git(repo, "add", "f.txt")
    _git(repo, "commit", "-q", "-m", "fix: bug\n\nSASE_AGENT=test.agent")

    provider = make_resume_provider(head_subject="fix: bug")
    mock_get.return_value = provider
    save_resume_checkpoint(
        cwd=str(repo),
        payload={"message": "fix: bug\n\nSASE_AGENT=test.agent"},
        no_commit_dispatched=True,
    )

    with patch(
        "sase.workflows.commit.workflow_resume.git_changed_files",
        return_value=[],
    ):
        assert CommitWorkflow.resume() == RunResult.FAILED

    provider.finalize_commit.assert_not_called()
    provider.amend.assert_not_called()
    assert (artifacts_dir / "commit_state.json").exists()


@patch(PROVIDER_TARGET)
def test_resume_rejects_older_untyped_pr_patch(
    mock_get: MagicMock,
    artifacts_dir: Path,
    tmp_path: Path,
) -> None:
    """An older untyped commit with a PATCH the checkpoint lacks is foreign."""

    remote = tmp_path / "remote.git"
    _init_bare_remote(remote)
    repo = tmp_path / "repo"
    _init_live_repo(repo, remote)
    (repo / "f.txt").write_text("b\n", encoding="utf-8")
    _git(repo, "add", "f.txt")
    _git(
        repo,
        "commit",
        "-q",
        "-m",
        "fix: bug\n\nSASE_AGENT=test.agent\nSASE_PATCH=feat-x",
    )
    (repo / "f.txt").write_text("c\n", encoding="utf-8")
    _git(repo, "add", "f.txt")
    _git(repo, "commit", "-q", "-m", "fix: bug\n\nSASE_AGENT=test.agent")

    provider = make_resume_provider(head_subject="fix: bug")
    mock_get.return_value = provider
    save_resume_checkpoint(
        cwd=str(repo),
        payload={"message": "fix: bug\n\nSASE_AGENT=test.agent"},
        no_commit_dispatched=True,
    )

    with patch(
        "sase.workflows.commit.workflow_resume.git_changed_files",
        return_value=[],
    ):
        assert CommitWorkflow.resume() == RunResult.FAILED

    provider.finalize_commit.assert_not_called()
    provider.amend.assert_not_called()
    assert (artifacts_dir / "commit_state.json").exists()


def test_adopt_rejects_conflicting_type_on_refreshed_scan(
    tmp_path: Path,
) -> None:
    """The post-repair scan enforces the same conflicting-TYPE guard."""

    from sase.workflows.commit.checkpoint import CommitCheckpoint
    from sase.workflows.commit._workflow_resume_adoption import (
        adopt_unpushed_head_if_owned,
    )

    checkpoint_message = "fix: bug\n\nSASE_AGENT=test.agent"
    cp = CommitCheckpoint(
        method="create_commit",
        payload={"message": checkpoint_message},
        cwd=str(tmp_path),
    )
    provider = MagicMock()
    provider.get_description.return_value = (
        True,
        "fix: bug\n\nUpdated body, no footer.",
    )
    provider.amend.return_value = (True, None)
    head_missing = ("aaa", "tree", "fix: bug\n\nUpdated body, no footer.")
    refreshed = (("bbb", "tree", "fix: bug\n\nSASE_AGENT=test.agent\nSASE_TYPE=sdd"),)
    with patch(
        "sase.workflows.commit._workflow_resume_adoption.unpushed_records_after_managed_baseline",
        return_value=refreshed,
    ):
        assert (
            adopt_unpushed_head_if_owned(cp, provider, "git", (head_missing,)) is False
        )


@patch(PROVIDER_TARGET)
def test_resume_provenance_mismatch_fails_closed_and_keeps_checkpoint(
    mock_get: MagicMock,
    artifacts_dir: Path,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Foreign unpushed work is never adopted: fail closed and keep the checkpoint."""

    remote = tmp_path / "remote.git"
    _init_bare_remote(remote)
    repo = tmp_path / "repo"
    _init_live_repo(repo, remote)
    (repo / "f.txt").write_text("b\n", encoding="utf-8")
    _git(repo, "add", "f.txt")
    _git(
        repo,
        "commit",
        "-q",
        "-m",
        "fix: bug\n\nSASE_BEAD=other\nSASE_TYPE=stitch\nSASE_AGENT=other",
    )

    provider = make_resume_provider(head_subject="fix: bug")
    mock_get.return_value = provider
    save_resume_checkpoint(
        cwd=str(repo),
        payload={
            "message": "fix: bug\n\nSASE_BEAD=sase-1h9.2\nSASE_TYPE=stitch\nSASE_AGENT=test.agent"
        },
        no_commit_dispatched=True,
    )

    with patch(
        "sase.workflows.commit.workflow_resume.git_changed_files",
        return_value=[],
    ):
        assert CommitWorkflow.resume() == RunResult.FAILED

    provider.finalize_commit.assert_not_called()
    provider.amend.assert_not_called()
    assert (artifacts_dir / "commit_state.json").exists()
    assert "sase stitch create --resume" in capsys.readouterr().out
