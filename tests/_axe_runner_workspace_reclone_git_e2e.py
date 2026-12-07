from __future__ import annotations

import os
from pathlib import Path
from unittest.mock import patch

import pytest

from tests._axe_runner_workspace_reclone_git_helpers import (
    bundle_shas,
    clone,
    git,
    head,
    init_origin,
    redirect_state,
    rescue_entries,
    seed_unpublishable_sidecar,
)
from tests._axe_runner_workspace_reclone_helpers import claim_checkout_num7
from sase.axe.run_agent_runner_setup import (
    enter_agent_workspace,
    prepare_workspace_if_needed,
)
from sase.axe.runner_workspace import (
    WorkspacePreparationError,
    prepare_launch_workspace_repos,
)
from sase.vcs_provider import VCS_DEFAULT_REVISION
from sase.workspace_provider.utils import ensure_workspace_checkout


def _adjacent_ensure(primary: str, workspace_num: int, **kwargs: object) -> str:
    """Run checkout materialization under the adjacent root policy."""
    kwargs["config"] = {"workspace": {"root": "adjacent"}}
    kwargs["env"] = {}
    return ensure_workspace_checkout(primary, workspace_num, **kwargs)


class TestRecreateEndToEnd:
    """A heal that still fails leads to re-creation; then prep succeeds."""

    def test_forced_verify_failure_recreates_then_launch_prep_succeeds(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        home, notified = redirect_state(tmp_path, monkeypatch)
        origin = tmp_path / "origin"
        init_origin(origin)
        primary = clone(origin, tmp_path / "primary")
        workspace = clone(primary, tmp_path / "primary_7")
        enter_agent_workspace(str(workspace), 7)

        git(workspace, "checkout", "-qb", "old-work")
        (workspace / "old.txt").write_text("old work\n", encoding="utf-8")
        git(workspace, "add", ".")
        git(workspace, "commit", "-q", "-m", "old work")
        old_branch_sha = head(workspace)
        git(workspace, "checkout", "-q", "main")
        (workspace / "README.md").write_text("stashed change\n", encoding="utf-8")
        git(workspace, "stash", "push", "-q", "-m", "doomed stash")
        stash_sha = head(workspace, "stash@{0}")

        _, sidecar_sha, _ = seed_unpublishable_sidecar(tmp_path, workspace)

        project_file = claim_checkout_num7(tmp_path, workspace)
        session_cwd = os.getcwd()
        os.chdir(tmp_path)
        try:
            forced = WorkspacePreparationError(
                "self-heal postcondition failed: forced for re-creation",
                step="verify",
                workspace_dir=str(workspace),
                reclone_eligible=True,
            )
            with (
                patch(
                    "sase.axe.runner_workspace_prepare.verify_healed_checkout",
                    side_effect=[forced, None],
                ),
                patch(
                    "sase.workspace_provider._utils_checkout_workspace.ensure_workspace_checkout",
                    side_effect=_adjacent_ensure,
                ),
                patch("sase.sdd.store.ensure_workspace_sdd_clone"),
                patch("sase.sdd.store.auto_connect_sdd_store", return_value=False),
            ):
                fresh_sidecars = prepare_workspace_if_needed(
                    workspace_dir=str(workspace),
                    workspace_num=7,
                    cl_name="feature",
                    update_target=VCS_DEFAULT_REVISION,
                    project_name="sase",
                    project_file=project_file,
                    workflow_name="ace(run)-mine",
                    artifacts_timestamp="mine-ts",
                    is_home_mode=False,
                    retry_handoff=None,
                )
                prepare_launch_workspace_repos(str(workspace), 7)

            assert os.path.realpath(os.getcwd()) == os.path.realpath(workspace)
            assert head(workspace) == head(primary)
            assert git(workspace, "status", "--porcelain").stdout.strip() == ""
            assert isinstance(fresh_sidecars, frozenset)

            entries = rescue_entries(home)
            assert len(entries) >= 2
            assert len(notified) == len(entries)
            assert any(
                old_branch_sha in bundle_shas(entry / "local-commits.bundle")
                and stash_sha in bundle_shas(entry / "local-commits.bundle")
                for entry in entries
                if (entry / "local-commits.bundle").exists()
            )
            assert any(
                sidecar_sha in bundle_shas(entry / "local-commits.bundle")
                for entry in entries
                if (entry / "local-commits.bundle").exists()
            )
        finally:
            os.chdir(session_cwd)
