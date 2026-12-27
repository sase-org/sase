"""Stop requests for agents that SASE stops without a person's kill.

SASE takes an agent for stopped only when a request was saved in its artifacts
directory. An agent that got a signal and has no request counts as cut off, and
is brought back after a restart. So whoever stops an agent on purpose saves the
request before the first signal, even if the agent may have exited already.

A person's kill does that in :func:`sase.agent.user_kill.request_user_kill`.
This module covers the rest: launches that are undone, and review agents, which
are stopped by the PID in a Patch's suffix. A request that is already there is
kept, because it says more.

``tests/test_stop_senders.py`` lists every place that sends a signal.
"""

from __future__ import annotations

import logging
import os
import re
import signal
from pathlib import Path

from sase.agent._user_kill_intent import (
    ensure_user_kill_intent,
    user_kill_intent_path,
    user_kill_intent_source,
)
from sase.agent.launch_types import AgentLaunchResult
from sase.agent.runner_start import undo_runner_start

log = logging.getLogger(__name__)

#: ``source`` of a request that undoes a launch.
_LAUNCH_ROLLBACK_SOURCE = "launch_rollback"
#: ``source`` of a request that stops a mentor, CRS, or hook agent.
_REVIEW_AGENT_SOURCE = "review_agent"

#: ``<agent>-<PID>-<timestamp>``, as Patch suffixes name a running agent.
_REVIEW_SUFFIX_RE = re.compile(r"^(?P<agent>.+)-\d+-(?P<ts>\d{6}_\d{6})$")
_MENTOR_PREFIX = "mentor_"
_REVIEW_WORKFLOW_DIRS = {
    "crs": "crs",
    "fix_hook": "fix-hook",
    "summarize_hook": "summarize-hook",
}


def record_launch_rollback(artifacts_dir: str | None, *, pid: int, reason: str) -> bool:
    """Save that the agent *pid* is stopped because its launch is undone.

    Call this before the signal. Returns whether the request was saved. An
    undone launch must not keep running, so callers signal either way.
    """
    if not artifacts_dir:
        log.warning("Undoing the launch of pid %s, which has no artifacts", pid)
        return False
    undo_runner_start(artifacts_dir)
    saved = ensure_user_kill_intent(
        artifacts_dir, pid=pid, source=_LAUNCH_ROLLBACK_SOURCE, reason=reason
    )
    return saved is not None


def forget_launch_rollback(artifacts_dir: str) -> None:
    """Drop an undone launch's request before the same launch is tried again.

    A launch that lost its workspace claim is repeated with the same artifacts
    directory. The request was meant for the earlier process, which is gone.
    Raises ``OSError`` if the request cannot be removed.
    """
    if has_launch_rollback(artifacts_dir):
        user_kill_intent_path(artifacts_dir).unlink(missing_ok=True)


def has_launch_rollback(artifacts_dir: str | Path) -> bool:
    """Return whether the launch into *artifacts_dir* was undone."""
    return user_kill_intent_source(artifacts_dir) == _LAUNCH_ROLLBACK_SOURCE


def launch_result_artifacts_dir(result: AgentLaunchResult) -> str | None:
    """Return where the launched agent keeps its records, if that is known."""
    if result.artifacts_dir:
        return result.artifacts_dir
    if not result.project_name or not result.timestamp:
        return None
    from sase.artifacts import launch_artifacts_dir

    return launch_artifacts_dir(result.project_name, result.timestamp)


def record_review_agent_stop(
    project_file: str, suffix: str, *, pid: int, reason: str
) -> bool:
    """Save that the review agent named by a Patch *suffix* is stopped.

    Returns whether the request was saved. Never raises, because the stop goes
    ahead either way.
    """
    try:
        directory = _review_artifacts_dir(project_file, suffix)
        if directory is None:
            log.warning("Stopping review agent %r, whose records are unknown", suffix)
            return False
        saved = ensure_user_kill_intent(
            directory,
            pid=pid,
            source=_REVIEW_AGENT_SOURCE,
            reason=reason,
        )
        return saved is not None
    except Exception:  # noqa: BLE001 - a missing record must not block the stop.
        log.warning("Could not record the stop of %r", suffix, exc_info=True)
        return False


def stop_review_agent(project_file: str, suffix: str, pid: int, *, reason: str) -> bool:
    """Record the stop of a mentor, CRS, or hook agent, then signal its group.

    Returns whether the signal was sent.
    """
    record_review_agent_stop(project_file, suffix, pid=pid, reason=reason)
    try:
        os.killpg(pid, signal.SIGTERM)
    except (ProcessLookupError, PermissionError):
        return False
    return True


def _review_artifacts_dir(project_file: str, suffix: str) -> Path | None:
    """Return the directory that the runner behind *suffix* creates for itself."""
    from sase.artifacts import convert_timestamp_to_artifacts_format
    from sase.core.agent_artifact_paths import canonical_agent_artifact_path

    match = _REVIEW_SUFFIX_RE.match(suffix)
    if match is None:
        return None
    agent = match["agent"]
    if agent.startswith(_MENTOR_PREFIX):
        workflow_dir = f"mentor-{agent.removeprefix(_MENTOR_PREFIX)}"
    elif agent in _REVIEW_WORKFLOW_DIRS:
        workflow_dir = _REVIEW_WORKFLOW_DIRS[agent]
    else:
        return None
    path = Path(project_file)
    # The CRS runner names its project after the file, the others after the
    # directory.
    project = path.stem if agent == "crs" else path.parent.name
    return canonical_agent_artifact_path(
        project, workflow_dir, convert_timestamp_to_artifacts_format(match["ts"])
    )


__all__ = [
    "forget_launch_rollback",
    "has_launch_rollback",
    "launch_result_artifacts_dir",
    "record_launch_rollback",
    "record_review_agent_stop",
    "stop_review_agent",
]
