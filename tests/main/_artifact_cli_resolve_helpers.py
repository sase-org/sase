"""Shared helpers for read-only evidence resolution tests."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
import subprocess
from types import SimpleNamespace

from sase.project_display_names import (
    ProjectDisplaySnapshot,
    ProjectRefDisplaySnapshot,
)
from sase.repo_inventory import RepoRecord
from sase.sdd.evidence_resolution import _EvidenceResolver
from sase.sdd.evidence_resolution_git import EvidenceGitRunner
from sase.sdd.store import SddStore

__all__ = [
    "Project",
    "git",
    "git_runner",
    "make_resolver",
    "remote_and_clone",
    "sidecar_store",
]


@dataclass(frozen=True)
class Project:
    key: str
    label: str
    workspace: Path | None
    enabled: bool = True


def git(repo: Path, *args: str) -> str:
    completed = subprocess.run(
        ["git", *args],
        cwd=repo,
        capture_output=True,
        text=True,
        check=True,
    )
    return completed.stdout.strip()


def git_runner(
    cwd: Path,
    args: list[str],
    *,
    network: bool = False,
    **_kwargs: object,
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["git", *args],
        cwd=cwd,
        capture_output=True,
        text=True,
        check=False,
        timeout=5 if network else None,
    )


def remote_and_clone(tmp_path: Path, *, with_document: bool) -> tuple[Path, Path, str]:
    remote = tmp_path / "remote.git"
    work = tmp_path / "work"
    clone = tmp_path / "clone"
    remote.mkdir()
    subprocess.run(
        ["git", "init", "--bare", "--initial-branch=main", str(remote)],
        check=True,
        capture_output=True,
    )
    subprocess.run(
        ["git", "init", "--initial-branch=main", str(work)],
        check=True,
        capture_output=True,
    )
    git(work, "config", "user.name", "Evidence Test")
    git(work, "config", "user.email", "evidence@example.invalid")
    (work / "README.md").write_text("base\n", encoding="utf-8")
    if with_document:
        (work / "2026").mkdir()
        (work / "2026/report.md").write_text("report\n", encoding="utf-8")
    git(work, "add", ".")
    git(work, "commit", "-m", "Initial")
    sha = git(work, "rev-parse", "HEAD")
    git(work, "remote", "add", "origin", str(remote))
    git(work, "push", "-u", "origin", "main")
    subprocess.run(
        ["git", "clone", str(remote), str(clone)], check=True, capture_output=True
    )
    git(clone, "remote", "set-head", "origin", "main")
    return remote, clone, sha


def make_resolver(
    project_specs: dict[str, Project],
    stores: dict[str, SddStore],
    *,
    inventories: dict[str, tuple[RepoRecord, ...]] | None = None,
    git_runner: EvidenceGitRunner = git_runner,
) -> _EvidenceResolver:
    display = ProjectRefDisplaySnapshot(
        display_snapshot=ProjectDisplaySnapshot(
            {key: project.label for key, project in project_specs.items()}
        )
    )

    def load_store(workspace: Path, _workspace_num: int) -> SddStore:
        key = next(
            key
            for key, project in project_specs.items()
            if project.workspace == workspace
        )
        return stores[key]

    def load_inventory(*, project: str) -> SimpleNamespace:
        return SimpleNamespace(records=(inventories or {}).get(project, ()))

    return _EvidenceResolver(
        project_specs,
        display,
        timeout=2,
        git_runner=git_runner,
        store_loader=load_store,
        inventory_loader=load_inventory,
    )


def sidecar_store(root: Path, remote: Path) -> SddStore:
    del remote
    return SddStore(
        storage="sidecar_repos",
        sdd_dir=root,
        repo_root=root,
        provider="github",
        sidecar_dirs={"research": root},
        sidecar_remote_urls={
            "research": "https://github.com/example/demo--research.git"
        },
    )
