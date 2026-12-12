"""Origin-restore: missing origin is re-added from the primary's URL."""

from __future__ import annotations

import subprocess
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from sase.workspace_provider._utils_git import (
    is_origin_missing,
    origin_read_error,
)
from sase.workspace_provider._utils_origin import (
    heal_clone_origin_if_needed,
    reconcile_managed_checkout_origin,
)
from sase.workspace_provider.utils import (
    ensure_git_clone_at,
    non_interactive_git_env,
)
from sase.workspace_provider.rescue import preserve_local_commits
from tests.workspace_provider.test_rescue._helpers import (
    bundle_lists_sha,
    clone_and_fetch,
    redirect_state,
)
from sase._linked_repo_workspaces import _materialize_remote_identified_sidecar


def _run_git(cwd: Path, *args: str) -> str:
    result = subprocess.run(
        ["git", *args],
        cwd=cwd,
        capture_output=True,
        text=True,
        check=True,
        env=non_interactive_git_env(),
        stdin=subprocess.DEVNULL,
    )
    return result.stdout.strip()


def _make_primary(tmp_path: Path) -> tuple[Path, Path]:
    bare = tmp_path / "remote.git"
    primary = tmp_path / "primary"
    # Name the branch, or a clone's HEAD follows the host's init.defaultBranch
    # and its local commits land on a branch that never becomes ``main``.
    _run_git(tmp_path, "init", "--bare", "--initial-branch=main", str(bare))
    _run_git(tmp_path, "init", "--initial-branch=main", str(primary))
    _run_git(primary, "config", "user.email", "test@example.com")
    _run_git(primary, "config", "user.name", "Test User")
    (primary / "README.md").write_text("initial\n", encoding="utf-8")
    _run_git(primary, "add", "README.md")
    _run_git(primary, "commit", "-m", "initial")
    _run_git(primary, "branch", "-M", "main")
    _run_git(primary, "remote", "add", "origin", str(bare))
    _run_git(primary, "push", "-u", "origin", "main")
    return primary, bare


