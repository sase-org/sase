"""Interrupt the monitor a bead's agent is waiting on, for ``sase bead note -i``.

Only a person interrupts, and only the monitor of the agent assigned to the
bead. The CLI and the TUI share these replies.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from sase.bead.changes.origin import resolve_bead_event_origin
from sase.bead.changes.outlook import monitor_age
from sase.bead.changes.render import printable

if TYPE_CHECKING:
    from sase.bead.changes.outlook import PersonChangeWatch
    from sase.bead.model import BeadNote, Issue
    from sase.monitor.interrupt import InterruptResult
    from sase.monitor.models import MonitorRecord

_logger = logging.getLogger(__name__)

_MAX_COMMAND_CHARS = 60


@dataclass(frozen=True, slots=True)
class _InterruptReply:
    """What to tell the person who asked for the interrupt."""

    lines: tuple[str, ...]
    ok: bool = True
    """Whether the request was handled. A monitor left running on purpose is."""

    left_alone: bool = False
    """Whether nothing was stopped, so the note is like any other one."""


@dataclass(frozen=True, slots=True)
class InterruptChoice:
    """A monitor a dialog offers to stop."""

    monitor_id: str
    text: str
    """The wording of the offer, such as ``Stop `just check` now``."""

    command: str = ""
    """The command as *text* names it, which a narrow dialog may shorten."""

    agent: str = ""
    """The agent that waits on the monitor and would start again."""


def person_is_acting() -> bool:
    """Return whether a bead change made now would come from a person."""
    return resolve_bead_event_origin() in {"human", "bridge"}


def interrupt_offer(watch: PersonChangeWatch | None, issue: Issue) -> str | None:
    """Return the line that offers ``-i``, or ``None`` when it would do nothing.

    *watch* covers the note that was just saved on *issue*.
    """
    if _monitor_to_offer(_published(watch, issue)) is None:
        return None
    return "To stop the monitor now, add -i to a note."


def interrupt_choice(issue: Issue) -> InterruptChoice | None:
    """Return the dialog's form of ``-i``, or ``None`` when it would do nothing."""
    monitor = _monitor_to_offer(issue)
    if monitor is None:
        return None
    name = _command_name(monitor)
    # A staged command has not started, so it has no age yet.
    age = monitor_age(monitor) if monitor.monitor_state == "running" else ""
    text = f"Stop `{name}` now ({age})" if age else f"Stop `{name}` now"
    return InterruptChoice(
        monitor.monitor_id, text, name, printable(_assigned_agent(issue))
    )


def interrupt_for_note(
    watch: PersonChangeWatch | None,
    issue: Issue,
    note: BeadNote,
    *,
    expected_monitor_id: str | None = None,
) -> _InterruptReply:
    """Stop the assigned agent's monitor and restart the agent with *note*.

    *expected_monitor_id* is the monitor the person chose to stop. When the
    agent no longer waits on that one, nothing is stopped.

    Call this after the note, which *watch* covers, is saved and published.
    Blocks until the monitor has said how it ended, which takes seconds when the
    command resists.
    """
    from sase.monitor.interrupt import interrupt_monitor
    from sase.monitor_interrupt import MonitorInterrupt

    issue = _published(watch, issue)
    try:
        monitor = _assigned_monitor(issue)
        if expected_monitor_id is not None and (
            monitor is None or monitor.monitor_id != expected_monitor_id
        ):
            return _InterruptReply((_chosen_monitor_is_gone(monitor),), left_alone=True)
        if monitor is None:
            return _InterruptReply((_nothing_to_stop(issue),), left_alone=True)
        name = _command_name(monitor)
        if _launches_an_epic(monitor):
            return _InterruptReply(
                (
                    f"Its agent is waiting for SASE to launch an epic ({monitor.label}).",
                    "That was not stopped, because it would leave the epic half "
                    "launched.",
                ),
                left_alone=True,
            )
        result = interrupt_monitor(
            monitor,
            MonitorInterrupt(
                monitor_id=monitor.monitor_id,
                bead_id=issue.id,
                note_event_id=note.id,
                actor=note.author,
                origin=resolve_bead_event_origin(),
                noted_at=note.timestamp,
            ),
        )
    except Exception as exc:  # noqa: BLE001 - the note itself was saved.
        _logger.exception("Could not interrupt the monitor on %s", issue.id)
        return _InterruptReply((f"Could not stop its monitor: {exc}",), ok=False)
    return _reply(name, result)


def _published(watch: PersonChangeWatch | None, issue: Issue) -> Issue:
    """Return *issue* with the assignee publishing the note may have brought in."""
    if watch is None:
        return issue
    try:
        return watch.published(issue.id)
    except Exception as exc:  # noqa: BLE001 - the copy at hand is usually right.
        _logger.warning("Could not reread %s after its note: %s", issue.id, exc)
        return issue


