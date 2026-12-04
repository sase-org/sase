"""Detached clean SDD clones reattach before machine-managed recovery."""

from __future__ import annotations

import logging
from pathlib import Path
import subprocess

import pytest

from sase.sdd._repository_transaction import (
    SddIntegrationOutcome,
    SddIntegrationStatus,
    integrate_machine_managed_sdd_repository,
)
from sase.sdd._store_integration import pull_sdd_clone
from tests.sdd_store._helpers import clone, commit_all, git, init_bare_repo
from tests.sdd_store._repository_transaction_helpers import run_git as _runner


def _build_detached_checkout(tmp_path: Path) -> tuple[Path, Path, Path]:
    remote = tmp_path / "plans.git"
    seed = tmp_path / "seed"
    clone_dir = tmp_path / "plans"
    init_bare_repo(remote)
    clone(remote, seed)
    (seed / "base.md").write_text("base\n", encoding="utf-8")
    commit_all(seed, "seed")
    git(["push", "-u", "origin", "main"], seed)
    clone(remote, clone_dir)

    # Keep an unpublished commit on local main while origin/main advances.
    (clone_dir / "local.md").write_text("local\n", encoding="utf-8")
    commit_all(clone_dir, "unpublished local commit")
    (seed / "remote.md").write_text("remote\n", encoding="utf-8")
    commit_all(seed, "advance upstream")
    git(["push"], seed)
    git(["fetch", "origin"], clone_dir)
    git(["switch", "--detach", "origin/main"], clone_dir)
    return remote, seed, clone_dir


def test_clean_detached_upstream_tip_reattaches_and_reintegrates(
    tmp_path: Path,
) -> None:
    _remote, _seed, clone_dir = _build_detached_checkout(tmp_path)
    local_subject = "unpublished local commit"
    detached_upstream = git(["rev-parse", "HEAD"], clone_dir).stdout.strip()

    outcome = integrate_machine_managed_sdd_repository(clone_dir)

    assert outcome.succeeded is True
    assert outcome.reattached_branch == "main"
    assert git(["symbolic-ref", "--short", "HEAD"], clone_dir).stdout.strip() == "main"
    assert (
        git(
            ["merge-base", "--is-ancestor", detached_upstream, "HEAD"], clone_dir
        ).returncode
        == 0
    )
    assert local_subject in git(["log", "--format=%s", "main"], clone_dir).stdout
    assert (clone_dir / "remote.md").read_text(encoding="utf-8") == "remote\n"
    assert git(["for-each-ref", "refs/sase/recovery"], clone_dir).stdout == ""


def test_detached_orphan_commit_keeps_existing_refusal(tmp_path: Path) -> None:
    _remote, _seed, clone_dir = _build_detached_checkout(tmp_path)
    git(["switch", "main"], clone_dir)
    git(["reset", "--hard", "origin/main"], clone_dir)
    git(["switch", "--detach", "HEAD"], clone_dir)
    (clone_dir / "orphan.md").write_text("orphan\n", encoding="utf-8")
    commit_all(clone_dir, "orphan detached commit")
    orphan = git(["rev-parse", "HEAD"], clone_dir).stdout.strip()

    outcome = integrate_machine_managed_sdd_repository(clone_dir)

    assert outcome.status is SddIntegrationStatus.UNRECOVERABLE
    assert "automatic recovery refuses a detached HEAD" in (outcome.error or "")
    assert git(["rev-parse", "HEAD"], clone_dir).stdout.strip() == orphan


def test_detached_checkout_with_tracked_changes_is_refused(tmp_path: Path) -> None:
    _remote, _seed, clone_dir = _build_detached_checkout(tmp_path)
    (clone_dir / "base.md").write_text("dirty\n", encoding="utf-8")

    outcome = integrate_machine_managed_sdd_repository(clone_dir)

    assert outcome.status is SddIntegrationStatus.UNRECOVERABLE
    assert "automatic recovery refuses a detached HEAD" in (outcome.error or "")
    assert git(["status", "--porcelain"], clone_dir).stdout


