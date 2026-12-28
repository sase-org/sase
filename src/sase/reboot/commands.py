"""What the core has to know about a watched command that a restart cut off.

Like the rest of the facts, this only reads. A fact that cannot be read is
``None``, and the core then leaves the command to the user.
"""

from __future__ import annotations

import logging
from collections.abc import Mapping
from typing import TYPE_CHECKING, Any

from sase.reboot.records import TurnRecords

if TYPE_CHECKING:
    from sase.procs.models import Proc

_log = logging.getLogger(__name__)


def command_facts(
    running: TurnRecords, project: str, *, live_procs: Mapping[str, Proc] | None = None
) -> dict[str, Any]:
    """Return the facts that only a watched command has.

    ``finished`` and ``stop_requested`` are what its proc and its follow-up say
    about those. The files of the turn have a say as well.
    """
    return {
        "work": "command",
        "follow_up": None,
        "commits_on_success": None,
        "finished": None,
        "stop_requested": None,
        **_plan_facts(running),
        **_proc_facts(running, project, live_procs),
    }


def _plan_facts(running: TurnRecords) -> dict[str, Any]:
    from sase.monitor.restart_loss import restart_plan

    try:
        plan = restart_plan(running.directory, running.meta or {})
    except Exception:  # noqa: BLE001 - whatever is wrong with it, it is unknown.
        _log.warning("Cannot read a watched command's follow-up policy")
        return {}
    return {
        "work": "sleep" if plan.is_wait else "command",
        "follow_up": plan.has_follow_up,
        "commits_on_success": plan.commits_on_success,
    }


def _proc_facts(
    running: TurnRecords, project: str, live_procs: Mapping[str, Proc] | None
) -> dict[str, Any]:
    from sase.monitor.hand_over import hand_over_evidence
    from sase.monitor_interrupt import load_interrupt
    from sase.procs.settlement import observed_command_has_exited
    from sase.procs.store import get_proc

    monitor_id = running.text("monitor_id")
    try:
        if live_procs is None:
            proc = None if monitor_id is None else get_proc(monitor_id)
            followed_up = (
                hand_over_evidence(project, running.directory).verdict == "launched"
            )
        else:
            # The live command has not settled. Avoid the recovery receipt
            # lookup, which can repair the index while looking for a launch.
            proc = live_procs.get(monitor_id or "")
            followed_up = bool(running.text("monitor_followup_agent"))
            if proc is not None and (
                proc.pid != running.pid
                or proc.supervisor_id != running.process_identity
            ):
                return {}
        # A person who interrupts a command wants its agent to go on.
        interrupted = load_interrupt(running.directory, monitor_id) is not None
        return {
            "finished": followed_up
            or (proc is not None and observed_command_has_exited(proc)),
            "stop_requested": proc is not None
            and proc.stop_requested_at is not None
            and not interrupted,
        }
    except Exception:  # noqa: BLE001 - whatever is wrong with it, it is unknown.
        _log.warning("Cannot read a watched command's proc")
        return {}


__all__ = ["command_facts"]