def _monitor_to_offer(issue: Issue) -> MonitorRecord | None:
    """Return the monitor a person's note on *issue* could stop, if there is one."""
    try:
        if not person_is_acting():
            return None
        monitor = _assigned_monitor(issue)
        return None if monitor is None or _launches_an_epic(monitor) else monitor
    except Exception as exc:  # noqa: BLE001 - a note never needs the offer.
        _logger.warning("Could not look for a monitor on %s: %s", issue.id, exc)
        return None


def _command_name(monitor: MonitorRecord) -> str:
    """Return a short name for the monitored command."""
    from sase.terminal_text import strip_terminal_controls

    command = " ".join(strip_terminal_controls(monitor.command).split())
    if command and len(command) <= _MAX_COMMAND_CHARS:
        return command
    return " ".join(strip_terminal_controls(monitor.label).split()) or "the command"


def _reply(name: str, result: InterruptResult) -> _InterruptReply:
    from sase.turns.prompt import format_shell_duration

    match result.status:
        case "refused":
            return _InterruptReply(
                (f"{name} was not stopped: {result.error}.",),
                ok=False,
                left_alone=True,
            )
        case "unconfirmed":
            return _InterruptReply(
                (
                    f"Could not confirm that {name} stopped: {result.error}.",
                    "Its workspace stays claimed and no agent was started.",
                ),
                ok=False,
            )
        case "skipped":
            return _InterruptReply(
                (
                    f"{name} has not started yet, so it will be skipped.",
                    "The agent will start again with your note.",
                )
            )
        case "finished":
            ended = f"{name} finished before it could be stopped."
        case "stopped":
            after = (
                f" after {format_shell_duration(result.elapsed_seconds)}"
                if result.elapsed_seconds is not None
                else ""
            )
            ended = f"Stopped {name}{after}."
    if result.agent_started:
        return _InterruptReply((ended, "The agent is starting again with your note."))
    if result.agent_started is None:
        return _InterruptReply(
            (ended, "The agent will start again with your note in a moment.")
        )
    if result.error:
        return _InterruptReply(
            (ended, f"The agent could not be started again: {result.error}"), ok=False
        )
    return _InterruptReply((ended, "The agent will see your note if it runs again."))


def _chosen_monitor_is_gone(current: MonitorRecord | None) -> str:
    if current is None:
        return (
            "Its agent is no longer waiting on the monitor you chose, "
            "so nothing was stopped."
        )
    return (
        f"Its agent is now waiting on {_command_name(current)}, not the monitor "
        "you chose, so nothing was stopped."
    )


def _nothing_to_stop(issue: Issue) -> str:
    from sase.bead.changes.session import local_identity
    from sase.core.agent_identity_facade import foreign_agent_owner_root

    assignee = issue.assignee.strip()
    if not assignee:
        return "No agent is assigned to this bead, so there was nothing to stop."
    if foreign_agent_owner_root(assignee, local_identity()) is not None:
        return "To stop a monitor on another machine, run this there."
    return "Its agent is not waiting on a monitor here, so there was nothing to stop."


def _assigned_agent(issue: Issue) -> str:
    """Return the name of the agent assigned to *issue*, or an empty string."""
    from sase.bead.changes.session import change_session_id, change_session_name

    assignee = issue.assignee.strip()
    return change_session_name(change_session_id(assignee)) if assignee else ""


def _assigned_monitor(issue: Issue) -> MonitorRecord | None:
    """Return the unfinished monitor of the agent assigned to *issue*."""
    from sase.assigned_bead import resolve_assigned_bead_id
    from sase.monitor.store import lane_monitor_records, read_monitor_marker

    lane = _assigned_agent(issue)
    if not lane:
        return None
    found = []
    for row in lane_monitor_records(None, lane):
        if resolve_assigned_bead_id(env={}, artifacts_dir=row.artifact_dir) != issue.id:
            continue
        monitor = read_monitor_marker(row.project_name, row.artifact_dir)
        if monitor is not None and _is_waited_on(monitor):
            found.append(monitor)
    return max(found, key=lambda monitor: monitor.timestamp, default=None)


def _is_waited_on(monitor: MonitorRecord) -> bool:
    if monitor.monitor_state == "staged":
        # A held stage was refused by the host, so nothing is going to start it.
        return not _meta(monitor).get("monitor_stage_held")
    return monitor.monitor_state == "running" and not monitor.is_terminal


def _launches_an_epic(monitor: MonitorRecord) -> bool:
    from sase.bead.epic_launch import is_epic_launch_execution

    return is_epic_launch_execution(_meta(monitor).get("monitor_execution_argv"))


def _meta(monitor: MonitorRecord) -> dict[str, Any]:
    from sase.monitor.marker_files import read_monitor_meta

    return read_monitor_meta(monitor.artifacts_dir, monitor.monitor_id)


__all__ = [
    "InterruptChoice",
    "interrupt_choice",
    "interrupt_for_note",
    "interrupt_offer",
    "person_is_acting",
]