def test_missing_origin_is_restored_and_local_commit_survives(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    primary, bare = _make_primary(tmp_path)
    target = tmp_path / "primary_2"
    _run_git(tmp_path, "clone", str(primary), str(target))
    _run_git(target, "config", "user.email", "test@example.com")
    _run_git(target, "config", "user.name", "Test User")
    # Remove origin entirely, keep a local-only commit on main.
    _run_git(target, "remote", "remove", "origin")
    (target / "local.txt").write_text("local-only\n", encoding="utf-8")
    _run_git(target, "add", "local.txt")
    _run_git(target, "commit", "-m", "local-only commit")
    local_head = _run_git(target, "rev-parse", "HEAD")

    assert is_origin_missing(str(target))

    result = ensure_git_clone_at(
        str(primary),
        2,
        str(target),
        assume_managed_checkout=True,
    )

    assert result == str(target)
    assert _run_git(target, "remote", "get-url", "origin") == str(bare)
    # Local-only commit is still reachable from main.
    assert _run_git(target, "rev-parse", "HEAD") == local_head
    assert local_head in _run_git(target, "rev-list", "main")
    captured = capsys.readouterr()
    assert "Restored missing origin for managed checkout" in captured.err


def test_heal_clone_origin_adds_missing_origin(tmp_path: Path) -> None:
    primary, bare = _make_primary(tmp_path)
    target = tmp_path / "clone"
    _run_git(tmp_path, "clone", str(primary), str(target))
    _run_git(target, "remote", "remove", "origin")

    heal_clone_origin_if_needed(
        primary_workspace_dir=str(primary),
        target_checkout_dir=str(target),
    )

    assert _run_git(target, "remote", "get-url", "origin") == str(bare)


def test_origin_read_error_names_primary_only_for_primary() -> None:
    primary_result = MagicMock(returncode=1, stdout="", stderr="boom")
    managed_result = MagicMock(returncode=1, stdout="", stderr="boom")

    primary_message = origin_read_error(
        "/work/primary", primary_result, is_primary=True
    )
    managed_message = origin_read_error("/work/ws_2", managed_result)

    assert "primary workspace" in primary_message.lower()
    assert "primary workspace" not in managed_message.lower()
    assert "/work/ws_2" in managed_message


def test_is_origin_missing_false_when_config_succeeds(tmp_path: Path) -> None:
    primary, _ = _make_primary(tmp_path)
    assert not is_origin_missing(str(primary))


def test_unreadable_origin_without_missing_evidence_still_fails(
    tmp_path: Path,
) -> None:
    primary, _ = _make_primary(tmp_path)
    checkout = tmp_path / "checkout"
    _run_git(tmp_path, "clone", str(primary), str(checkout))

    with (
        patch(
            "sase.workspace_provider._utils_origin._run_git_remote_get_url"
        ) as mock_get_url,
        patch(
            "sase.workspace_provider._utils_origin._is_origin_missing",
            return_value=False,
        ),
    ):
        primary_ok = MagicMock(returncode=0, stdout="git@github.com:u/r.git\n")
        checkout_fail = MagicMock(returncode=128, stdout="", stderr="locked")
        mock_get_url.side_effect = [primary_ok, checkout_fail]

        with pytest.raises(RuntimeError, match="could not be read"):
            reconcile_managed_checkout_origin(
                str(checkout),
                primary_workspace_dir=str(primary),
                assume_managed_checkout=True,
            )


def _clone_with_identity(remote: Path, target: Path) -> Path:
    _run_git(target.parent, "clone", "--quiet", str(remote), str(target))
    _run_git(target, "config", "user.email", "test@example.com")
    _run_git(target, "config", "user.name", "Test User")
    _run_git(target, "config", "commit.gpgsign", "false")
    return target


def _make_local_commit(repo: Path) -> str:
    (repo / "local-only.txt").write_text("local-only\n", encoding="utf-8")
    _run_git(repo, "add", "local-only.txt")
    _run_git(repo, "commit", "-m", "local-only commit")
    return _run_git(repo, "rev-parse", "HEAD")


def _assert_bundle_recovers_commit(
    bundle: Path, remote: Path, sha: str, fresh: Path
) -> None:
    assert bundle_lists_sha(bundle, sha)
    repo = clone_and_fetch(bundle, remote, fresh)
    assert _run_git(repo, "cat-file", "-e", sha) == ""


def test_required_preservation_bundles_tag_only_local_commit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home, _notified = redirect_state(tmp_path, monkeypatch)
    primary, remote = _make_primary(tmp_path)
    checkout = _clone_with_identity(remote, tmp_path / "tag-only")
    local_sha = _make_local_commit(checkout)
    _run_git(checkout, "tag", "only-copy", local_sha)
    _run_git(checkout, "reset", "--hard", "origin/main")
    assert local_sha in _run_git(checkout, "rev-list", "--tags", "--not", "--remotes")

    record = preserve_local_commits(
        checkout,
        workspace_dir=checkout,
        workspace_num=7,
        label="tag-only",
        reason="required preservation includes local-only tag history",
        require_git_repo=True,
    )

    assert record is not None and record.bundle_path is not None
    _assert_bundle_recovers_commit(
        record.bundle_path, remote, local_sha, tmp_path / "tag-fresh"
    )
    assert _run_git(primary, "rev-parse", "HEAD") != local_sha
    assert home.exists()


def test_required_preservation_bundles_branch_overwritten_from_detached_head(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home, _notified = redirect_state(tmp_path, monkeypatch)
    _primary, remote = _make_primary(tmp_path)
    checkout = _clone_with_identity(remote, tmp_path / "different-head")
    local_sha = _make_local_commit(checkout)
    _run_git(checkout, "checkout", "--detach", "origin/main")
    assert _run_git(checkout, "rev-parse", "main") == local_sha

    from sase.workspace_provider._lease_git import prepare_from_primary_remote

    prepare_from_primary_remote(
        checkout,
        workspace_num=7,
        credential_budget=None,
        env={},
    )

    assert _run_git(checkout, "rev-parse", "main") != local_sha
    bundle = next(home.rglob("local-commits.bundle"))
    _assert_bundle_recovers_commit(
        bundle, remote, local_sha, tmp_path / "detached-fresh"
    )


def test_required_preservation_raises_on_malformed_packed_refs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    redirect_state(tmp_path, monkeypatch)
    _primary, remote = _make_primary(tmp_path)
    checkout = _clone_with_identity(remote, tmp_path / "malformed-refs")
    _make_local_commit(checkout)
    _run_git(checkout, "pack-refs", "--all")
    with (checkout / ".git" / "packed-refs").open("a", encoding="utf-8") as f:
        f.write("invalid packed refs line\n")

    with pytest.raises(RuntimeError, match="verify local commit preservation"):
        preserve_local_commits(
            checkout,
            workspace_dir=checkout,
            workspace_num=7,
            label="malformed-refs",
            reason="unreadable packed refs must fail closed",
            require_git_repo=True,
        )

    assert checkout.is_dir()
    assert "invalid packed refs line" in (checkout / ".git" / "packed-refs").read_text()


def test_required_preservation_probe_and_bundle_failures_stop_lease_reset(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    redirect_state(tmp_path, monkeypatch)
    _primary, remote = _make_primary(tmp_path)
    checkout = _clone_with_identity(remote, tmp_path / "probe-failure")
    local_sha = _make_local_commit(checkout)
    from sase.workspace_provider import _rescue_git
    from sase.workspace_provider._lease_git import prepare_from_primary_remote
    from sase.workspace_provider._lease_model import OperationalLeaseError

    original = _rescue_git.run_git

    def fail_probe(repo_root: Path, *args: str) -> subprocess.CompletedProcess[str]:
        if args[:1] == ("for-each-ref",):
            return subprocess.CompletedProcess(
                ["git", *args], 1, "", "injected ref failure"
            )
        return original(repo_root, *args)

    monkeypatch.setattr(_rescue_git, "run_git", fail_probe)
    with pytest.raises(RuntimeError, match="injected ref failure"):
        preserve_local_commits(
            checkout,
            workspace_dir=checkout,
            workspace_num=7,
            label="probe-failure",
            reason="an injected ref probe failure must not look empty",
            require_git_repo=True,
        )
    assert _run_git(checkout, "rev-parse", "HEAD") == local_sha

    monkeypatch.setattr(_rescue_git, "run_git", original)
    real_run_git = _rescue_git.run_git

    def fail_bundle(repo_root: Path, *args: str) -> subprocess.CompletedProcess[str]:
        if args[:2] == ("bundle", "create"):
            return subprocess.CompletedProcess(
                ["git", *args], 1, "", "injected bundle failure"
            )
        return real_run_git(repo_root, *args)

    monkeypatch.setattr(_rescue_git, "run_git", fail_bundle)
    with pytest.raises(
        OperationalLeaseError, match="could not preserve local-only commits"
    ):
        prepare_from_primary_remote(
            checkout,
            workspace_num=7,
            credential_budget=None,
            env={},
        )
    assert _run_git(checkout, "rev-parse", "HEAD") == local_sha


def test_required_preservation_creates_no_entry_for_published_checkout(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    home, _notified = redirect_state(tmp_path, monkeypatch)
    _primary, remote = _make_primary(tmp_path)
    checkout = _clone_with_identity(remote, tmp_path / "published")

    record = preserve_local_commits(
        checkout,
        workspace_dir=checkout,
        workspace_num=7,
        label="published",
        reason="healthy published checkout should need no preservation",
        require_git_repo=True,
    )

    assert record is None
    assert not list(home.rglob("local-commits.bundle"))


def test_sidecar_with_missing_origin_restores_remote_without_discarding_head(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    primary, remote = _make_primary(tmp_path)
    sidecar = _clone_with_identity(remote, tmp_path / "sidecar")
    local_sha = _make_local_commit(sidecar)
    _run_git(sidecar, "remote", "remove", "origin")

    result = _materialize_remote_identified_sidecar(
        primary_dir=str(primary),
        workspace_dir=str(sidecar),
        workspace_num=7,
        expected_remote_url=str(remote),
    )

    assert result == str(sidecar)
    assert _run_git(sidecar, "remote", "get-url", "origin") == str(remote)
    assert _run_git(sidecar, "rev-parse", "HEAD") == local_sha
    assert local_sha in _run_git(sidecar, "rev-list", "--all")


def test_sidecar_remote_replacement_preserves_unpushed_commit(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    home, _notified = redirect_state(tmp_path, monkeypatch)
    primary, old_remote = _make_primary(tmp_path)
    sidecar = _clone_with_identity(old_remote, tmp_path / "sidecar-replace")
    local_sha = _make_local_commit(sidecar)
    new_remote = tmp_path / "new-remote.git"
    seed = tmp_path / "new-seed"
    _run_git(tmp_path, "init", "--bare", "--initial-branch=main", str(new_remote))
    _run_git(tmp_path, "init", "--initial-branch=main", str(seed))
    _run_git(seed, "config", "user.email", "test@example.com")
    _run_git(seed, "config", "user.name", "Test User")
    (seed / "README.md").write_text("new remote\n", encoding="utf-8")
    _run_git(seed, "add", "README.md")
    _run_git(seed, "commit", "-m", "new remote")
    _run_git(seed, "remote", "add", "origin", str(new_remote))
    _run_git(seed, "push", "-u", "origin", "main")

    def materialize(
        target: Path,
        remote_url: str,
        **_kwargs: object,
    ) -> None:
        target.parent.mkdir(parents=True, exist_ok=True)
        subprocess.run(
            ["git", "clone", "--quiet", remote_url, str(target)],
            check=True,
            capture_output=True,
            text=True,
        )

    monkeypatch.setattr(
        "sase.sdd._store_link.ensure_sidecar_sdd_clone",
        materialize,
    )
    _materialize_remote_identified_sidecar(
        primary_dir=str(primary),
        workspace_dir=str(sidecar),
        workspace_num=7,
        expected_remote_url=str(new_remote),
    )

    assert _run_git(sidecar, "remote", "get-url", "origin") == str(new_remote)
    assert _run_git(sidecar, "rev-parse", "HEAD") != local_sha
    bundle = next(home.rglob("local-commits.bundle"))
    _assert_bundle_recovers_commit(
        bundle,
        old_remote,
        local_sha,
        tmp_path / "sidecar-recovery",
    )
