"""Tests for frozen-release tag resolution in git version probing."""

from __future__ import annotations

import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path

import pytest

from sase.mode_switch.plan import compare_versions
from sase.version._display import derive_display_version
from sase.version._git import probe_git_metadata, probe_git_metadata_at_ref


@dataclass(frozen=True)
class _FrozenReleaseRepo:
    root: Path
    release_bump: str
    release_repair: str
    main_before_copyback: str
    main_after_copyback: str


def _git(repo: Path, *args: str) -> str:
    completed = subprocess.run(
        ["git", "-C", str(repo), *args],
        check=True,
        capture_output=True,
        text=True,
    )
    return completed.stdout.strip()


def _init_repo(repo: Path) -> None:
    if shutil.which("git") is None:
        pytest.skip("git is not available")
    repo.mkdir(parents=True, exist_ok=True)
    _git(repo, "init", "-b", "main")
    no_hooks = repo / ".git" / "no-hooks"
    no_hooks.mkdir(exist_ok=True)
    _git(repo, "config", "user.email", "test@example.com")
    _git(repo, "config", "user.name", "Test User")
    _git(repo, "config", "commit.gpgsign", "false")
    _git(repo, "config", "tag.gpgSign", "false")
    _git(repo, "config", "core.hooksPath", str(no_hooks))


def _write_pyproject(repo: Path, version: str) -> None:
    (repo / "pyproject.toml").write_text(
        f'[project]\nname = "demo"\nversion = "{version}"\n',
        encoding="utf-8",
    )


def _commit_all(repo: Path, message: str) -> str:
    _git(repo, "add", "-A")
    _git(repo, "commit", "-m", message)
    return _git(repo, "rev-parse", "HEAD")


def _build_frozen_release_repo(tmp_path: Path) -> _FrozenReleaseRepo:
    repo = tmp_path / "repo"
    _init_repo(repo)

    _write_pyproject(repo, "1.0.0")
    _commit_all(repo, "release 1.0.0")
    _git(repo, "tag", "v1.0.0")

    (repo / "shared.txt").write_text("shared\n", encoding="utf-8")
    _commit_all(repo, "shared work before branch")

    _git(repo, "checkout", "-b", "release/v1.1.0")
    _write_pyproject(repo, "1.1.0")
    release_bump = _commit_all(repo, "bump version to 1.1.0")

    (repo / "repair.txt").write_text("repair\n", encoding="utf-8")
    release_repair = _commit_all(repo, "release repair")
    _git(repo, "tag", "v1.1.0")

    _git(repo, "checkout", "main")
    (repo / "main.txt").write_text("feature\n", encoding="utf-8")
    main_before_copyback = _commit_all(repo, "main commit before copy-back")

    _write_pyproject(repo, "1.1.0")
    main_after_copyback = _commit_all(repo, "copy back 1.1.0 version")

    return _FrozenReleaseRepo(
        root=repo,
        release_bump=release_bump,
        release_repair=release_repair,
        main_before_copyback=main_before_copyback,
        main_after_copyback=main_after_copyback,
    )


def test_frozen_release_uses_declared_tag_after_copy_back(tmp_path: Path) -> None:
    fixture = _build_frozen_release_repo(tmp_path)

    before = probe_git_metadata_at_ref(fixture.root, fixture.main_before_copyback)
    assert before.warning is None
    assert before.metadata is not None
    assert before.metadata.tag == "v1.0.0"
    assert before.metadata.distance == 2
    assert (
        derive_display_version("1.0.0", before.metadata)
        == f"1.0.0+2.g{before.metadata.short_commit}"
    )

    after = probe_git_metadata(fixture.root)
    assert after.warning is None
    assert after.metadata is not None
    assert after.metadata.tag == "v1.1.0"
    assert after.metadata.distance == 2
    label = derive_display_version("1.1.0", after.metadata)
    assert label == f"1.1.0+2.g{after.metadata.short_commit}"
    assert compare_versions(label, "1.1.0") == -1


def test_probed_ref_decides_declared_tag_not_working_tree(tmp_path: Path) -> None:
    fixture = _build_frozen_release_repo(tmp_path)
    _git(fixture.root, "checkout", fixture.main_before_copyback)

    branch_result = probe_git_metadata_at_ref(fixture.root, "main")
    assert branch_result.warning is None
    assert branch_result.metadata is not None
    assert branch_result.metadata.tag == "v1.1.0"
    assert branch_result.metadata.distance == 2
    assert (
        derive_display_version("1.1.0", branch_result.metadata)
        == f"1.1.0+2.g{branch_result.metadata.short_commit}"
    )

    head_result = probe_git_metadata(fixture.root)
    assert head_result.warning is None
    assert head_result.metadata is not None
    assert head_result.metadata.tag == "v1.0.0"
    assert head_result.metadata.distance == 2
    assert (
        derive_display_version("1.0.0", head_result.metadata)
        == f"1.0.0+2.g{head_result.metadata.short_commit}"
    )

    # An uncommitted version edit must not change the resolved tag.
    _write_pyproject(fixture.root, "1.1.0")
    dirty_head = probe_git_metadata(fixture.root)
    assert dirty_head.warning is None
    assert dirty_head.metadata is not None
    assert dirty_head.metadata.tag == "v1.0.0"
    assert dirty_head.metadata.distance == 2
    assert dirty_head.metadata.dirty is True


