"""The one summary that the user gets once a restart is dealt with.

It says who is back, who needs the user and why, and what to type. A summary is
posted once for each host and restart. One that the user already dismissed still
counts, so it is safe to try again after a crash.
"""

from __future__ import annotations

import logging
import shlex
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any
from uuid import uuid4

from sase.reboot.records import read_turn_records
from sase.reboot.state import Turn
from sase.reboot.status import diagnostic, pause_warnings, resume_command

_log = logging.getLogger(__name__)

_SENDER = "reboot_recovery"
_ICON = "⏻"
_COLOR_INFO = "#3B82F6"
_COLOR_ALERT = "#D14343"

_NEEDS_USER = frozenset({"held", "needs_you"})


@dataclass(frozen=True, slots=True)
class _Agent:
    """One agent in a restart record, and the turn behind it."""

    turn: Turn
    row: Mapping[str, Any]
    monitor_id: str | None = None
    """Set if this is a watched command and not an agent's own turn."""
    follow_up: str | None = None
    """The agent that took over from the command, if one did."""

    @classmethod
    def of(cls, turn: Turn, row: Mapping[str, Any]) -> _Agent:
        records = read_turn_records(turn.turn_dir)
        if not records.is_command:
            if row.get("hold") and not row.get("name"):
                row = {**row, "name": records.text("name")}
            return cls(turn, row)
        return cls(
            turn,
            row,
            monitor_id=records.text("monitor_id"),
            follow_up=records.text("monitor_followup_agent"),
        )

    @property
    def name(self) -> str:
        from sase.core.agent_identity_facade import present_agent_name

        name = self.row.get("name")
        return present_agent_name(name) if name else Path(self.turn.turn_dir).name

    @property
    def needs_user(self) -> bool:
        return self.row["state"] in _NEEDS_USER

    @property
    def is_back(self) -> bool:
        return self.row["state"] == "back"

    @property
    def stays_stopped(self) -> bool:
        return self.row["state"] == "left_alone" and self.row["after"] == "stay_stopped"

    @property
    def is_legacy(self) -> bool:
        """Whether only a relaunch of its epic can bring it back by itself."""
        return self.row["state"] == "needs_you" and self.reason == "no_saved_start"

    @property
    def reason(self) -> str:
        return str(self.row["reason"])


def is_worth_a_notice(record: Mapping[str, Any]) -> bool:
    """Return whether the restart changed anything that the user has to know."""
    return any(
        row["state"] in {"back", *_NEEDS_USER} or row["reason"] == "recovery_off"
        for row in record["agents"].values()
    )


def post_restart_notice(record: Mapping[str, Any], turns: Mapping[str, Turn]) -> bool:
    """Post the summary of *record*, unless it was posted before.

    Returns whether it was posted now. Raises whatever the store raises.
    """
    from sase.core.time import get_timezone
    from sase.notifications.models import Notification, normalize_notification_tags
    from sase.notifications.store import load_notifications, upsert_notification

    key = f"restart:{record['host']}:{record['restart_id']}"
    if any(
        row.sender == _SENDER and row.dedup_key == key
        for row in load_notifications(include_dismissed=True)
    ):
        return False
    agents = [_Agent.of(turns[turn], row) for turn, row in record["agents"].items()]
    needs_user = any(agent.needs_user for agent in agents)
    notes = _lines(record, sorted(agents, key=lambda agent: agent.name))
    timestamp = datetime.now(get_timezone()).isoformat()
    upsert_notification(
        Notification(
            id=str(uuid4()),
            timestamp=timestamp,
            sender=_SENDER,
            icon=_ICON,
            color=_COLOR_ALERT if needs_user else _COLOR_INFO,
            notes=notes,
            tags=normalize_notification_tags(
                ["reboot", *(["needs-you"] if needs_user else [])]
            ),
            dedup_key=key,
        ),
        # Only another process that got here at the same moment can cause this.
        plus_one_note=notes[0],
        plus_one_timestamp=timestamp,
    )
    return True


def _lines(record: Mapping[str, Any], agents: list[_Agent]) -> list[str]:
    returned = [agent for agent in agents if agent.is_back]
    back = [agent.name for agent in returned if agent.monitor_id is None]
    taken_over = [
        f"{agent.name} to {agent.follow_up or 'its follow-up agent'}"
        for agent in returned
        if agent.monitor_id is not None
    ]
    needy = [agent for agent in agents if agent.needs_user]
    lines = [_headline(record, len(returned), len(needy))]
    if record["repeated"]:
        lines.append(
            "It restarted again right after a recovery, so SASE started nothing "
            "by itself"
        )
    if back:
        lines.append(f"Back in their place: {', '.join(back)}")
    if taken_over:
        lines.append(
            "Commands that were cut off and handed over, with an unknown result: "
            f"{', '.join(taken_over)}"
        )
    commands = [agent for agent in needy if agent.monitor_id is not None]
    needy = [agent for agent in needy if agent.monitor_id is None]
    # A held phase keeps its place. Only missing members need an epic relaunch.
    lines += [_pause_line(agent) for agent in needy if agent.row.get("hold")]
    needy = [agent for agent in needy if not agent.row.get("hold")]
    epics = {agent.turn.epic_id for agent in needy if agent.turn.epic_id}
    for epic in sorted(epics):
        lines += _epic_lines(
            epic,
            [
                agent
                for agent in agents
                if agent.turn.epic_id == epic and not agent.row.get("hold")
            ],
            repeated=record["repeated"],
        )
    lines += [_agent_line(agent) for agent in needy if not agent.turn.epic_id]
    lines += [_command_line(agent, str(agent.monitor_id)) for agent in commands]
    lines += [
        f"{agent.name} {agent.row['text']}" for agent in agents if agent.stays_stopped
    ]
    return lines


