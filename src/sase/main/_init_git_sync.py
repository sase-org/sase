"""Pre-check git rebase/pull synchronization for ``sase init`` commands."""

from __future__ import annotations

import argparse
from collections.abc import Mapping
from dataclasses import dataclass
import os
from pathlib import Path
import subprocess
import sys
from typing import Literal, TextIO

from sase.agent.identity import agent_marker_present
from sase.config import core as config_core
from sase.git_lock_retry import run_with_git_lock_retry
from sase.memory.locks import LockTimeoutError

from ._init_chezmoi_deploy import (
    chezmoi_deploy_lock,
    format_chezmoi_deploy_lock_timeout,
)
from .init_project_scope import is_project_directory

HOME_MEMORY_DEPLOY_BYPASS_ENV = "SASE_HOME_MEMORY_DEPLOY_BYPASS"
_GATE_COMMAND_VALUE = "1"
emitted_home_bypass_reasons: set[str] = set()


@dataclass(frozen=True)
class _GitSyncResult:
    """Outcome of one pre-check git rebase/pull sync."""

    status: Literal["synced", "skipped", "failed"]
    git_root: Path | None = None
    summary: str | None = None
    error: str | None = None


def home_memory_deploy_allowed(
    env: Mapping[str, str] | None = None,
    *,
    stderr: TextIO | None = None,
) -> bool:
    """Return whether this process may write, pull, or apply the home memory repo."""
    current = env if env is not None else os.environ
    if not agent_marker_present(current):
        return True
    gate = current.get("SASE_GATE_COMMAND")
    if isinstance(gate, str) and gate.strip() == _GATE_COMMAND_VALUE:
        return True
    bypass = current.get(HOME_MEMORY_DEPLOY_BYPASS_ENV)
    reason = bypass.strip() if isinstance(bypass, str) else ""
    if reason:
        _emit_home_memory_bypass_reason(
            reason, sys.stderr if stderr is None else stderr
        )
        return True
    return False


def _emit_home_memory_bypass_reason(reason: str, stream: TextIO) -> None:
    if reason in emitted_home_bypass_reasons:
        return
    emitted_home_bypass_reasons.add(reason)
    print(f"{HOME_MEMORY_DEPLOY_BYPASS_ENV}: {reason}", file=stream)


def _run_git(repo_path: Path, *args: str) -> subprocess.CompletedProcess[str]:
    result, _outcome = run_with_git_lock_retry(
        lambda: subprocess.run(
            ["git", "-C", str(repo_path), *args],
            capture_output=True,
            text=True,
            check=False,
        ),
        cwd=repo_path,
    )
    return result


def _invalidate_git_pulled_caches() -> None:
    from sase._linked_repo_identity import reset_repo_identity_caches
    from sase.config.core import clear_config_cache
    from sase.task_types.registry import reset_task_type_registry_cache

    clear_config_cache()
    reset_repo_identity_caches()
    reset_task_type_registry_cache()


def _rebase_pull_repo(repo_path: Path, *, command_label: str) -> _GitSyncResult:
    """Run ``git pull --rebase --autostash`` for *repo_path* when it tracks upstream."""
    try:
        repo_check = _run_git(repo_path, "rev-parse", "--show-toplevel")
    except FileNotFoundError:
        return _GitSyncResult("skipped", summary="not a git repository")

    if repo_check.returncode != 0 or not repo_check.stdout.strip():
        return _GitSyncResult("skipped", summary="not a git repository")

    git_root = Path(repo_check.stdout.strip()).resolve(strict=False)
    upstream = _run_git(
        git_root,
        "rev-parse",
        "--abbrev-ref",
        "--symbolic-full-name",
        "@{u}",
    )
    if upstream.returncode != 0:
        return _GitSyncResult(
            "skipped",
            git_root=git_root,
            summary="no upstream configured",
        )

    pull = _run_git(git_root, "pull", "--rebase", "--autostash")
    if pull.returncode != 0:
        detail = (
            pull.stderr.strip() or pull.stdout.strip() or "git pull --rebase failed"
        )
        return _GitSyncResult(
            "failed",
            git_root=git_root,
            error=f"{command_label}: pull failed in {git_root}: {detail}",
        )

    _invalidate_git_pulled_caches()
    lines = pull.stdout.strip().splitlines()
    first_stdout_line = lines[0] if lines else None
    return _GitSyncResult("synced", git_root=git_root, summary=first_stdout_line)