def test_release_branch_commits_before_and_at_tag(tmp_path: Path) -> None:
    fixture = _build_frozen_release_repo(tmp_path)

    bump = probe_git_metadata_at_ref(fixture.root, fixture.release_bump)
    assert bump.warning is None
    assert bump.metadata is not None
    assert bump.metadata.tag == "v1.0.0"
    assert bump.metadata.distance == 2
    assert (
        derive_display_version("1.1.0", bump.metadata)
        == f"1.0.0+2.g{bump.metadata.short_commit}"
    )

    tagged = probe_git_metadata_at_ref(fixture.root, fixture.release_repair)
    assert tagged.warning is None
    assert tagged.metadata is not None
    assert tagged.metadata.tag == "v1.1.0"
    assert tagged.metadata.distance == 0
    assert derive_display_version("1.1.0", tagged.metadata) == "1.1.0"


def test_missing_local_tag_ignores_same_named_branch(tmp_path: Path) -> None:
    fixture = _build_frozen_release_repo(tmp_path)
    _git(fixture.root, "tag", "-d", "v1.1.0")
    _git(fixture.root, "branch", "v1.1.0", fixture.release_repair)

    result = probe_git_metadata(fixture.root)
    assert result.warning is None
    assert result.metadata is not None
    assert result.metadata.tag == "v1.0.0"
    assert result.metadata.distance == 3
    assert (
        derive_display_version("1.1.0", result.metadata)
        == f"1.0.0+3.g{result.metadata.short_commit}"
    )


def test_newer_merged_tag_wins_over_older_declared_version(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    _init_repo(repo)

    _write_pyproject(repo, "1.0.0")
    _commit_all(repo, "initial")
    _git(repo, "checkout", "-b", "release/v1.5.0")
    _write_pyproject(repo, "1.5.0")
    _commit_all(repo, "frozen 1.5.0")
    _git(repo, "tag", "v1.5.0")

    _git(repo, "checkout", "main")
    _write_pyproject(repo, "2.0.0")
    _commit_all(repo, "release 2.0.0")
    _git(repo, "tag", "v2.0.0")

    _write_pyproject(repo, "1.5.0")
    _commit_all(repo, "downgraded declared version")

    result = probe_git_metadata(repo)
    assert result.warning is None
    assert result.metadata is not None
    assert result.metadata.tag == "v2.0.0"
    assert result.metadata.distance == 1
    assert (
        derive_display_version("1.5.0", result.metadata)
        == f"2.0.0+1.g{result.metadata.short_commit}"
    )


def test_first_release_frozen_without_merged_tag(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    _init_repo(repo)

    _write_pyproject(repo, "0.1.0")
    _commit_all(repo, "initial untagged commit")

    _git(repo, "checkout", "-b", "release/v0.2.0")
    _write_pyproject(repo, "0.2.0")
    _commit_all(repo, "freeze 0.2.0")
    _git(repo, "tag", "v0.2.0")

    _git(repo, "checkout", "main")
    _write_pyproject(repo, "0.2.0")
    _commit_all(repo, "copy back 0.2.0")

    result = probe_git_metadata(repo)
    assert result.warning is None
    assert result.metadata is not None
    assert result.metadata.tag == "v0.2.0"
    assert result.metadata.distance == 1
    assert (
        derive_display_version("0.2.0", result.metadata)
        == f"0.2.0+1.g{result.metadata.short_commit}"
    )


@pytest.mark.parametrize(
    "pyproject_bytes",
    [
        pytest.param(b"[project\nversion = '1.1.0'\n", id="invalid-toml"),
        pytest.param(
            b'[project]\nname = "demo"\ndynamic = ["version"]\n',
            id="missing-static-version",
        ),
        pytest.param(
            b'\xff\xfe[project]\nversion = "1.1.0"\n',
            id="undecodable-utf8",
        ),
    ],
)
def test_unusable_pyproject_falls_back_silently_to_merged_tag(
    tmp_path: Path,
    pyproject_bytes: bytes,
) -> None:
    fixture = _build_frozen_release_repo(tmp_path)
    (fixture.root / "pyproject.toml").write_bytes(pyproject_bytes)
    _commit_all(fixture.root, "break pyproject.toml")

    result = probe_git_metadata(fixture.root)
    assert result.warning is None
    assert result.metadata is not None
    assert result.metadata.tag == "v1.0.0"
    assert result.metadata.distance == 4
    assert (
        derive_display_version("1.0.0", result.metadata)
        == f"1.0.0+4.g{result.metadata.short_commit}"
    )
