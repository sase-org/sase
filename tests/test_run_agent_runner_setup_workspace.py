import os
import tempfile
from pathlib import Path
from unittest.mock import patch

import pytest

from sase.axe.run_agent_runner_setup import (
    capture_sdd_base_sha,
    prepare_workspace_if_needed,
)
from sase.axe.runner_workspace import WorkspacePreparationError
from sase.core.occupancy_guard import WorkspaceOccupiedError
from sase.running_field import WorkspaceClaim
from sase.sdd.store import SddStore
from sase.workspace_provider.occupant import new_occupant_record, write_occupant_record


def _project_file_with_claim(tmp_path: Path, claim: WorkspaceClaim) -> str:
    with tempfile.NamedTemporaryFile(
        dir=tmp_path, mode="w", delete=False, suffix=".sase"
    ) as f:
        f.write("# Test Project\n\nRUNNING:\n")
        f.write(claim.to_line() + "\n")
        f.write("NAME: Test Feature\nDESCRIPTION:\n  Test\nSTATUS: Ready\n")
        return f.name


def test_prepare_workspace_if_needed_invokes_strict_sdd_clone_after_clear() -> None:
    calls: list[tuple[str, object]] = []

    def prepare_workspace(*args: object, **kwargs: object) -> bool:
        calls.append(("prepare", args))
        return True

    def ensure_workspace_sdd_clone(
        workspace_dir: str, workspace_num: int, *, strict: bool = False
    ) -> None:
        calls.append(("clone", (workspace_dir, workspace_num, strict)))

    def clear_workspace_repos(
        workspace_dir: str,
        workspace_num: int,
        *,
        nested_already_preserved: bool = False,
    ) -> None:
        calls.append(
            ("clear", (workspace_dir, workspace_num, nested_already_preserved))
        )

    with (
        patch(
            "sase.axe.run_agent_runner_setup_workspace.prepare_workspace",
            side_effect=prepare_workspace,
        ),
        patch(
            "sase.sdd.store.ensure_workspace_sdd_clone",
            side_effect=ensure_workspace_sdd_clone,
        ),
        patch(
            "sase.linked_repos.clear_workspace_repos",
            side_effect=clear_workspace_repos,
        ),
    ):
        prepare_workspace_if_needed(
            workspace_dir="/tmp/workspace",
            workspace_num=7,
            cl_name="feature",
            update_target="main",
            project_name="sase",
            is_home_mode=False,
            retry_handoff=None,
        )

    assert calls == [
        ("prepare", ("/tmp/workspace", "feature", "main")),
        ("clear", ("/tmp/workspace", 7, True)),
        ("clone", ("/tmp/workspace", 7, True)),
    ]


def test_prepare_workspace_if_needed_skips_sdd_clone_for_home_mode() -> None:
    with (
        patch("sase.axe.run_agent_runner_setup_workspace.prepare_workspace") as prepare,
        patch("sase.sdd.store.ensure_workspace_sdd_clone") as ensure_clone,
        patch("sase.linked_repos.clear_workspace_repos") as clear_repos,
    ):
        prepare_workspace_if_needed(
            workspace_dir="/tmp/workspace",
            workspace_num=7,
            cl_name="feature",
            update_target="main",
            project_name="sase",
            is_home_mode=True,
            retry_handoff=None,
        )

    prepare.assert_not_called()
    clear_repos.assert_not_called()
    ensure_clone.assert_not_called()


def test_prepare_workspace_if_needed_skips_sdd_clone_for_retry_handoff() -> None:
    with (
        patch("sase.axe.run_agent_runner_setup_workspace.prepare_workspace") as prepare,
        patch("sase.sdd.store.ensure_workspace_sdd_clone") as ensure_clone,
        patch("sase.linked_repos.clear_workspace_repos") as clear_repos,
    ):
        prepare_workspace_if_needed(
            workspace_dir="/tmp/workspace",
            workspace_num=7,
            cl_name="feature",
            update_target="main",
            project_name="sase",
            is_home_mode=False,
            retry_handoff=object(),
        )

    prepare.assert_not_called()
    clear_repos.assert_not_called()
    ensure_clone.assert_not_called()


def test_prepare_workspace_if_needed_refuses_when_checkout_is_occupied(
    tmp_path: Path,
) -> None:
    workspace_dir = tmp_path / "workspace"
    workspace_dir.mkdir()
    other_pid = os.getppid()
    project_file = _project_file_with_claim(
        tmp_path,
        WorkspaceClaim(
            workspace_num=7,
            workflow="ace(run)-other",
            cl_name="feature",
            pid=other_pid,
            artifacts_timestamp="ts",
        ),
    )
    write_occupant_record(
        str(workspace_dir),
        new_occupant_record(
            pid=other_pid,
            workflow="ace(run)-other",
            project="sase",
            workspace_num=7,
            agent_name="rival-agent",
        ),
    )

    with (
        patch("sase.axe.run_agent_runner_setup_workspace.prepare_workspace") as prepare,
        pytest.raises(WorkspaceOccupiedError, match="rival-agent"),
    ):
        prepare_workspace_if_needed(
            workspace_dir=str(workspace_dir),
            workspace_num=7,
            cl_name="feature",
            update_target="main",
            project_name="sase",
            project_file=project_file,
            workflow_name="ace(run)-mine",
            artifacts_timestamp="mine-ts",
            is_home_mode=False,
            retry_handoff=None,
        )

    prepare.assert_not_called()


