"""Fixed local boot and status rows for restart displays."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from sase.core.time import get_timezone
from sase.reboot.state import Boot, RebootState
from sase.reboot.status import AgentStatus
from sase.reboot.summary import RestartSummary, _restart_summary

NOW = datetime(2026, 5, 9, 10, 45)


def status(
    name: str, state: str, reason: str = "Working again.", **kwargs: Any
) -> AgentStatus:
    return AgentStatus(
        name,
        state,
        "working",
        reason,
        action=kwargs.pop("action", None),
        command=kwargs.pop("command", None),
        restart_id=kwargs.pop("restart_id", "boot-b"),
        **kwargs,
    )


def summary(
    phase: str,
    *agents: AgentStatus,
    seen: bool = False,
    looking: bool = False,
    note: str | None = None,
) -> RestartSummary:
    time = NOW.replace(minute=37, tzinfo=get_timezone()).timestamp()
    boots = (Boot("b", time, time),)
    if looking:
        boots = (Boot("a", time - 3600, time - 3600), *boots)
    state = RebootState(
        host="athena",
        boots=boots,
        record={
            "state": phase,
            "restart_id": "boot-b",
            "booted_at": time,
            "note": note,
        },
    )
    return _restart_summary(state, {f"/turn/{a.name}": a for a in agents}, seen=seen)
