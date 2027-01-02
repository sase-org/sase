"""Read from one done marker whether SASE stopped the turn that wrote it."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from sase.agent.status_buckets import stopped_marker_status
from sase.core.agent_scan_wire_agent_session_turn import (
    agent_session_turn_from_mapping,
)

_TURN_KIND_BY_OUTCOME = {"monitored": "monitor", "gated": "gate"}


def stopped_done_status(done: object | None) -> str | None:
    """Return ``CANCELED`` or ``STOPPED`` for a stopped turn, else ``None``.

    *done* is a scanned done marker or the plain contents of ``done.json``.
    """
    if done is None:
        return None
    field: Any
    if isinstance(done, Mapping):
        field = done.get
        turn = agent_session_turn_from_mapping(done)
    else:

        def field(name: str) -> Any:
            return getattr(done, name, None)

        turn = field("agent_session_turn")
    outcome = field("outcome")
    if not isinstance(outcome, str):
        outcome = None
    kind = _TURN_KIND_BY_OUTCOME.get(outcome or "")
    return stopped_marker_status(
        outcome,
        status_label=field("status_label"),
        repeat_stopped=field("repeat_stopped"),
        turn_state=turn.state if turn is not None and turn.kind == kind else None,
    )