def _synced_git_roots(args: argparse.Namespace) -> set[Path]:
    context = getattr(args, "_init_onboarding_context", None)
    if context is not None:
        roots = getattr(context, "synced_git_roots", None)
        if isinstance(roots, set):
            return roots
        roots = set()
        context.synced_git_roots = roots
        return roots
    roots = getattr(args, "_init_synced_git_roots", None)
    if isinstance(roots, set):
        return roots
    roots = set()
    args._init_synced_git_roots = roots
    return roots


def _is_root_already_synced(path: Path, synced_roots: set[Path]) -> bool:
    if not synced_roots:
        return False
    resolved = path.resolve(strict=False)
    if resolved in synced_roots:
        return True
    try:
        repo_check = _run_git(resolved, "rev-parse", "--show-toplevel")
    except FileNotFoundError:
        return False
    if repo_check.returncode != 0 or not repo_check.stdout.strip():
        return False
    git_root = Path(repo_check.stdout.strip()).resolve(strict=False)
    return git_root in synced_roots


def sync_init_repos(
    args: argparse.Namespace,
    command_label: str,
    include_project: bool = True,
    include_chezmoi: bool = True,
    project_root: Path | None = None,
    chezmoi_home: Path | None = None,
    use_chezmoi: bool | None = None,
) -> tuple[_GitSyncResult, ...]:
    """Rebase/pull target project and chezmoi repositories before checking drift."""
    synced_roots = _synced_git_roots(args)
    attempted_roots: set[Path] = set()
    results: list[_GitSyncResult] = []

    if include_project and not agent_marker_present():
        effective_project_root = (
            Path.cwd() if project_root is None else project_root
        ).resolve(strict=False)
        if is_project_directory(effective_project_root) and not _is_root_already_synced(
            effective_project_root, synced_roots
        ):
            project_result = _rebase_pull_repo(
                effective_project_root,
                command_label=command_label,
            )
            results.append(project_result)
            if project_result.git_root is not None:
                resolved_root = project_result.git_root.resolve(strict=False)
                attempted_roots.add(resolved_root)
                if project_result.status in {"synced", "skipped"}:
                    synced_roots.add(resolved_root)

    chezmoi_enabled = (
        config_core.get_use_chezmoi() if use_chezmoi is None else use_chezmoi
    )
    if include_chezmoi and chezmoi_enabled and home_memory_deploy_allowed():
        effective_chezmoi_home = (
            config_core.CHEZMOI_HOME if chezmoi_home is None else chezmoi_home
        )
        chezmoi_git_root = effective_chezmoi_home.expanduser().parent.resolve(
            strict=False
        )
        if chezmoi_git_root not in attempted_roots and not _is_root_already_synced(
            chezmoi_git_root, synced_roots
        ):
            try:
                with chezmoi_deploy_lock(chezmoi_git_root, command_label):
                    chezmoi_result = _rebase_pull_repo(
                        chezmoi_git_root,
                        command_label=command_label,
                    )
            except LockTimeoutError as exc:
                chezmoi_result = _GitSyncResult(
                    status="failed",
                    git_root=chezmoi_git_root,
                    error=format_chezmoi_deploy_lock_timeout(command_label, exc),
                )
            results.append(chezmoi_result)
            if (
                chezmoi_result.status in {"synced", "skipped"}
                and chezmoi_result.git_root is not None
            ):
                synced_roots.add(chezmoi_result.git_root.resolve(strict=False))

    return tuple(results)


__all__ = [
    "HOME_MEMORY_DEPLOY_BYPASS_ENV",
    "emitted_home_bypass_reasons",
    "home_memory_deploy_allowed",
    "sync_init_repos",
]
