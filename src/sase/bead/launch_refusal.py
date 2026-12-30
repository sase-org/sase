"""The record that a task launch ended before any agent could start.

``sase bead work`` runs as a proc, and its exit code cannot say whether an
agent started. When the launcher knows that none did, it writes the kind of
refusal and a safe one-line reason beside that proc. A missing record means
"unknown", never "nothing started".

The reason is a fixed diagnostic message. Exception text can quote task
content, commands, links and paths, so it stays in the proc's local log.
"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal, cast

if TYPE_CHECKING:
    from sase.procs.models import Proc

type LaunchRefusalKind = Literal["recipe", "environment", "blocked"]

_KINDS: tuple[LaunchRefusalKind, ...] = ("recipe", "environment", "blocked")
_FILENAME = "launch-refusal.json"
_REASON_MAX = 300
_COMMAND_PREFIX = ("sase", "bead", "work")
_CONTROL_RUN = re.compile(r"[\s\x00-\x1f\x7f-\x9f\u2028\u2029]+")


@dataclass(frozen=True)
class LaunchRefusal:
    """Why a launch started no agent.

    ``recipe``: the task's ``sase`` block fails the same way every time.
    ``environment``: this machine or store could not launch it now.
    ``blocked``: the task waits on another bead.
    """

    kind: LaunchRefusalKind
    reason: str


def record_launch_refusal(
    refusal: LaunchRefusal | None,
    *,
    project: str | None,
    bead_id: str,
) -> None:
    """Record *refusal* beside the proc that runs this process, if it is ours.

    Never raises, and writes nothing when anything is uncertain: the caller's
    output and exit code stay as they are.
    """
    if refusal is None:
        return
    try:
        proc_id = os.environ.get("SASE_PROC_ID", "").strip()
        reason = _clean_reason(refusal.reason)
        if not proc_id or not reason:
            return
        if not project:
            from sase.bead.project_name import infer_project_name_from_cwd

            # A local bead hit names no project, so the checkout vouches.
            project = infer_project_name_from_cwd()
        if not project:
            return
        if not _runs_as_proc(proc_id, project=project, bead_id=bead_id):
            return
        from sase.procs.runtime import write_json_atomic

        write_json_atomic(
            _record_path(proc_id),
            {
                "project": project,
                "bead_id": bead_id,
                "proc_id": proc_id,
                "kind": refusal.kind,
                "reason": reason,
            },
        )
    except Exception:  # noqa: BLE001 - no record already means "unknown".
        return


def read_launch_refusal(
    project: str, bead_id: str, proc_id: str
) -> LaunchRefusal | None:
    """Return why the exact proc started no agent, or ``None`` when unknown."""
    from sase.procs import get_proc
    from sase.procs.runtime import read_json_object

    try:
        proc = get_proc(proc_id)
        if (
            proc is None
            or proc.proc_id != proc_id
            or not _is_single_launch(proc, project=project, bead_id=bead_id)
            or proc.status != "error"
            or not proc.exit_code
        ):
            return None
        return _parse_record(
            read_json_object(_record_path(proc_id)),
            project=project,
            bead_id=bead_id,
            proc_id=proc_id,
        )
    except Exception:  # noqa: BLE001 - unreadable evidence proves nothing.
        return None


def _parse_record(
    payload: dict[str, Any], *, project: str, bead_id: str, proc_id: str
) -> LaunchRefusal | None:
    if (
        payload.get("project") != project
        or payload.get("bead_id") != bead_id
        or payload.get("proc_id") != proc_id
    ):
        return None
    kind, reason = payload.get("kind"), payload.get("reason")
    if kind not in _KINDS or not isinstance(reason, str):
        return None
    clean = _clean_reason(reason)
    if not clean:
        return None
    return LaunchRefusal(kind=cast("LaunchRefusalKind", kind), reason=clean)


def _runs_as_proc(proc_id: str, *, project: str, bead_id: str) -> bool:
    """Return whether this very process is the active launch *proc_id*.

    A child process inherits ``SASE_PROC_ID``. The supervisor records its
    direct command's PID as ``pgid``, so only that process matches.
    """
    from sase.procs import ACTIVE_PROC_STATUSES, get_proc

    proc = get_proc(proc_id)
    return (
        proc is not None
        and proc.proc_id == proc_id
        and proc.status in ACTIVE_PROC_STATUSES
        and proc.pgid == os.getpid()
        and _is_single_launch(proc, project=project, bead_id=bead_id)
    )


def _is_single_launch(proc: Proc, *, project: str, bead_id: str) -> bool:
    """Return whether *proc* launches exactly this bead, for real."""
    from sase.bead.task_launch import is_task_launch_proc

    if not is_task_launch_proc(proc, project=project, bead_id=bead_id):
        return False
    command = list(proc.command)
    if tuple(command[:3]) != _COMMAND_PREFIX:
        return False
    options = command[4:]
    if options and options[0] in ("--yes", "--yes-to-all"):
        options = options[1:]
    # Feedback is free text, so it is skipped by position and never searched.
    return not options or (len(options) == 2 and options[0] == "--launch-feedback")


def _record_path(proc_id: str) -> Path:
    from sase.procs.runtime import proc_runtime_dir

    return proc_runtime_dir(proc_id) / _FILENAME


def _clean_reason(reason: str) -> str:
    line = _CONTROL_RUN.sub(" ", reason).strip()
    return line if len(line) <= _REASON_MAX else f"{line[: _REASON_MAX - 1].rstrip()}…"


__all__ = [
    "LaunchRefusal",
    "LaunchRefusalKind",
    "read_launch_refusal",
    "record_launch_refusal",
]
