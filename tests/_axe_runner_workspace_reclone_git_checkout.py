from __future__ import annotations

import json
from pathlib import Path

import pytest

from tests._axe_runner_workspace_reclone_git_helpers import (
    bundle_shas,
    clone,
    git,
    git_no_check,
    head,
    init_origin,
    redirect_state,
    rescue_entries,
    seed_unpublishable_sidecar,
)
from sase.workspace_provider.utils import recreate_managed_workspace


class TestRecreateManagedWorkspaceRealGit:
    def test_recreates_checkout_and_rescues_branches_stash_and_sidecar(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        home, notified = redirect_state(tmp_path, monkeypatch)
        origin = tmp_path / "origin"
        init_origin(origin)
        primary = clone(origin, tmp_path / "primary")
        workspace = clone(primary, tmp_path / "primary_7")

        git(workspace, "checkout", "-qb", "old-work")
        (workspace / "old.txt").write_text("old work\n", encoding="utf-8")
        git(workspace, "add", ".")
        git(workspace, "commit", "-q", "-m", "old work")
        old_branch_sha = head(workspace)
        git(workspace, "checkout", "-q", "main")
        (workspace / "README.md").write_text("stashed change\n", encoding="utf-8")
        git(workspace, "stash", "push", "-q", "-m", "doomed stash")
        stash_sha = head(workspace, "stash@{0}")

        _, sidecar_sha, sidecar_origin = seed_unpublishable_sidecar(tmp_path, workspace)

        primary_head = head(primary)

        result = recreate_managed_workspace(
            str(workspace),
            7,
            config={"workspace": {"root": "adjacent"}},
            env={},
        )

        assert result.rstrip("/") == str(workspace)
        assert head(workspace) == primary_head
        assert git(workspace, "status", "--porcelain").stdout.strip() == ""
        assert git(workspace, "branch", "--list", "old-work").stdout.strip() == ""
        assert (
            git_no_check(workspace, "rev-parse", "--verify", "refs/stash").returncode
            != 0
        )

        entries = rescue_entries(home)
        assert len(entries) == 2
        assert len(notified) == len(entries)

        checkout_bundle = next(
            entry / "local-commits.bundle"
            for entry in entries
            if (entry / "local-commits.bundle").exists()
            and old_branch_sha in bundle_shas(entry / "local-commits.bundle")
        )
        assert stash_sha in bundle_shas(checkout_bundle)
        plans_bundle = next(
            entry / "local-commits.bundle"
            for entry in entries
            if (entry / "local-commits.bundle").exists()
            and sidecar_sha in bundle_shas(entry / "local-commits.bundle")
        )
        assert plans_bundle != checkout_bundle
        # Every bundle restores: the bundles prune history reachable from
        # remotes, so `git bundle verify` cannot pass on them by design.
        # Fetching into the fresh checkout (which holds the prerequisite
        # history) resolves every rescued SHA, using the manifest's own
        # restore shape.
        git(
            workspace,
            "fetch",
            str(checkout_bundle),
            "refs/*:refs/sase/rescued-checkout/*",
        )
        for sha in (old_branch_sha, stash_sha):
            git(workspace, "cat-file", "-e", sha)
        # The sidecar bundle restores into its own lineage: a fresh clone of
        # the sidecar origin holds the prerequisite history the pruned bundle
        # needs.
        restored_sidecar = clone(sidecar_origin, tmp_path / "restored-plans")
        git(
            restored_sidecar,
            "fetch",
            str(plans_bundle),
            "refs/*:refs/sase/rescued-plans/*",
        )
        git(restored_sidecar, "cat-file", "-e", sidecar_sha)


class TestCorruptCheckoutPath:
    def test_bundle_failure_quarantines_whole_checkout_before_replacement(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from sase.workspace_provider.utils import ensure_git_clone_at

        home, _notified = redirect_state(tmp_path, monkeypatch)
        origin = tmp_path / "origin"
        init_origin(origin)
        primary = clone(origin, tmp_path / "primary")
        target = clone(primary, tmp_path / "primary_7")
        (target / "local-only.txt").write_text("local commit\n", encoding="utf-8")
        git(target, "add", ".")
        git(target, "commit", "-q", "-m", "local-only commit")
        local_commit = head(target)
        (target / ".git" / "index").write_bytes(b"\x00corrupt")
        assert git_no_check(target, "status").returncode != 0
        monkeypatch.setattr(
            "sase.workspace_provider._rescue_git._write_bundle",
            lambda *_args, **_kwargs: (_ for _ in ()).throw(
                RuntimeError("injected bundle failure")
            ),
        )

        ensure_git_clone_at(str(primary), 7, str(target))

        assert head(target) == head(primary)
        quarantined = next(home.rglob("quarantined-clone"))
        assert head(quarantined) == local_commit
        assert list(target.parent.glob("primary_7.sase-corrupt-trash-*")) == []

    def test_local_only_commit_is_bundled_before_corrupt_checkout_replacement(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from sase.workspace_provider.utils import ensure_git_clone_at

        home, _notified = redirect_state(tmp_path, monkeypatch)
        origin = tmp_path / "origin"
        init_origin(origin)
        primary = clone(origin, tmp_path / "primary")
        target = clone(primary, tmp_path / "primary_7")
        (target / "local-only.txt").write_text("local commit\n", encoding="utf-8")
        git(target, "add", ".")
        git(target, "commit", "-q", "-m", "local-only commit")
        local_commit = head(target)

        (target / ".git" / "index").write_bytes(b"\x00corrupt")
        assert git_no_check(target, "status").returncode != 0

        ensure_git_clone_at(str(primary), 7, str(target))

        assert head(target) == head(primary)
        bundle = next(
            path
            for path in home.rglob("local-commits.bundle")
            if local_commit in bundle_shas(path)
        )
        git(
            target,
            "fetch",
            str(bundle),
            "refs/*:refs/sase/rescued-corrupt/*",
        )
        git(target, "cat-file", "-e", local_commit)

    def test_corrupt_checkout_rescues_sidecars_before_replacing(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from sase.workspace_provider.utils import ensure_git_clone_at

        home, _notified = redirect_state(tmp_path, monkeypatch)
        origin = tmp_path / "origin"
        init_origin(origin)
        primary = clone(origin, tmp_path / "primary")
        target = clone(primary, tmp_path / "primary_7")

        _, sidecar_sha, _ = seed_unpublishable_sidecar(tmp_path, target)

        # Corrupt the index (not HEAD): `git status` fails, but the checkout
        # is still recognizable enough to pass the object-borrower refusal,
        # which the plan keeps as-is for corruptions it cannot classify.
        (target / ".git" / "index").write_bytes(b"\x00corrupt")
        assert git_no_check(target, "status").returncode != 0, (
            "test precondition: git status must fail on the corrupted checkout"
        )

        ensure_git_clone_at(str(primary), 7, str(target))

        assert head(target) == head(primary)
        entries = rescue_entries(home)
        assert entries, "the doomed sidecar clone must be rescued before deletion"
        assert any(
            sidecar_sha in bundle_shas(entry / "local-commits.bundle")
            for entry in entries
            if (entry / "local-commits.bundle").exists()
        )


class TestRecreatePreservationGuard:
    def test_dirty_worktree_is_recoverable_after_checkout_removal(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:

        from sase.workspace_provider.snapshot import restore_git_snapshot

        home, _ = redirect_state(tmp_path, monkeypatch)
        origin = tmp_path / "origin"
        init_origin(origin)
        primary = clone(origin, tmp_path / "primary")
        workspace = clone(primary, tmp_path / "primary_7")
        (workspace / "README.md").write_text("dirty tracked\n", encoding="utf-8")
        (workspace / "new_impl.py").write_text("untracked-impl\n", encoding="utf-8")

        result = recreate_managed_workspace(
            str(workspace),
            7,
            config={"workspace": {"root": "adjacent"}},
            env={},
        )

        assert result.rstrip("/") == str(workspace)
        assert git(workspace, "status", "--porcelain").stdout.strip() == ""
        entries = rescue_entries(home)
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

        home, _ = redirect_state(tmp_path, monkeypatch)
        origin = tmp_path / "origin"
        init_origin(origin)
        primary = clone(origin, tmp_path / "primary")
        workspace = clone(primary, tmp_path / "primary_7")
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

        redirect_state(tmp_path, monkeypatch)
        origin = tmp_path / "origin"
        init_origin(origin)
        checkout = clone(origin, tmp_path / "ws7")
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
