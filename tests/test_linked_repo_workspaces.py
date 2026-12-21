"""Tests for linked repository workspace clone lifecycle behavior."""

from __future__ import annotations

from pathlib import Path
import subprocess

import pytest

from sase.linked_repos import (
    clear_workspace_repos,
    materialize_linked_repo_workspace,
    refresh_clean_linked_checkout,
)
from tests.sdd_store._helpers import (
    clone,
    commit_all,
    git,
    init_bare_repo,
    init_git_identity,
)


def _normalize_staged_clone_dest(
    commands: list[list[str]], expected_dest: Path
) -> list[list[str]]:
    normalized: list[list[str]] = []
    for args in commands:
        stage = Path(args[-1])
        assert stage != expected_dest
        assert stage.name == "clone"
        assert stage.parent.parent == expected_dest.parent / ".sase-sdd-clone-staging"
        normalized.append([*args[:-1], str(expected_dest)])
    return normalized


def test_clear_workspace_repos_renames_whole_tree_and_defers_delete(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repos = tmp_path / "sase" / "repos"
    (repos / "linked" / "core").mkdir(parents=True)
    (repos / "plans").mkdir()
    (repos / "legacy-junk.txt").write_text("remove", encoding="utf-8")
    popen_calls: list[tuple[list[str], dict[str, object]]] = []
    monkeypatch.setattr(
        "sase.linked_repos.subprocess.Popen",
        lambda args, **kwargs: popen_calls.append((args, kwargs)),
    )

    clear_workspace_repos(tmp_path, 10)

    assert not repos.exists()
    trashed = list((tmp_path / ".sase" / "trash").glob("repos-*"))
    assert len(trashed) == 1
    assert (trashed[0] / "plans").is_dir()
    assert (trashed[0] / "legacy-junk.txt").is_file()
    assert len(popen_calls) == 1
    assert str(trashed[0]) in popen_calls[0][0]
    assert popen_calls[0][1]["start_new_session"] is True


def test_clear_workspace_repos_sweeps_stale_trash(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    stale = tmp_path / ".sase" / "trash" / "repos-stale"
    stale.mkdir(parents=True)
    launched: list[list[str]] = []
    monkeypatch.setattr(
        "sase.linked_repos.subprocess.Popen",
        lambda args, **_kwargs: launched.append(args),
    )

    clear_workspace_repos(tmp_path, 10)

    assert launched and str(stale) in launched[0]


@pytest.mark.parametrize("workspace_num", [0, 1])
def test_clear_workspace_repos_preserves_primary_checkout(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, workspace_num: int
) -> None:
    plans = tmp_path / "sase" / "repos" / "plans"
    plans.mkdir(parents=True)
    monkeypatch.setattr(
        "sase.linked_repos.subprocess.Popen",
        lambda *_args, **_kwargs: pytest.fail("primary guard spawned deletion"),
    )

    clear_workspace_repos(tmp_path, workspace_num)

    assert plans.is_dir()


@pytest.mark.parametrize("shape", ["file", "symlink"])
def test_clear_workspace_repos_removes_non_directory_shapes(
    tmp_path: Path, shape: str
) -> None:
    repos = tmp_path / "sase" / "repos"
    repos.parent.mkdir(parents=True)
    if shape == "file":
        repos.write_text("junk", encoding="utf-8")
    else:
        target = tmp_path / "outside"
        target.mkdir()
        repos.symlink_to(target, target_is_directory=True)

    clear_workspace_repos(tmp_path, 10)

    assert not repos.exists()
    if shape == "symlink":
        assert target.is_dir()


def test_clear_workspace_repos_falls_back_to_synchronous_delete(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repos = tmp_path / "sase" / "repos"
    repos.mkdir(parents=True)
    monkeypatch.setattr(
        "sase.linked_repos.subprocess.Popen",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(OSError("spawn failed")),
    )

    clear_workspace_repos(tmp_path, 10)

    assert not repos.exists()
    assert list((tmp_path / ".sase" / "trash").iterdir()) == []


def test_clear_workspace_repos_is_noop_when_root_is_absent(tmp_path: Path) -> None:
    clear_workspace_repos(tmp_path, 10)

    assert not (tmp_path / "sase" / "repos").exists()
    assert not (tmp_path / ".sase").exists()


def test_materialize_creates_fresh_linked_clone(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    host = tmp_path / "main_10"
    (host / ".git" / "info").mkdir(parents=True)
    target = host / "sase" / "repos" / "linked" / "core"
    ensured: list[str] = []

    def ensure_clone(_primary: str, _num: int, path: str, **_kwargs: object) -> str:
        ensured.append(path)
        Path(path).mkdir(parents=True, exist_ok=True)
        subprocess.run(["git", "init", "-q", path], check=True)
        (Path(path) / ".git/info/exclude").write_text("")
        return path

    monkeypatch.setattr(
        "sase.workspace_provider.utils.ensure_git_clone_at",
        ensure_clone,
    )
    monkeypatch.setattr(
        "sase.sdd.store.ensure_workspace_sdd_clone", lambda *_args: None
    )

    result = materialize_linked_repo_workspace(
        primary_dir=str(tmp_path / "core"),
        workspace_dir=str(target),
        workspace_num=10,
    )

    assert result == str(target.resolve())
    assert ensured == [str(target.resolve())]
    host_exclude = host / ".git" / "info" / "exclude"
    assert not host_exclude.exists()
    clone_exclude = target / ".git" / "info" / "exclude"
    assert clone_exclude.read_text(encoding="utf-8").splitlines() == [
        ".sase/",
        "/sase/repos/",
    ]

    materialize_linked_repo_workspace(
        primary_dir=str(tmp_path / "core"),
        workspace_dir=str(target),
        workspace_num=10,
    )

    assert clone_exclude.read_text(encoding="utf-8").splitlines() == [
        ".sase/",
        "/sase/repos/",
    ]


def test_sidecar_materialization_uses_remote_not_divergent_primary(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    remote = tmp_path / "research.git"
    primary = tmp_path / "primary-research"
    remote_seed = tmp_path / "remote-seed"
    target = tmp_path / "workspace" / "sase" / "repos" / "research"
    wrong_remote = tmp_path / "wrong.git"
    init_bare_repo(remote)
    clone(remote, primary)
    readme = primary / "README.md"
    readme.write_text("initial\n", encoding="utf-8")
    commit_all(primary, "Initialize research")
    git(["push", "-u", "origin", "main"], primary)
    clone(remote, remote_seed)

    readme.write_text("durable primary only\n", encoding="utf-8")
    commit_all(primary, "Unpushed durable-primary research")
    primary_only_head = git(["rev-parse", "HEAD"], primary).stdout.strip()
    (remote_seed / "README.md").write_text("authoritative remote\n", encoding="utf-8")
    commit_all(remote_seed, "Advance research remote incompatibly")
    git(["push"], remote_seed)
    remote_head = git(["rev-parse", "HEAD"], remote_seed).stdout.strip()

    target.mkdir(parents=True)
    git(["init", "-q"], target)
    init_git_identity(target)
    git(["remote", "add", "origin", str(wrong_remote)], target)
    (target / "stale.txt").write_text("wrong clone\n", encoding="utf-8")
    commit_all(target, "Commit stale workspace content")
    clone_commands: list[list[str]] = []
    from sase.sdd import _commit

    original_run_sdd_git = _commit.run_sdd_git

    def record_git(args: list[str], **kwargs):
        if args and args[0] == "clone":
            clone_commands.append(args)
        return original_run_sdd_git(args, **kwargs)

    monkeypatch.setattr("sase.sdd._commit.run_sdd_git", record_git)
    # Pin the reference-clone path; the Git mirror would serve otherwise.
    monkeypatch.setattr(
        "sase.workspace_provider.git_mirror.git_mirror_cache_enabled",
        lambda _host: False,
    )

    result = materialize_linked_repo_workspace(
        primary_dir=str(primary),
        workspace_dir=str(target),
        workspace_num=10,
        expected_remote_url=str(remote),
    )

    assert result == str(target.resolve())
    assert not (target / "stale.txt").exists()
    assert (target / "README.md").read_text(encoding="utf-8") == (
        "authoritative remote\n"
    )
    assert git(["rev-parse", "HEAD"], target).stdout.strip() == remote_head
    assert (
        primary_only_head not in git(["rev-list", "--all"], target).stdout.splitlines()
    )
    assert git(["status", "--porcelain"], target).stdout == ""
    assert not (target / ".git" / "rebase-merge").exists()
    assert not (target / ".git" / "rebase-apply").exists()
    assert not (target / ".git" / "objects" / "info" / "alternates").exists()
    assert git(["remote", "get-url", "origin"], target).stdout.strip() == str(remote)
    assert _normalize_staged_clone_dest(clone_commands, target) == [
        [
            "clone",
            "--reference-if-able",
            str(primary),
            "--dissociate",
            str(remote),
            str(target),
        ]
    ]


def _behind_linked_core_checkout(tmp_path: Path) -> tuple[Path, Path, str, str]:
    """Return ``(primary, workspace_clone, old_head, new_head)``.

    The workspace clone is on ``main``, clean, and strictly behind origin.
    """

    remote = tmp_path / "core.git"
    primary = tmp_path / "core-primary"
    host = tmp_path / "main_10"
    target = host / "sase" / "repos" / "linked" / "core"
    init_bare_repo(remote)
    clone(remote, primary)
    (primary / "README.md").write_text("v1\n", encoding="utf-8")
    commit_all(primary, "core v1")
    git(["push", "-u", "origin", "main"], primary)
    clone(remote, target)
    old_head = git(["rev-parse", "HEAD"], target).stdout.strip()
    (primary / "README.md").write_text("v2\n", encoding="utf-8")
    commit_all(primary, "core v2")
    git(["push"], primary)
    new_head = git(["rev-parse", "HEAD"], primary).stdout.strip()
    return primary, target, old_head, new_head


def test_materialize_fast_forwards_clean_clone_behind_origin(tmp_path: Path) -> None:
    primary, target, old_head, new_head = _behind_linked_core_checkout(tmp_path)
    assert git(["rev-parse", "HEAD"], target).stdout.strip() == old_head

    result = materialize_linked_repo_workspace(
        primary_dir=str(primary),
        workspace_dir=str(target),
        workspace_num=10,
    )

    assert result == str(target.resolve())
    assert git(["rev-parse", "HEAD"], target).stdout.strip() == new_head
    assert git(["status", "--porcelain"], target).stdout == ""


def test_materialize_leaves_dirty_behind_checkout_alone(tmp_path: Path) -> None:
    primary, target, old_head, _new_head = _behind_linked_core_checkout(tmp_path)
    (target / "README.md").write_text("local edit\n", encoding="utf-8")

    result = materialize_linked_repo_workspace(
        primary_dir=str(primary),
        workspace_dir=str(target),
        workspace_num=10,
    )

    assert result == str(target.resolve())
    assert git(["rev-parse", "HEAD"], target).stdout.strip() == old_head
    assert (target / "README.md").read_text(encoding="utf-8") == "local edit\n"


def test_materialize_does_not_reset_diverged_checkout(tmp_path: Path) -> None:
    primary, target, old_head, new_head = _behind_linked_core_checkout(tmp_path)
    (target / "NOTES.md").write_text("local-only\n", encoding="utf-8")
    commit_all(target, "local-only commit")
    local_head = git(["rev-parse", "HEAD"], target).stdout.strip()
    assert local_head not in {old_head, new_head}

    result = materialize_linked_repo_workspace(
        primary_dir=str(primary),
        workspace_dir=str(target),
        workspace_num=10,
    )

    assert result == str(target.resolve())
    assert git(["rev-parse", "HEAD"], target).stdout.strip() == local_head
    assert (target / "NOTES.md").read_text(encoding="utf-8") == "local-only\n"


def test_refresh_clean_linked_checkout_is_noop_for_non_git_path(
    tmp_path: Path,
) -> None:
    missing = tmp_path / "not-a-repo"
    missing.mkdir()
    assert refresh_clean_linked_checkout(str(missing)) is None
    assert refresh_clean_linked_checkout(str(tmp_path / "absent")) is None
