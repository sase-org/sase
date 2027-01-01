"""Shared result and error types for standalone task-bead launches.

This private module owns the names needed by more than one ``cli_work_task``
split module. They are public so that the split modules can import them without
a ``_``-prefixed cross-module import.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

from sase.bead.launch_refusal import LaunchRefusal

type TaskLaunchState = Literal[
    "already_running",
    "already_true",
    "declined",
    "dry_run",
    "in_review",
    "launched",
]


@dataclass(frozen=True)
class TaskWorkResult:
    """Outcome of one standalone task-bead work request."""

    task_id: str
    agent_name: str
    launch_state: TaskLaunchState
    workspace_num: int | None = None

    @property
    def launched(self) -> bool:
        return self.launch_state == "launched"


class TaskBeadWorkError(RuntimeError):
    """A recoverable standalone task-bead launch failure.

    ``refusal`` is set only where the launcher knows that it started no agent.
    Without it, an agent may be running.
    """

    def __init__(self, message: str, *, refusal: LaunchRefusal | None = None) -> None:
        super().__init__(message)
        self.refusal = refusal


def not_started(reason: str) -> LaunchRefusal:
    """Return the refusal of a launch that this machine could not start now."""
    return LaunchRefusal("environment", reason)


__all__ = [
    "TaskBeadWorkError",
    "TaskLaunchState",
    "TaskWorkResult",
    "not_started",
]
