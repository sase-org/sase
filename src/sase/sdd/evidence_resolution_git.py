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


__all__ = ["EvidenceGitRunner"]
