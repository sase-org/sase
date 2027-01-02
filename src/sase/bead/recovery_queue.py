"""The queue settings that an automatic epic recovery relaunches with.

A recovery runs ``sase bead work <epic>`` on its own. The capacity, weight, role
lines and urgency level of the first launch are in no bead, so they come from the
launch command saved with the turn that created the epic. Without that command, the
role lines and the level come from the epic's newest agent.
"""

from __future__ import annotations

import logging
import shlex
from pathlib import Path
from typing import TYPE_CHECKING

from sase.bead.work_queue_flags import (
    EpicQueueSettings,
    epic_queue_flags,
    planner_queue_settings,
    saved_epic_queue,
)
from sase.core.runner_slots.queue_roles import QUEUE_ROLES_KEY, launchable_queue_roles
from sase.core.runner_slots.urgency import URGENCY_LEVEL_KEY, launchable_urgency

if TYPE_CHECKING:
    from sase.bead.model import Issue

_logger = logging.getLogger(__name__)


def recovery_work_argv(project: str, epic_id: str) -> list[str]:
    """Return the command that relaunches *epic_id* as it was launched before."""
    settings = _recovery_queue(project, epic_id)
    flags = epic_queue_flags(
        settings.capacity, settings.weight, settings.queue_roles, settings.urgency
    )
    return ["sase", "bead", "work", epic_id, "--yes-to-all", *flags]


def recovery_work_command(project: str, epic_id: str) -> str:
    """Return :func:`recovery_work_argv` as a person types it."""
    return shlex.join(recovery_work_argv(project, epic_id))


def _recovery_queue(project: str, epic_id: str) -> EpicQueueSettings:
    """Find the settings of *epic_id*; a recovery goes on without them."""
    try:
        issue = _epic_issue(project, epic_id)
        saved = _creator_settings(project, issue)
        if saved is not None:
            return saved
        return _newest_agent_settings(project, epic_id, issue)
    except Exception as exc:  # noqa: BLE001 - the relaunch matters more.
        _logger.warning(
            "could not read the queue settings of epic %s in %s, so its recovery "
            "runs without them: %s",
            epic_id,
            project,
            exc,
        )
        return EpicQueueSettings()


def _epic_issue(project: str, epic_id: str) -> Issue:
    from sase.bead.store_locator import (
        canonical_beads_dir_for_project,
        open_bead_project_for_beads_dir,
    )

    beads_dir = canonical_beads_dir_for_project(project)
    if beads_dir is None:
        raise LookupError(f"project {project} has no readable bead store")
    with open_bead_project_for_beads_dir(beads_dir) as store:
        return store.show(epic_id)


def _creator_settings(project: str, issue: Issue) -> EpicQueueSettings | None:
    """Read the saved launch command of the turn that created *issue*."""
    from sase.agent.names import find_named_agent
    from sase.axe.agent_meta import read_live_agent_meta
    from sase.bead.epic_launch_handoff_io import read_epic_launch_argv
    from sase.core.created_epics import created_epic_ids_from_meta

    if not issue.created_by:
        return None
    try:
        creator = find_named_agent(issue.created_by, include_dead=True)
        if creator is None:
            return None
        created = created_epic_ids_from_meta(
            read_live_agent_meta(creator.artifacts_dir)
        )
        argv = read_epic_launch_argv(creator.artifacts_dir)
        if issue.id not in created or argv is None:
            return None
        # A turn that launched two epics kept only its last command.
        if len(created) > 1 and not _launches_plan(argv, issue.design):
            return None
        settings = saved_epic_queue(argv)
    except Exception as exc:  # noqa: BLE001 - the epic's agents may still know.
        _logger.warning(
            "could not read the saved launch command of epic %s: %s", issue.id, exc
        )
        return None
    return EpicQueueSettings(
        settings.capacity,
        settings.weight,
        # A role or a level can be gone from the config since then.
        launchable_queue_roles({QUEUE_ROLES_KEY: settings.queue_roles}, project),
        launchable_urgency({URGENCY_LEVEL_KEY: settings.urgency}),
    )


def _launches_plan(argv: list[str], design: str) -> bool:
    plan = argv[3] if len(argv) > 3 else ""
    return bool(plan and design) and Path(plan).name == Path(design).name


def _newest_agent_settings(
    project: str, epic_id: str, issue: Issue
) -> EpicQueueSettings:
    """Return the role lines and the level of the epic's newest agent."""
    from sase.agent.names import find_named_agents
    from sase.axe.agent_meta import read_live_agent_meta
    from sase.bead.epic_rearm import epic_slot_identity
    from sase.bead.store_locator import canonical_beads_dir_for_project
    from sase.bead.work import build_epic_work_plan_from_beads_dir

    beads_dir = canonical_beads_dir_for_project(project)
    if beads_dir is None:
        raise LookupError(f"project {project} has no readable bead store")
    plan = build_epic_work_plan_from_beads_dir(beads_dir, epic_id)
    names = (*plan.phase_bead_ids, plan.land_agent_name)
    directories = [
        agent.artifacts_dir
        for agent in find_named_agents(names, include_dead=True).values()
        if agent is not None
        and (identity := epic_slot_identity(read_live_agent_meta(agent.artifacts_dir)))
        and identity[0] == epic_id
    ]
    if not directories:
        raise LookupError("neither its launch command nor one of its agents was found")
    newest = max(directories, key=lambda path: Path(path).name)
    return planner_queue_settings(newest, project)


__all__ = ["recovery_work_argv", "recovery_work_command"]
