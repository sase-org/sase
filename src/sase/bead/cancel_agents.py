"""Stop the agents of beads that a person just canceled, and say what happened.

``sase bead close`` and the TUI call this once the close is saved, and share its
replies. They wait only a moment. Whatever is not done by then is left to the
``bead_cancel_checks`` job, which goes by the canceled bead alone.
"""

from __future__ import annotations

import logging
import time
from collections.abc import Collection, Iterable, Sequence
from dataclasses import replace
from pathlib import Path
from typing import TYPE_CHECKING

from sase.bead.changes.interrupt import person_is_acting
from sase.bead.changes.render import printable
from sase.bead.model import Issue, Resolution

if TYPE_CHECKING:
    from sase.agent.bead_stop.report import BeadAgent, BeadAgentsReport

#: How long a command waits for the agents to stop. A last look comes on top.
STOP_WAIT_SECONDS = 15.0

#: How long ago the cancel may have been when a command begins to stop agents.
_JUST_NOW_SECONDS = 30.0

_FINISHING = "it is already finishing"
_IN_BACKGROUND = "SASE finishes that in the background."
_MAX_NAMES = 4

_logger = logging.getLogger(__name__)


def beads_that_stop_agents(
    issues: Iterable[Issue], closed_ids: Collection[str], *, keep_agents: bool
) -> tuple[str, ...]:
    """Return the beads whose agents the close that was just made has to stop.

    *closed_ids* are the beads it closed. Empty unless a person canceled them
    and wants the agents to stop.
    """
    from sase.agent.bead_cancel import cancel_stops_agents

    canceled = [
        issue.id
        for issue in issues
        if issue.id in closed_ids and issue.resolution is Resolution.CANCELED
    ]
    if not canceled or keep_agents or not person_is_acting():
        return ()
    return tuple(canceled) if cancel_stops_agents() else ()


def stop_agents_of_canceled(
    project: str,
    bead_ids: Sequence[str],
    beads_dir: Path,
    *,
    name_snapshots: bool = True,
) -> list[str]:
    """Stop the agents of *bead_ids* and return what to tell the person.

    *project* is the project's directory name and *beads_dir* the store the
    cancel was written to. Without *name_snapshots* the reply only counts the
    agents whose work was saved. Never raises: the close itself is done.
    """
    from sase.agent.bead_stop import stop_bead_agents

    canceled_after = time.time() - _JUST_NOW_SECONDS
    deadline = time.monotonic() + STOP_WAIT_SECONDS
    try:
        report = stop_bead_agents(
            project, bead_ids, deadline=deadline, beads_dir=beads_dir
        )
        report = _with_stops_by_the_job(report, since=canceled_after)
    except Exception as exc:  # noqa: BLE001 - see the docstring.
        _logger.exception("Could not stop the agents of %s", ", ".join(bead_ids))
        return [f"Its agents could not be stopped yet: {exc}. {_IN_BACKGROUND}"]
    return _stop_reply(report, name_snapshots=name_snapshots)


def _with_stops_by_the_job(report: BeadAgentsReport, since: float) -> BeadAgentsReport:
    """Count the agents that ended since *since* as stopped by this call.

    The ``bead_cancel_checks`` job sees the same cancel, and can be quicker.
    """

    def ended_since(agent: BeadAgent) -> bool:
        try:
            return (Path(agent.key) / "done.json").stat().st_mtime >= since
        except OSError:
            return False

    by_the_job = (
        agent.key
        for agent in report.stopped
        if agent.key not in report.newly_stopped and ended_since(agent)
    )
    return replace(report, newly_stopped=(*report.newly_stopped, *by_the_job))


def _stop_reply(report: BeadAgentsReport, *, name_snapshots: bool = True) -> list[str]:
    """Return the sentences that say what one stop did and what it left."""
    stopped = [agent for agent in report.agents if agent.key in report.newly_stopped]
    first = []
    if stopped:
        first.append(f"Stopped {_counted(stopped)}.")
    first.extend(_left_to_finish(report.left_to_finish))
    lines = [" ".join(first)] if first else []
    lines.extend(_still_running(report))
    lines.extend(_left_alone(report.left_alone))
    lines.extend(
        f"{printable(agent.name)} runs on {_machine(agent.owner)} and stops "
        "after that machine syncs its beads."
        for agent in report.elsewhere
    )
    lines.extend(_epics(report))
    lines.extend(_saved_work(stopped, name_snapshots=name_snapshots))
    if report.gaps:
        lines.append(f"SASE could not check everything: {report.gaps[0]}.")
    if not lines:
        several = len(report.bead_ids) > 1
        lines.append(
            f"No agent was running on {'these beads' if several else 'this bead'}."
        )
    return lines