def _headline(record: Mapping[str, Any], back: int, needy: int) -> str:
    from sase.core.time import get_timezone

    at = datetime.fromtimestamp(record["booted_at"], get_timezone())
    parts = []
    if back:
        parts.append(f"{_count(back)} back")
    if needy:
        needs = "needs" if needy == 1 else "need"
        parts.append(f"{needy}{'' if back else ' of its agents'} {needs} you")
    result = ", ".join(parts) or "no agent was started again"
    return f"{record['host']} restarted at {at:%H:%M}: {result}"


def _count(number: int) -> str:
    return "1 agent is" if number == 1 else f"{number} agents are"


def _epic_lines(epic: str, members: list[_Agent], *, repeated: bool) -> list[str]:
    """Say what is missing from *epic*, and the one command for all of it."""
    lines = [
        _problem(agent)
        for agent in members
        if agent.needs_user and agent.monitor_id is None
    ]
    command = f"sase bead work {shlex.quote(epic)}"
    touched = [agent for agent in members if agent.row["after"] != "unchanged"]
    if not repeated and all(agent.is_legacy for agent in touched):
        lines.append(
            f"SASE relaunches epic {epic} by itself if it can. If it does not, "
            f"run: {command}"
        )
    else:
        lines.append(f"To relaunch what is missing from epic {epic}, run: {command}")
    return lines


def _pause_line(agent: _Agent) -> str:
    hold = agent.row["hold"]
    parts = [f"{agent.name} {agent.row['text']}."]
    if note := diagnostic(agent.row.get("note")):
        parts.append(note)
    parts.extend(
        pause_warnings(
            hold["finishing"], "verified" if hold["work_saved"] else "failed", None
        )
    )
    if agent.row["state"] == "held" and agent.row.get("name"):
        parts.append(
            f"To continue in the same workspace, run {resume_command(agent.name)}"
        )
    else:
        parts.append("Check sase reboot status before trying to continue.")
    return " ".join(parts)


def _agent_line(agent: _Agent) -> str:
    if (command := _restart_command(agent)) is not None:
        return f"{_problem(agent)}. To start it over, run: {command}"
    show = f"sase agent show {shlex.quote(agent.name)}"
    return f"{_problem(agent)}. It cannot be started over as it was. See: {show}"


def _command_line(agent: _Agent, monitor_id: str) -> str:
    from sase.monitor.naming import short_monitor_id

    text, monitor = _problem(agent), short_monitor_id(monitor_id)
    if agent.reason == "commits_on_success":
        text += ". Nothing was committed"
    elif agent.row["how"] != "hand_over":
        return f"{text}. See: sase monitor show {monitor}"
    if agent.row["launches"]:
        # Its first agent is locked out. Only one with a model of its own can
        # start after that, and no other command works.
        return (
            f"{text}. To start another agent, run: sase monitor resume {monitor} "
            "-m MODEL"
        )
    return f"{text}. To continue, run: sase monitor resume {monitor}"


def _problem(agent: _Agent) -> str:
    """Say what is wrong, and what to look at before it runs again."""
    text = f"{agent.name} {agent.row['text']}"
    if note := agent.row.get("note"):
        text += f" ({note})"
    if agent.reason == "finishing":
        return f"{text}. Look for an unfinished commit first"
    if agent.reason == "working":
        return (
            f"{text}. It begins again from its prompt, so look at what it already "
            "did first"
        )
    if agent.row["launches"] and agent.row["state"] == "needs_you":
        return f"{text}. It may already have run, so look at it first"
    return text


def _restart_command(agent: _Agent) -> str | None:
    """Return the command that starts an agent over, if there is one for it."""
    from sase.agent.restart import plan_agent_restart

    try:
        plan = plan_agent_restart(agent.name, refuse_disabled_provider=False)
    except Exception:  # noqa: BLE001 - then the command would be refused as well.
        _log.info("No restart for %s", agent.name, exc_info=True)
        return None
    # A newer agent can have the name by now, and must not be stopped for this.
    if str(plan.artifacts_dir.resolve()) not in {
        agent.turn.turn_dir,
        agent.turn.artifacts_dir,
    }:
        return None
    return f"sase agent restart {shlex.quote(plan.presented_name)}"


__all__ = ["is_worth_a_notice", "post_restart_notice"]