def test_detached_checkout_with_multiple_upstream_branches_is_refused(
    tmp_path: Path,
) -> None:
    _remote, _seed, clone_dir = _build_detached_checkout(tmp_path)
    git(["branch", "--track", "feature", "origin/main"], clone_dir)
    git(["switch", "--detach", "origin/main"], clone_dir)

    outcome = integrate_machine_managed_sdd_repository(clone_dir)

    assert outcome.status is SddIntegrationStatus.UNRECOVERABLE
    assert "automatic recovery refuses a detached HEAD" in (outcome.error or "")
    assert (
        "## HEAD (no branch)"
        in git(["status", "--branch", "--porcelain"], clone_dir).stdout
    )


def test_expected_branch_does_not_recover_uncontained_head(tmp_path: Path) -> None:
    _remote, _seed, clone_dir = _build_detached_checkout(tmp_path)
    git(["switch", "main"], clone_dir)
    git(["reset", "--hard", "origin/main"], clone_dir)
    git(["switch", "--detach", "HEAD"], clone_dir)
    (clone_dir / "orphan.md").write_text("orphan\n", encoding="utf-8")
    commit_all(clone_dir, "orphan detached commit")

    outcome = integrate_machine_managed_sdd_repository(
        clone_dir,
        expected_branch="main",
    )

    assert outcome.status is SddIntegrationStatus.UNRECOVERABLE
    assert "automatic recovery refuses a detached HEAD" in (outcome.error or "")
    assert (
        git(["rev-parse", "HEAD"], clone_dir).stdout.strip()
        != git(["rev-parse", "refs/heads/main"], clone_dir).stdout.strip()
    )


def test_failed_reattach_does_not_enter_destructive_recovery(
    tmp_path: Path,
) -> None:
    _remote, _seed, clone_dir = _build_detached_checkout(tmp_path)

    def fail_switch(
        repo_root: Path,
        args: list[str],
        *,
        op: str,
        network: bool = False,
    ) -> subprocess.CompletedProcess[str]:
        if args == ["switch", "main"]:
            return subprocess.CompletedProcess(
                ["git", *args], 1, stdout="", stderr="injected switch failure"
            )
        return _runner(repo_root, args, op=op, network=network)

    outcome = integrate_machine_managed_sdd_repository(
        clone_dir,
        git_runner=fail_switch,
    )

    assert outcome.status is SddIntegrationStatus.UNRECOVERABLE
    assert "could not reattach detached HEAD" in (outcome.error or "")
    assert "injected switch failure" in (outcome.error or "")
    assert (
        "## HEAD (no branch)"
        in git(["status", "--branch", "--porcelain"], clone_dir).stdout
    )
    assert git(["for-each-ref", "refs/sase/recovery"], clone_dir).stdout == ""


def test_pull_sdd_clone_logs_successful_reattachment_and_clears_marker(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    clone_dir = tmp_path / "plans"
    clone_dir.mkdir()
    cleared: list[Path] = []
    outcome = SddIntegrationOutcome(
        SddIntegrationStatus.SUCCESS,
        upstream_present=True,
        reattached_branch="main",
    )

    monkeypatch.setattr(
        "sase.sdd._repository_recovery_markers.admit_failed_integration_cooldown",
        lambda *_args, **_kwargs: None,
    )
    monkeypatch.setattr(
        "sase.sdd._repository_recovery_markers.clear_failed_integration_marker",
        lambda path: cleared.append(path),
    )
    monkeypatch.setattr(
        "sase.sdd._repository_transaction.integrate_machine_managed_sdd_repository",
        lambda *_args, **_kwargs: outcome,
    )

    with caplog.at_level(logging.WARNING, logger="sase.sdd._store_integration"):
        assert pull_sdd_clone(clone_dir, fresh=True) is True

    assert cleared == [clone_dir]
    assert "Reattached detached HEAD of workspace SDD clone" in caplog.text
    assert str(clone_dir) in caplog.text
    assert "main" in caplog.text
