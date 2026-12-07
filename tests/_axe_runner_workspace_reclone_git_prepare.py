from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest

from tests._axe_runner_workspace_reclone_git_helpers import (
    bundle_shas,
    clone,
    git,
    head,
    init_origin,
    redirect_state,
)
from sase.vcs_provider import VCS_DEFAULT_REVISION


class TestWorkspacePreparationLocalCommitPreservation:
    def test_checkout_without_local_commits_allocates_no_bundle(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from sase.workspace_provider.rescue import preserve_local_commits

        home, _notified = redirect_state(tmp_path, monkeypatch)
        origin = tmp_path / "origin"
        init_origin(origin)
        primary = clone(origin, tmp_path / "primary")
        workspace = clone(primary, tmp_path / "primary_7")

        record = preserve_local_commits(
            workspace,
            workspace_dir=workspace,
            workspace_num=7,
            label="checkout",
            reason="test clean checkout preservation",
        )

        assert record is None
        assert list(home.rglob("local-commits.bundle")) == []

    def test_local_only_commit_is_bundled_before_checkout_resets_branch(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        home, _notified = redirect_state(tmp_path, monkeypatch)
        origin = tmp_path / "origin"
        init_origin(origin)
        primary = clone(origin, tmp_path / "primary")
        workspace = clone(primary, tmp_path / "primary_7")
        (workspace / "local-only.txt").write_text("local commit\n", encoding="utf-8")
        git(workspace, "add", ".")
        git(workspace, "commit", "-q", "-m", "local-only commit")
        local_commit = head(workspace)

        class ResettingProvider:
            def get_default_parent_revision(self, cwd: str) -> str:
                return "origin/main"

            def checkout(self, revision: str, cwd: str) -> tuple[bool, str | None]:
                git(Path(cwd), "reset", "--hard", revision)
                return True, None

            def sync_workspace(self, cwd: str) -> tuple[bool, str | None]:
                return True, None

        monkeypatch.setattr(
            "sase.workflows.commit_utils.run_sase_hg_clean",
            lambda *_args, **_kwargs: (True, ""),
        )
        monkeypatch.setattr(
            "sase.axe.runner_workspace_prepare.get_vcs_provider",
            lambda _cwd: ResettingProvider(),
        )

        from sase.axe.runner_workspace import prepare_workspace

        prepare_workspace(
            str(workspace),
            "local-commit-preservation",
            VCS_DEFAULT_REVISION,
            workspace_num=7,
        )

        assert head(workspace) == head(primary)
        bundle = next(
            path
            for path in home.rglob("local-commits.bundle")
            if local_commit in bundle_shas(path)
        )
        git(
            workspace,
            "fetch",
            str(bundle),
            "refs/*:refs/sase/rescued-preparation/*",
        )
        git(workspace, "cat-file", "-e", local_commit)

    def test_detached_head_preserves_local_target_branch_before_provider_reset(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        home, _notified = redirect_state(tmp_path, monkeypatch)
        origin = tmp_path / "origin"
        init_origin(origin)
        primary = clone(origin, tmp_path / "primary")
        workspace = clone(primary, tmp_path / "primary_7")
        (workspace / "local-target.txt").write_text(
            "target branch work\n", encoding="utf-8"
        )
        git(workspace, "add", "local-target.txt")
        git(workspace, "commit", "-q", "-m", "target branch local commit")
        local_commit = head(workspace)
        git(workspace, "checkout", "--detach", "origin/main")

        class ResettingProvider:
            def get_default_parent_revision(self, cwd: str) -> str:
                return "origin/main"

            def checkout(self, revision: str, cwd: str) -> tuple[bool, str | None]:
                git(Path(cwd), "checkout", "--force", "-B", "main", revision)
                return True, None

            def sync_workspace(self, cwd: str) -> tuple[bool, str | None]:
                return True, None

        monkeypatch.setattr(
            "sase.workflows.commit_utils.run_sase_hg_clean",
            lambda *_args, **_kwargs: (True, ""),
        )
        monkeypatch.setattr(
            "sase.axe.runner_workspace_prepare.get_vcs_provider",
            lambda _cwd: ResettingProvider(),
        )

        from sase.axe.runner_workspace import prepare_workspace

        prepare_workspace(
            str(workspace),
            "detached-target-branch-preservation",
            VCS_DEFAULT_REVISION,
            workspace_num=7,
        )

        assert head(workspace, "main") == head(primary)
        bundle = next(
            path
            for path in home.rglob("local-commits.bundle")
            if local_commit in bundle_shas(path)
        )
        fresh = clone(origin, tmp_path / "target-branch-recovery")
        git(fresh, "fetch", str(bundle), "refs/*:refs/sase/rescued/target/*")
        git(fresh, "cat-file", "-e", local_commit)


class TestLinkedRepoRecreateWorktreeProtection:
    def test_dirty_clone_worktree_is_recoverable_after_recreation(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from sase.axe.run_agent_runner_setup_linked_repos import (
            _recreate_linked_repo_clone,
        )
        from sase.workspace_provider.snapshot import restore_git_snapshot

        home, _notified = redirect_state(tmp_path, monkeypatch)
        origin = tmp_path / "origin"
        init_origin(origin)
        primary = clone(origin, tmp_path / "primary")
        checkout = tmp_path / "host_7" / "sase" / "repos" / "linked" / "core"
        checkout.parent.mkdir(parents=True)
        checkout = clone(primary, checkout)
        (checkout / "README.md").write_text("staged version\n", encoding="utf-8")
        git(checkout, "add", "README.md")
        (checkout / "README.md").write_text("unstaged version\n", encoding="utf-8")
        (checkout / "untracked.txt").write_text("untracked work\n", encoding="utf-8")

        result = _recreate_linked_repo_clone(
            SimpleNamespace(
                workspace_dir=str(checkout),
                workspace_num=7,
                name="core",
                primary_dir=str(primary),
            ),
            expected_remote_url=None,
        )

        assert result == str(checkout)
        assert head(checkout) == head(primary)
        manifest = next(home.rglob("manifest.json"))
        restored = tmp_path / "restored-linked"
        restored.mkdir()
        restore_git_snapshot(manifest, restored)
        assert (restored / "README.md").read_text(encoding="utf-8") == (
            "unstaged version\n"
        )
        assert (restored / "untracked.txt").read_text(encoding="utf-8") == (
            "untracked work\n"
        )
        assert (
            "README.md"
            in git(restored, "diff", "--cached", "--name-only", "HEAD").stdout
        )
        assert "README.md" in git(restored, "diff", "--name-only", "HEAD").stdout

    def test_recreation_refuses_when_dirty_work_cannot_be_protected(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from sase.axe.run_agent_runner_setup_linked_repos import (
            _recreate_linked_repo_clone,
        )
        from sase.workspace_provider._snapshot_model import PreservationError

        redirect_state(tmp_path, monkeypatch)
        origin = tmp_path / "origin"
        init_origin(origin)
        primary = clone(origin, tmp_path / "primary")
        checkout = tmp_path / "host_7" / "sase" / "repos" / "linked" / "core"
        checkout.parent.mkdir(parents=True)
        checkout = clone(primary, checkout)
        (checkout / "README.md").write_text("dirty work\n", encoding="utf-8")
        monkeypatch.setattr(
            "sase.workspace_provider.snapshot.snapshot_git_repo",
            lambda *_args, **_kwargs: (_ for _ in ()).throw(
                PreservationError("injected snapshot failure")
            ),
        )
        monkeypatch.setattr(
            "sase.workspace_provider.rescue.quarantine_directory",
            lambda *_args, **_kwargs: None,
        )

        with pytest.raises(
            RuntimeError, match="refusing to re-create linked repo clone"
        ):
            _recreate_linked_repo_clone(
                SimpleNamespace(
                    workspace_dir=str(checkout),
                    workspace_num=7,
                    name="core",
                    primary_dir=str(primary),
                ),
                expected_remote_url=None,
            )

        assert checkout.is_dir()
        assert (checkout / "README.md").read_text(encoding="utf-8") == "dirty work\n"

    def test_operational_lease_force_checkout_bundles_local_head(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        home, _notified = redirect_state(tmp_path, monkeypatch)
        origin = tmp_path / "origin"
        init_origin(origin)
        primary = clone(origin, tmp_path / "primary")
        workspace = clone(primary, tmp_path / "primary_13")
        (workspace / "local-only.txt").write_text("local commit\n", encoding="utf-8")
        git(workspace, "add", ".")
        git(workspace, "commit", "-q", "-m", "local-only commit")
        local_commit = head(workspace)

        from sase.workspace_provider._lease_git import prepare_from_primary_remote

        prepare_from_primary_remote(
            workspace,
            workspace_num=13,
            credential_budget=None,
            env={},
        )

        assert head(workspace) == head(primary)
        bundle = next(
            path
            for path in home.rglob("local-commits.bundle")
            if local_commit in bundle_shas(path)
        )
        git(
            workspace,
            "fetch",
            str(bundle),
            "refs/*:refs/sase/rescued-lease/*",
        )
        git(workspace, "cat-file", "-e", local_commit)


class TestLeaseMaterializationMissingOrigin:
    def test_missing_origin_fails_materialization_without_replacing_checkout(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from sase.workspace_provider._lease_checkout import materialize_leased_checkout
        from sase.workspace_provider._lease_model import OperationalLeaseError
        from sase.workspace_provider.store import WorkspaceStore

        origin = tmp_path / "origin"
        init_origin(origin)
        primary = clone(origin, tmp_path / "primary")
        config = {
            "workspace": {
                "root": str(tmp_path / "managed-workspaces"),
                "project_key": "test-project",
                "share_git_objects": False,
            }
        }
        env = {"SASE_HOME": str(tmp_path / "sase-home")}
        store = WorkspaceStore(str(primary), config=config, env=env)
        workspace = Path(store.resolve(13).checkout_dir)
        workspace.parent.mkdir(parents=True, exist_ok=True)
        clone(primary, workspace)
        git(workspace, "remote", "remove", "origin")
        (workspace / "local-only.txt").write_text("local commit\n", encoding="utf-8")
        git(workspace, "add", ".")
        git(workspace, "commit", "-q", "-m", "local-only commit")
        local_commit = head(workspace)
        project_file = tmp_path / "project.gp"
        project_file.write_text(
            f"WORKSPACE_DIR: {primary}\nNAME: test-project\n",
            encoding="utf-8",
        )
        monkeypatch.setattr(
            "sase.workspace_provider._utils_origin._managed_origin_reconciliation_decision",
            lambda _request: {
                "action": "fail",
                "reason": "origin missing and current reconciler cannot restore it",
            },
        )

        with pytest.raises(OperationalLeaseError, match="origin missing"):
            materialize_leased_checkout(
                project_file,
                "test-project",
                13,
                config=config,
                env=env,
            )

        assert workspace.is_dir()
        assert head(workspace) == local_commit
        assert git(workspace, "remote").stdout.strip() == ""
