"""The two notices of the ``bead_cancel_checks`` job.

A person hears of an agent that would not stop, and of work that is lost to a
stop. A workspace that is kept because its work could not be saved already has
a notice of its own, from workspace retention.
"""

from __future__ import annotations

from datetime import datetime
from pathlib import Path
from typing import TYPE_CHECKING
from uuid import uuid4

if TYPE_CHECKING:
    from sase.agent.bead_stop.report import BeadAgent

SENDER = "bead_cancel_checks"
_ICON = "■"
_COLOR = "#D14343"


def notify_still_running(agent: BeadAgent) -> None:
    """Say that *agent* did not stop, although its bead was canceled."""
    pids = ", ".join(map(str, agent.survivor_pids))
    _post(
        agent,
        "running",
        [
            f"{agent.name} did not stop after {agent.canceled_bead_id} was canceled",
            f"Reason: {agent.reason or 'unknown'}",
            *([f"Still running: PID {pids}"] if pids else []),
            "SASE keeps trying, and keeps its workspace until it has stopped.",
        ],
    )


def notify_unsaved_work(agent: BeadAgent) -> None:
    """Say that some of the work of *agent* is not in any snapshot."""
    _post(
        agent,
        "unsaved",
        [
            f"Some work of {agent.name} was not saved when "
            f"{agent.canceled_bead_id} was canceled",
            *agent.save_errors,
            *(f"Saved: {repo.repo} in {repo.ref}" for repo in agent.saved),
        ],
    )


def _post(agent: BeadAgent, kind: str, notes: list[str]) -> None:
    from sase.core.time import get_timezone
    from sase.notifications.models import Notification, normalize_notification_tags
    from sase.notifications.store import upsert_notification

    turn = Path(agent.key)
    is_turn = turn.is_absolute()
    timestamp = datetime.now(get_timezone()).isoformat()
    upsert_notification(
        Notification(
            id=str(uuid4()),
            timestamp=timestamp,
            sender=SENDER,
            icon=_ICON,
            color=_COLOR,
            notes=notes,
            files=[repo.ref for repo in agent.saved],
            tags=normalize_notification_tags(["bead", "error"]),
            action="JumpToAgent" if is_turn else None,
            action_data=(
                {"cl_name": agent.name, "raw_suffix": turn.name} if is_turn else {}
            ),
            # The saved state keeps a pass from repeating a notice. This key
            # does so when a pass dies before it can save that.
            dedup_key=f"{kind}:{agent.key}",
        ),
        plus_one_note=notes[0],
        plus_one_timestamp=timestamp,
    )


__all__ = ["SENDER", "notify_still_running", "notify_unsaved_work"]