def cancel_preview(report: BeadAgentsReport | None, *, keep_agents: bool) -> str:
    """Return what canceling would do to the agents in *report*, in one line.

    ``None`` stands for a look that failed.
    """
    if report is None or report.gaps:
        return "SASE could not count the agents that work on this."
    running, finishing = report.still_running, report.left_to_finish
    if not running and not finishing:
        return "No agent is running on this."
    if keep_agents:
        return f"Keeps {_counted((*running, *finishing))} running."
    parts = []
    if running:
        parts.append(f"Stops {_counted(running)}.")
    if finishing:
        parts.append(f"{_listed(finishing)} may finish first.")
    return " ".join(parts)


def _left_to_finish(agents: Sequence[BeadAgent]) -> list[str]:
    """Say who may finish. Each has a reason, and most have the same one."""
    ordinary = [agent for agent in agents if agent.reason in (None, _FINISHING)]
    sentences = []
    if ordinary:
        was, it = ("were", "they") if len(_names(ordinary)) > 1 else ("was", "it")
        sentences.append(
            f"{_listed(ordinary)} {was} already finishing, "
            f"so {it} {was} left to finish."
        )
    sentences.extend(
        f"{printable(agent.name)} was left to finish: {agent.reason}."
        for agent in agents
        if agent not in ordinary
    )
    return sentences


def _still_running(report: BeadAgentsReport) -> list[str]:
    stubborn = [agent for agent in report.still_running if agent.survivor_pids]
    others = [agent for agent in report.still_running if not agent.survivor_pids]
    lines = []
    if others:
        verb = "are" if len(_names(others)) > 1 else "is"
        lines.append(f"{_listed(others)} {verb} still stopping. {_IN_BACKGROUND}")
    lines.extend(
        f"{printable(agent.name)} has not stopped yet "
        f"(PID {', '.join(map(str, agent.survivor_pids))}). SASE keeps trying."
        for agent in stubborn
    )
    return lines


def _left_alone(agents: Iterable[BeadAgent]) -> list[str]:
    by_reason: dict[str, list[BeadAgent]] = {}
    for agent in agents:
        if agent.state != "ended":
            by_reason.setdefault(agent.reason or "unknown", []).append(agent)
    return [
        f"{_listed(found)} {'were' if len(_names(found)) > 1 else 'was'} "
        f"left alone: {reason}."
        for reason, found in by_reason.items()
    ]


def _epics(report: BeadAgentsReport) -> list[str]:
    lines = []
    if report.closed_beads:
        lines.append(
            f"Also closed {', '.join(report.closed_beads)}, created after the cancel."
        )
    waiting = [bead.bead_id for bead in report.late_beads]
    if waiting:
        lines.append(
            f"{', '.join(waiting)} came after the cancel and will be closed as well."
        )
    return lines


def _saved_work(agents: Sequence[BeadAgent], *, name_snapshots: bool) -> list[str]:
    saved = [agent for agent in agents if agent.saved]
    lines = []
    if saved and name_snapshots:
        lines.append(f"Saved the unfinished work of {_counted(saved)}:")
        lines.extend(
            f"  {printable(agent.name)}: {repo.ref}"
            for agent in saved
            for repo in agent.saved
        )
    elif saved:
        lines.append(f"Saved the unfinished work of {_counted(saved)}.")
    for agent in agents:
        if agent.save_errors:
            kept = (
                f" Workspace #{agent.retained_workspace} is kept."
                if agent.retained_workspace is not None
                else ""
            )
            lines.append(
                f"Some work of {printable(agent.name)} could not be saved: "
                f"{agent.save_errors[0]}.{kept}"
            )
    return lines


def _counted(agents: Sequence[BeadAgent]) -> str:
    """Name a single agent, and count several."""
    names = _names(agents)
    return names[0] if len(names) == 1 else f"{len(names)} agents"


def _listed(agents: Sequence[BeadAgent]) -> str:
    names = _names(agents)
    if len(names) > _MAX_NAMES:
        return f"{len(names)} agents"
    *others, last = names
    return f"{', '.join(others)} and {last}" if others else last


def _names(agents: Iterable[BeadAgent]) -> list[str]:
    """Return one name per agent, however many of its turns are listed.

    An agent with one listed turn goes by that turn's name, which says more.
    """
    from sase.core.agent_identity_facade import parse_agent_session_name

    turns: dict[str, list[str]] = {}
    for agent in agents:
        try:
            session = parse_agent_session_name(agent.name).agent_session_name
        except ValueError:
            session = agent.name
        turns.setdefault(session, []).append(agent.name)
    return [
        printable(names[0] if len(names) == 1 else session)
        for session, names in turns.items()
    ]


def _machine(owner: str) -> str:
    """Return the machine in an owner such as ``person.machine``."""
    return printable(owner.rpartition(".")[2])


__all__ = [
    "STOP_WAIT_SECONDS",
    "beads_that_stop_agents",
    "cancel_preview",
    "stop_agents_of_canceled",
]
