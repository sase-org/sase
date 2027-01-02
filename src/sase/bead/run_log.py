"""The agents and the cause of one run, for ``sase bead show`` and ``read``."""

from __future__ import annotations

import logging
from dataclasses import replace
from pathlib import Path
from typing import TYPE_CHECKING, Any

from sase.bead.followers import BeadFollowerView
from sase.bead.model import Issue
from sase.bead.run_presentation import log_agent_name

if TYPE_CHECKING:
    from sase.bead._cli_show_batch_shared import ShowEntry

_logger = logging.getLogger(__name__)


def with_run_log(entry: ShowEntry, local_beads_dir: Path | None) -> ShowEntry:
    """Add what the log of its standing task says about a run.

    Its agents take the place of its followers, which nobody launched to follow
    it. Only a reviewed run can have real followers, so they keep their section.
    """
    works_on = entry.detail.works_on if entry.detail is not None else None
    task = works_on.issue if works_on is not None else None
    origin = entry.origin
    beads_dir = local_beads_dir if origin is None else origin.beads_dir
    if task is None or task.task_type != "standing" or beads_dir is None:
        return entry
    try:
        key, name = (
            _project_of(entry.issue)
            if origin is None
            else (origin.project_key, origin.project_label)
        )
        run = _run_log(key, name, beads_dir, task, entry.issue.id)
    except Exception as exc:  # noqa: BLE001 - the bead itself still shows.
        _logger.warning("Could not list who worked on %s: %s", entry.issue.id, exc)
        return entry
    if run is None:
        return entry
    followers = entry.followers
    if entry.issue.task_type == "run":
        followers = None
    elif followers is not None:
        run = {**run, "agents": _without(run["agents"], followers)}
    return replace(entry, run_log=run, followers=followers)


def _run_log(
    project: str, project_name: str, beads_dir: Path, task: Issue, run_id: str
) -> dict[str, Any] | None:
    from sase.axe.standing_log import StandingSource, run_entry, source_of_task

    try:
        source = source_of_task(project, project_name, beads_dir, task)
    except (OSError, ValueError):
        # Without the job, only the agents that still work are missing.
        source = StandingSource(beads_dir, project, project_name, task)
    return run_entry(source, run_id)


def _project_of(run: Issue) -> tuple[str, str]:
    """Return the key and the name of the project that *run* belongs to."""
    from sase.bead.operation_context import resolve_operation_context_for_targets

    try:
        # The home directory belongs to no project, so the ID alone picks it.
        context = resolve_operation_context_for_targets([run.id], cwd=Path.home())
    except (KeyError, OSError, RuntimeError, ValueError):
        return "", ""
    return context.project_key or "", context.project_label or ""


def _without(
    agents: list[dict[str, Any]], followers: BeadFollowerView
) -> list[dict[str, Any]]:
    names = {follower.name for follower in followers.followers}
    return [agent for agent in agents if log_agent_name(agent) not in names]


__all__ = ["with_run_log"]
