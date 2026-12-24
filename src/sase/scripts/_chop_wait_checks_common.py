"""Shared wait_checks chop types and constants.

Public dataclasses and constants needed by more than one wait_checks
implementation module, so the shared home must be an already-private module
with public names.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

#: Notification sender stamped on every wait_checks row.
WAIT_CHECKS_SENDER = "wait_checks"


@dataclass(frozen=True)
class WaitingMarker:
    project_name: str
    ready_path: Path
    waiting_path: Path


@dataclass(frozen=True)
class TerminalBlocker:
    dependency: str
    artifact_dir: str
    outcome: str
    blocker_name: str | None = None


@dataclass(frozen=True)
class StrandedBeadWaiter:
    """One waiter currently blocked on an unclosed bead."""

    name: str
    artifact_dir: str


__all__ = [
    "StrandedBeadWaiter",
    "TerminalBlocker",
    "WAIT_CHECKS_SENDER",
    "WaitingMarker",
]