def test_prepare_workspace_if_needed_proceeds_when_occupant_is_caller(
    tmp_path: Path,
) -> None:
    workspace_dir = tmp_path / "workspace"
    workspace_dir.mkdir()
    project_file = _project_file_with_claim(
        tmp_path,
        WorkspaceClaim(
            workspace_num=7,
            workflow="ace(run)-mine",
            cl_name="feature",
            pid=os.getpid(),
            artifacts_timestamp="mine-ts",
        ),
    )
    write_occupant_record(
        str(workspace_dir),
        new_occupant_record(
            pid=os.getpid(),
            workflow="ace(run)-mine",
            project="sase",
            workspace_num=7,
        ),
    )

    with (
        patch(
            "sase.axe.run_agent_runner_setup_workspace.prepare_workspace",
            return_value=True,
        ) as prepare,
        patch("sase.sdd.store.ensure_workspace_sdd_clone"),
        patch("sase.linked_repos.clear_workspace_repos"),
    ):
        prepare_workspace_if_needed(
            workspace_dir=str(workspace_dir),
            workspace_num=7,
            cl_name="feature",
            update_target="main",
            project_name="sase",
            project_file=project_file,
            workflow_name="ace(run)-mine",
            artifacts_timestamp="mine-ts",
            is_home_mode=False,
            retry_handoff=None,
        )

    prepare.assert_called_once()


def test_capture_sdd_base_sha_for_sidecar_repo(tmp_path: Path) -> None:
    sdd_repo = tmp_path / "workspace" / ".sase" / "sdd"
    sdd_repo.mkdir(parents=True)
    _git(sdd_repo, "git", "init")
    _git(sdd_repo, "git", "config", "user.email", "test@example.com")
    _git(sdd_repo, "git", "config", "user.name", "Test User")
    (sdd_repo / "README.md").write_text("# SDD\n")
    _git(sdd_repo, "git", "add", ".")
    _git(sdd_repo, "git", "commit", "-m", "base")
    expected = _git(sdd_repo, "git", "rev-parse", "HEAD")

    with patch(
        "sase.sdd.store.resolve_sdd_store",
        return_value=SddStore("separate_repo", sdd_repo, sdd_repo),
    ):
        assert capture_sdd_base_sha(str(tmp_path / "workspace"), 1) == expected


def test_capture_sdd_base_sha_skips_in_tree_and_missing_clone(
    tmp_path: Path,
) -> None:
    with patch(
        "sase.sdd.store.resolve_sdd_store",
        return_value=SddStore("in_tree", tmp_path / "sdd", tmp_path),
    ):
        assert capture_sdd_base_sha(str(tmp_path), 1) is None

    missing = tmp_path / ".sase" / "sdd"
    with patch(
        "sase.sdd.store.resolve_sdd_store",
        return_value=SddStore("local", missing, missing),
    ):
        assert capture_sdd_base_sha(str(tmp_path), 1) is None


def _git(cwd: Path, *args: str) -> str:
    import subprocess

    result = subprocess.run(args, cwd=cwd, check=True, capture_output=True, text=True)
    return result.stdout.strip()


def test_prepare_workspace_if_needed_surfaces_underlying_error(
    capsys: pytest.CaptureFixture[str],
) -> None:
    """A preparation failure names the underlying git error in the RuntimeError.

    Regression test for sase-14m: the raised error and the run-log output must
    both carry the underlying failure text instead of a bare
    "Failed to prepare workspace".
    """
    underlying = (
        "sase_hg_update failed for target origin/master: "
        "git fetch origin: exit 128: remote hung up unexpectedly"
    )
    with (
        patch(
            "sase.axe.run_agent_runner_setup_workspace.prepare_workspace",
            side_effect=WorkspacePreparationError(
                underlying, step="checkout", workspace_dir="/tmp/workspace"
            ),
        ),
        pytest.raises(RuntimeError) as exc_info,
    ):
        prepare_workspace_if_needed(
            workspace_dir="/tmp/workspace",
            workspace_num=7,
            cl_name="feature",
            update_target="main",
            project_name="sase",
            is_home_mode=False,
            retry_handoff=None,
        )

    message = str(exc_info.value)
    assert "Failed to prepare workspace /tmp/workspace" in message
    assert "remote hung up unexpectedly" in message
    captured = capsys.readouterr()
    assert "remote hung up unexpectedly" in captured.err
