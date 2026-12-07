from __future__ import annotations

import subprocess
from pathlib import Path

import pytest


def git(repo: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", *args], cwd=repo, check=True, capture_output=True, text=True
    )


def git_no_check(repo: Path, *args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", *args], cwd=repo, check=False, capture_output=True, text=True
    )


def _configure(repo: Path) -> None:
    git(repo, "config", "user.email", "test@test.com")
    git(repo, "config", "user.name", "Test")
    git(repo, "config", "commit.gpgsign", "false")


def redirect_state(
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


def rescue_entries(home: Path) -> list[Path]:
    return sorted(path.parent for path in home.rglob("manifest.json"))


def init_origin(path: Path) -> None:
    path.mkdir(parents=True)
    git_no_check(path, "init", "-q", "-b", "main", str(path))
    _configure(path)
    (path / "README.md").write_text("origin v1\n", encoding="utf-8")
    git(path, "add", ".")
    git(path, "commit", "-q", "-m", "init")


def clone(origin: Path, target: Path) -> Path:
    git_no_check(target.parent, "clone", "-q", str(origin), str(target))
    _configure(target)
    return target


def head(repo: Path, ref: str = "HEAD") -> str:
    return git(repo, "rev-parse", ref).stdout.strip()


def bundle_shas(bundle: Path) -> str:
    return subprocess.run(
        ["git", "bundle", "list-heads", str(bundle)],
        check=True,
        capture_output=True,
        text=True,
    ).stdout


def seed_unpublishable_sidecar(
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
    init_origin(origin)
    sidecar = workspace / "sase" / "repos" / "plans"
    sidecar.parent.mkdir(parents=True, exist_ok=True)
    clone(origin, sidecar)
    (sidecar / "note.md").write_text("unpublished\n", encoding="utf-8")
    git(sidecar, "add", ".")
    git(sidecar, "commit", "-q", "-m", "unpublished sidecar commit")
    sha = head(sidecar)
    git(sidecar, "remote", "set-url", "origin", str(tmp_path / "does-not-exist.git"))
    return sidecar, sha, origin
