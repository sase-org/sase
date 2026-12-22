"""Deadline-aware git runner contract for artifact evidence resolution."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
import subprocess
from typing import Protocol


class EvidenceGitRunner(Protocol):
    """Git runner that applies a shared batch deadline to local and network work."""

    def __call__(
        self,
        cwd: Path,
        args: list[str],
        *,
        network: bool = False,
        op: str = "agents_sync.git",
        remaining_timeout: Callable[[], float | None] | None = None,
    ) -> subprocess.CompletedProcess[str]: ...


class UncertainGitProbe(RuntimeError):
    """A git probe that was refused for budget or timed out, not a negative answer."""


def _is_budget_exhausted(result: subprocess.CompletedProcess[str]) -> bool:
    """True when git refused to run because the shared batch budget is spent."""
    if result.returncode != 128:
        return False
    stderr = str(result.stderr or "").lower()
    return "budget exhausted" in stderr


def run_checked_git(
    git_runner: EvidenceGitRunner,
    cwd: Path,
    args: list[str],
    *,
    network: bool = False,
    op: str = "agents_sync.git",
    remaining_timeout: Callable[[], float | None] | None = None,
) -> subprocess.CompletedProcess[str]:
    """Run one git probe, separating real negatives from refused or timed-out calls.

    A real negative (a ref or path that is simply not there) returns normally
    with a nonzero exit. A refused call (exit 128 with a budget-exhausted
    message) or a raised timeout means the repo could not be checked, so raise
    :class:`UncertainGitProbe` instead.
    """
    from sase.sdd._git_config import SddGitCommandTimeout

    try:
        result = git_runner(
            cwd,
            args,
            network=network,
            op=op,
            remaining_timeout=remaining_timeout,
        )
    except SddGitCommandTimeout as exc:
        raise UncertainGitProbe(str(exc)) from exc
    if _is_budget_exhausted(result):
        raise UncertainGitProbe(result.stderr or "budget exhausted")
    return result


__all__ = ["EvidenceGitRunner", "UncertainGitProbe", "run_checked_git"]
