from __future__ import annotations

import os
import subprocess
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pytest

from sase.axe.run_agent_runner_setup import (
    enter_agent_workspace,
    prepare_workspace_if_needed,
)
from sase.axe.runner_workspace import (
    WorkspacePreparationError,
    prepare_launch_workspace_repos,
)
from sase.vcs_provider import VCS_DEFAULT_REVISION
from sase.workspace_provider import _utils_checkout as utils_checkout
from sase.workspace_provider.utils import recreate_managed_workspace
from tests._axe_runner_workspace_reclone_helpers import claim_checkout_num7


_REAL_ENSURE_WORKSPACE_CHECKOUT = utils_checkout.ensure_workspace_checkout


def _git(repo: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", *args], cwd=repo, check=True, capture_output=True, text=True
    )


def _git_no_check(repo: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", *args], cwd=repo, check=False, capture_output=True, text=True
    )


def _configure(repo: Path) -> None:
    _git(repo, "config", "user.email", "test@test.com")
    _git(repo, "config", "user.name", "Test")
    _git(repo, "config", "commit.gpgsign", "false")


def _redirect_state(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> tuple[Path, list[tuple[object, ...]]]:
    """Point SASE_HOME and rescue notifications at tmp; return home and notes."""
    home = tmp_path / "sase-home"
    monkeypatch.setenv("SASE_HOME", str(home))
    notified: list[tuple[object, ...]] = []
    monkeypatch.setattr(
        "sase.notifications.notify_workflow_complete",
        lambda *args, **kwargs: notified.append((*args, kwargs)),
    )
    return home, notified


def _rescue_entries(home: Path) -> list[Path]:
    return sorted(path.parent for path in home.rglob("manifest.json"))


def _init_origin(path: Path) -> None:
    path.mkdir(parents=True)
    _git_no_check(path, "init", "-q", "-b", "main", str(path))
    _configure(path)
    (path / "README.md").write_text("origin v1\n", encoding="utf-8")
    _git(path, "add", ".")
    _git(path, "commit", "-q", "-m", "init")


def _clone(origin: Path, target: Path) -> Path:
    _git_no_check(target.parent, "clone", "-q", str(origin), str(target))
    _configure(target)
    return target


def _head(repo: Path, ref: str = "HEAD") -> str:
    return _git(repo, "rev-parse", ref).stdout.strip()


def _bundle_shas(bundle: Path) -> str:
    return subprocess.run(
        ["git", "bundle", "list-heads", str(bundle)],
        check=True,
        capture_output=True,
        text=True,
    ).stdout


def _seed_unpublishable_sidecar(
    tmp_path: Path, workspace: Path
) -> tuple[Path, str, Path]:
    """Seed a sidecar clone ahead of its upstream with a failing push remote.

    The clone counts exactly one unpushed commit, and publication fails fast
    against a nonexistent local path, so eviction-mode protection takes the
    rescue-bundle path (a remote-less clone would take the quarantine path).
    Returns the clone, the unpublished commit SHA, and the sidecar origin
    (a fresh clone of which holds the bundle's prerequisite history).
    """
    origin = tmp_path / "sidecar-origin"
    _init_origin(origin)
    sidecar = workspace / "sase" / "repos" / "plans"
    sidecar.parent.mkdir(parents=True, exist_ok=True)
    _clone(origin, sidecar)
    (sidecar / "note.md").write_text("unpublished\n", encoding="utf-8")
    _git(sidecar, "add", ".")
    _git(sidecar, "commit", "-q", "-m", "unpublished sidecar commit")
    sha = _head(sidecar)
    _git(sidecar, "remote", "set-url", "origin", str(tmp_path / "does-not-exist.git"))
    return sidecar, sha, origin


def _adjacent_ensure(primary: str, workspace_num: int, **kwargs: object) -> str:
    """Run the real checkout materialization under the adjacent root policy.

    Overrides unconditionally: callers pass explicit ``None``s that
    ``setdefault`` would keep, which would load the real user config and
    materialize outside tmp.
    """
    kwargs["config"] = {"workspace": {"root": "adjacent"}}
    kwargs["env"] = {}
    return _REAL_ENSURE_WORKSPACE_CHECKOUT(primary, workspace_num, **kwargs)


class TestRecreateManagedWorkspaceRealGit:
    def test_recreates_checkout_and_rescues_branches_stash_and_sidecar(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        home, notified = _redirect_state(tmp_path, monkeypatch)
        origin = tmp_path / "origin"
        _init_origin(origin)
        primary = _clone(origin, tmp_path / "primary")
        workspace = _clone(primary, tmp_path / "primary_7")

        _git(workspace, "checkout", "-qb", "old-work")
        (workspace / "old.txt").write_text("old work\n", encoding="utf-8")
        _git(workspace, "add", ".")
        _git(workspace, "commit", "-q", "-m", "old work")
        old_branch_sha = _head(workspace)
        _git(workspace, "checkout", "-q", "main")
        (workspace / "README.md").write_text("stashed change\n", encoding="utf-8")
        _git(workspace, "stash", "push", "-q", "-m", "doomed stash")
        stash_sha = _head(workspace, "stash@{0}")

        _, sidecar_sha, sidecar_origin = _seed_unpublishable_sidecar(
            tmp_path, workspace
        )

        primary_head = _head(primary)

        result = recreate_managed_workspace(
            str(workspace),
            7,
            config={"workspace": {"root": "adjacent"}},
            env={},
        )

        assert result.rstrip("/") == str(workspace)
        assert _head(workspace) == primary_head
        assert _git(workspace, "status", "--porcelain").stdout.strip() == ""
        assert _git(workspace, "branch", "--list", "old-work").stdout.strip() == ""
        assert (
            _git_no_check(workspace, "rev-parse", "--verify", "refs/stash").returncode
            != 0
        )

        entries = _rescue_entries(home)
        assert len(entries) == 2
        assert len(notified) == len(entries)

        checkout_bundle = next(
            entry / "local-commits.bundle"
            for entry in entries
            if (entry / "local-commits.bundle").exists()
            and old_branch_sha in _bundle_shas(entry / "local-commits.bundle")
        )
        assert stash_sha in _bundle_shas(checkout_bundle)
        plans_bundle = next(
            entry / "local-commits.bundle"
            for entry in entries
            if (entry / "local-commits.bundle").exists()
            and sidecar_sha in _bundle_shas(entry / "local-commits.bundle")
        )
        assert plans_bundle != checkout_bundle
        # Every bundle restores: the bundles prune history reachable from
        # remotes, so `git bundle verify` cannot pass on them by design.
        # Fetching into the fresh checkout (which holds the prerequisite
        # history) resolves every rescued SHA, using the manifest's own
        # restore shape.
        _git(
            workspace,
            "fetch",
            str(checkout_bundle),
            "refs/*:refs/sase/rescued-checkout/*",
        )
        for sha in (old_branch_sha, stash_sha):
            _git(workspace, "cat-file", "-e", sha)
        # The sidecar bundle restores into its own lineage: a fresh clone of
        # the sidecar origin holds the prerequisite history the pruned bundle
        # needs.
        restored_sidecar = _clone(sidecar_origin, tmp_path / "restored-plans")
        _git(
            restored_sidecar,
            "fetch",
            str(plans_bundle),
            "refs/*:refs/sase/rescued-plans/*",
        )
        _git(restored_sidecar, "cat-file", "-e", sidecar_sha)


class TestCorruptCheckoutPath:
    def test_bundle_failure_quarantines_whole_checkout_before_replacement(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from sase.workspace_provider.utils import ensure_git_clone_at

        home, _notified = _redirect_state(tmp_path, monkeypatch)
        origin = tmp_path / "origin"
        _init_origin(origin)
        primary = _clone(origin, tmp_path / "primary")
        target = _clone(primary, tmp_path / "primary_7")
        (target / "local-only.txt").write_text("local commit\n", encoding="utf-8")
        _git(target, "add", ".")
        _git(target, "commit", "-q", "-m", "local-only commit")
        local_commit = _head(target)
        (target / ".git" / "index").write_bytes(b"\x00corrupt")
        assert _git_no_check(target, "status").returncode != 0
        monkeypatch.setattr(
            "sase.workspace_provider._rescue_git._write_bundle",
            lambda *_args, **_kwargs: (_ for _ in ()).throw(
                RuntimeError("injected bundle failure")
            ),
        )

        ensure_git_clone_at(str(primary), 7, str(target))

        assert _head(target) == _head(primary)
        quarantined = next(home.rglob("quarantined-clone"))
        assert _head(quarantined) == local_commit
        assert list(target.parent.glob("primary_7.sase-corrupt-trash-*")) == []

    def test_local_only_commit_is_bundled_before_corrupt_checkout_replacement(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from sase.workspace_provider.utils import ensure_git_clone_at

        home, _notified = _redirect_state(tmp_path, monkeypatch)
        origin = tmp_path / "origin"
        _init_origin(origin)
        primary = _clone(origin, tmp_path / "primary")
        target = _clone(primary, tmp_path / "primary_7")
        (target / "local-only.txt").write_text("local commit\n", encoding="utf-8")
        _git(target, "add", ".")
        _git(target, "commit", "-q", "-m", "local-only commit")
        local_commit = _head(target)

        (target / ".git" / "index").write_bytes(b"\x00corrupt")
        assert _git_no_check(target, "status").returncode != 0

        ensure_git_clone_at(str(primary), 7, str(target))

        assert _head(target) == _head(primary)
        bundle = next(
            path
            for path in home.rglob("local-commits.bundle")
            if local_commit in _bundle_shas(path)
        )
        _git(
            target,
            "fetch",
            str(bundle),
            "refs/*:refs/sase/rescued-corrupt/*",
        )
        _git(target, "cat-file", "-e", local_commit)

    def test_corrupt_checkout_rescues_sidecars_before_replacing(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from sase.workspace_provider.utils import ensure_git_clone_at

        home, _notified = _redirect_state(tmp_path, monkeypatch)
        origin = tmp_path / "origin"
        _init_origin(origin)
        primary = _clone(origin, tmp_path / "primary")
        target = _clone(primary, tmp_path / "primary_7")

        _, sidecar_sha, _ = _seed_unpublishable_sidecar(tmp_path, target)

        # Corrupt the index (not HEAD): `git status` fails, but the checkout
        # is still recognizable enough to pass the object-borrower refusal,
        # which the plan keeps as-is for corruptions it cannot classify.
        (target / ".git" / "index").write_bytes(b"\x00corrupt")
        assert _git_no_check(target, "status").returncode != 0, (
            "test precondition: git status must fail on the corrupted checkout"
        )

        ensure_git_clone_at(str(primary), 7, str(target))

        assert _head(target) == _head(primary)
        entries = _rescue_entries(home)
        assert entries, "the doomed sidecar clone must be rescued before deletion"
        assert any(
            sidecar_sha in _bundle_shas(entry / "local-commits.bundle")
            for entry in entries
            if (entry / "local-commits.bundle").exists()
        )


class TestWorkspacePreparationLocalCommitPreservation:
    def test_checkout_without_local_commits_allocates_no_bundle(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from sase.workspace_provider.rescue import preserve_local_commits

        home, _notified = _redirect_state(tmp_path, monkeypatch)
        origin = tmp_path / "origin"
        _init_origin(origin)
        primary = _clone(origin, tmp_path / "primary")
        workspace = _clone(primary, tmp_path / "primary_7")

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
        home, _notified = _redirect_state(tmp_path, monkeypatch)
        origin = tmp_path / "origin"
        _init_origin(origin)
        primary = _clone(origin, tmp_path / "primary")
        workspace = _clone(primary, tmp_path / "primary_7")
        (workspace / "local-only.txt").write_text("local commit\n", encoding="utf-8")
        _git(workspace, "add", ".")
        _git(workspace, "commit", "-q", "-m", "local-only commit")
        local_commit = _head(workspace)

        class ResettingProvider:
            def get_default_parent_revision(self, cwd: str) -> str:
                return "origin/main"

            def checkout(self, revision: str, cwd: str) -> tuple[bool, str | None]:
                _git(Path(cwd), "reset", "--hard", revision)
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

        assert _head(workspace) == _head(primary)
        bundle = next(
            path
            for path in home.rglob("local-commits.bundle")
            if local_commit in _bundle_shas(path)
        )
        _git(
            workspace,
            "fetch",
            str(bundle),
            "refs/*:refs/sase/rescued-preparation/*",
        )
        _git(workspace, "cat-file", "-e", local_commit)

    def test_detached_head_preserves_local_target_branch_before_provider_reset(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        home, _notified = _redirect_state(tmp_path, monkeypatch)
        origin = tmp_path / "origin"
        _init_origin(origin)
        primary = _clone(origin, tmp_path / "primary")
        workspace = _clone(primary, tmp_path / "primary_7")
        (workspace / "local-target.txt").write_text(
            "target branch work\n", encoding="utf-8"
        )
        _git(workspace, "add", "local-target.txt")
        _git(workspace, "commit", "-q", "-m", "target branch local commit")
        local_commit = _head(workspace)
        _git(workspace, "checkout", "--detach", "origin/main")

        class ResettingProvider:
            def get_default_parent_revision(self, cwd: str) -> str:
                return "origin/main"

            def checkout(self, revision: str, cwd: str) -> tuple[bool, str | None]:
                _git(Path(cwd), "checkout", "--force", "-B", "main", revision)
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

        assert _head(workspace, "main") == _head(primary)
        bundle = next(
            path
            for path in home.rglob("local-commits.bundle")
            if local_commit in _bundle_shas(path)
        )
        fresh = _clone(origin, tmp_path / "target-branch-recovery")
        _git(fresh, "fetch", str(bundle), "refs/*:refs/sase/rescued/target/*")
        _git(fresh, "cat-file", "-e", local_commit)


class TestLinkedRepoRecreateWorktreeProtection:
    def test_dirty_clone_worktree_is_recoverable_after_recreation(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from sase.axe.run_agent_runner_setup_linked_repos import (
            _recreate_linked_repo_clone,
        )
        from sase.workspace_provider.snapshot import restore_git_snapshot

        home, _notified = _redirect_state(tmp_path, monkeypatch)
        origin = tmp_path / "origin"
        _init_origin(origin)
        primary = _clone(origin, tmp_path / "primary")
        checkout = tmp_path / "host_7" / "sase" / "repos" / "linked" / "core"
        checkout.parent.mkdir(parents=True)
        checkout = _clone(primary, checkout)
        (checkout / "README.md").write_text("staged version\n", encoding="utf-8")
        _git(checkout, "add", "README.md")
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
        assert _head(checkout) == _head(primary)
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
            in _git(restored, "diff", "--cached", "--name-only", "HEAD").stdout
        )
        assert "README.md" in _git(restored, "diff", "--name-only", "HEAD").stdout

    def test_recreation_refuses_when_dirty_work_cannot_be_protected(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from sase.axe.run_agent_runner_setup_linked_repos import (
            _recreate_linked_repo_clone,
        )
        from sase.workspace_provider._snapshot_model import PreservationError

        _redirect_state(tmp_path, monkeypatch)
        origin = tmp_path / "origin"
        _init_origin(origin)
        primary = _clone(origin, tmp_path / "primary")
        checkout = tmp_path / "host_7" / "sase" / "repos" / "linked" / "core"
        checkout.parent.mkdir(parents=True)
        checkout = _clone(primary, checkout)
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
        home, _notified = _redirect_state(tmp_path, monkeypatch)
        origin = tmp_path / "origin"
        _init_origin(origin)
        primary = _clone(origin, tmp_path / "primary")
        workspace = _clone(primary, tmp_path / "primary_13")
        (workspace / "local-only.txt").write_text("local commit\n", encoding="utf-8")
        _git(workspace, "add", ".")
        _git(workspace, "commit", "-q", "-m", "local-only commit")
        local_commit = _head(workspace)

        from sase.workspace_provider._lease_git import prepare_from_primary_remote

        prepare_from_primary_remote(
            workspace,
            workspace_num=13,
            credential_budget=None,
            env={},
        )

        assert _head(workspace) == _head(primary)
        bundle = next(
            path
            for path in home.rglob("local-commits.bundle")
            if local_commit in _bundle_shas(path)
        )
        _git(
            workspace,
            "fetch",
            str(bundle),
            "refs/*:refs/sase/rescued-lease/*",
        )
        _git(workspace, "cat-file", "-e", local_commit)


class TestLeaseMaterializationMissingOrigin:
    def test_missing_origin_fails_materialization_without_replacing_checkout(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from sase.workspace_provider._lease_checkout import materialize_leased_checkout
        from sase.workspace_provider._lease_model import OperationalLeaseError
        from sase.workspace_provider.store import WorkspaceStore

        origin = tmp_path / "origin"
        _init_origin(origin)
        primary = _clone(origin, tmp_path / "primary")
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
        _clone(primary, workspace)
        _git(workspace, "remote", "remove", "origin")
        (workspace / "local-only.txt").write_text("local commit\n", encoding="utf-8")
        _git(workspace, "add", ".")
        _git(workspace, "commit", "-q", "-m", "local-only commit")
        local_commit = _head(workspace)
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
        assert _head(workspace) == local_commit
        assert _git(workspace, "remote").stdout.strip() == ""


class TestRecreateEndToEnd:
    """A heal that still fails leads to re-creation; then prep succeeds."""

    def test_forced_verify_failure_recreates_then_launch_prep_succeeds(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        home, notified = _redirect_state(tmp_path, monkeypatch)
        origin = tmp_path / "origin"
        _init_origin(origin)
        primary = _clone(origin, tmp_path / "primary")
        workspace = _clone(primary, tmp_path / "primary_7")
        enter_agent_workspace(str(workspace), 7)

        _git(workspace, "checkout", "-qb", "old-work")
        (workspace / "old.txt").write_text("old work\n", encoding="utf-8")
        _git(workspace, "add", ".")
        _git(workspace, "commit", "-q", "-m", "old work")
        old_branch_sha = _head(workspace)
        _git(workspace, "checkout", "-q", "main")
        (workspace / "README.md").write_text("stashed change\n", encoding="utf-8")
        _git(workspace, "stash", "push", "-q", "-m", "doomed stash")
        stash_sha = _head(workspace, "stash@{0}")

        _, sidecar_sha, _ = _seed_unpublishable_sidecar(tmp_path, workspace)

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
            assert _head(workspace) == _head(primary)
            assert _git(workspace, "status", "--porcelain").stdout.strip() == ""
            assert isinstance(fresh_sidecars, frozenset)

            entries = _rescue_entries(home)
            assert len(entries) >= 2
            assert len(notified) == len(entries)
            assert any(
                old_branch_sha in _bundle_shas(entry / "local-commits.bundle")
                and stash_sha in _bundle_shas(entry / "local-commits.bundle")
                for entry in entries
                if (entry / "local-commits.bundle").exists()
            )
            assert any(
                sidecar_sha in _bundle_shas(entry / "local-commits.bundle")
                for entry in entries
                if (entry / "local-commits.bundle").exists()
            )
        finally:
            os.chdir(session_cwd)


class TestRecreatePreservationGuard:
    def test_dirty_worktree_is_recoverable_after_checkout_removal(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        import json

        from sase.workspace_provider.snapshot import restore_git_snapshot

        home, _ = _redirect_state(tmp_path, monkeypatch)
        origin = tmp_path / "origin"
        _init_origin(origin)
        primary = _clone(origin, tmp_path / "primary")
        workspace = _clone(primary, tmp_path / "primary_7")
        (workspace / "README.md").write_text("dirty tracked\n", encoding="utf-8")
        (workspace / "new_impl.py").write_text("untracked-impl\n", encoding="utf-8")

        result = recreate_managed_workspace(
            str(workspace),
            7,
            config={"workspace": {"root": "adjacent"}},
            env={},
        )

        assert result.rstrip("/") == str(workspace)
        assert _git(workspace, "status", "--porcelain").stdout.strip() == ""
        entries = _rescue_entries(home)
        snapshot_manifest = next(
            entry / "manifest.json"
            for entry in entries
            if (entry / "manifest.json").is_file()
            and json.loads((entry / "manifest.json").read_text(encoding="utf-8")).get(
                "kind"
            )
            == "verified-snapshot"
        )
        dest = tmp_path / "restore-dest"
        dest.mkdir()
        restore_git_snapshot(snapshot_manifest, dest)
        assert (dest / "README.md").read_text(encoding="utf-8") == "dirty tracked\n"
        assert (dest / "new_impl.py").read_text(encoding="utf-8") == "untracked-impl\n"

    def test_preservation_failure_leaves_checkout_intact(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from sase.workspace_provider.snapshot import PreservationError

        home, _ = _redirect_state(tmp_path, monkeypatch)
        origin = tmp_path / "origin"
        _init_origin(origin)
        primary = _clone(origin, tmp_path / "primary")
        workspace = _clone(primary, tmp_path / "primary_7")
        (workspace / "README.md").write_text("dirty tracked\n", encoding="utf-8")
        (workspace / "new_impl.py").write_text("untracked-impl\n", encoding="utf-8")

        monkeypatch.setattr(
            "sase.workspace_provider.snapshot.snapshot_git_repo",
            lambda *args, **kwargs: (_ for _ in ()).throw(
                PreservationError("injected incomplete preservation")
            ),
        )

        with pytest.raises(RuntimeError, match="verified preservation"):
            recreate_managed_workspace(
                str(workspace),
                7,
                config={"workspace": {"root": "adjacent"}},
                env={},
            )

        # Failed preservation leaves tracked and untracked bytes untouched.
        assert (workspace / "README.md").read_text(encoding="utf-8") == (
            "dirty tracked\n"
        )
        assert (workspace / "new_impl.py").read_text(encoding="utf-8") == (
            "untracked-impl\n"
        )
        assert workspace.is_dir()

    def test_preservation_failure_is_not_reclone_eligible(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from sase.workspace_provider.snapshot import PreservationError

        _redirect_state(tmp_path, monkeypatch)
        origin = tmp_path / "origin"
        _init_origin(origin)
        checkout = _clone(origin, tmp_path / "ws7")
        (checkout / "README.md").write_text("dirty edit\n", encoding="utf-8")

        monkeypatch.setattr(
            "sase.workspace_provider.snapshot.snapshot_git_repo",
            lambda *args, **kwargs: (_ for _ in ()).throw(
                PreservationError("injected incomplete preservation")
            ),
        )

        from sase.axe.runner_workspace import (
            WorkspacePreparationError,
            prepare_workspace,
        )
        from sase.vcs_provider import VCS_DEFAULT_REVISION

        with pytest.raises(WorkspacePreparationError) as exc_info:
            prepare_workspace(
                str(checkout),
                "heal-cl",
                VCS_DEFAULT_REVISION,
                workspace_num=7,
                self_heal=True,
            )

        assert exc_info.value.reclone_eligible is False
        # A non-eligible refusal must not delete the checkout.
        assert checkout.is_dir()
        assert (checkout / "README.md").read_text(encoding="utf-8") == "dirty edit\n"
