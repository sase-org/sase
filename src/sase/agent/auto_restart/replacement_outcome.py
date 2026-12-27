"""What became of the turn an automatic restart handed to.

A relaunched agent ends with its own outcome. A readopted handoff instead leads
to a monitor or a gate, whose ``done.json`` always says ``monitored`` or
``gated``, even when the command failed. The sweep and the live report share
this reading so both tell the same story.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from sase.core.dismissed_agent_completion import GATE_OUTCOME, MONITOR_OUTCOME

_FAILED_OUTCOMES = frozenset(
    {
        "failed",
        "killed",
        "stopped",
        "epic_launch_failed",
        "timeout",
        "lost",
    }
)
#: Turn states of a monitor or gate whose work went through.
_OK_TURN_STATES = frozenset({"completed", "answered"})
#: Turn kinds by outcome, as they prefix their fields in ``done.json``.
_TURN_KINDS = {MONITOR_OUTCOME: "monitor", GATE_OUTCOME: "gate"}


@dataclass(frozen=True)
class _ReplacementEnd:
    """The terminal reading of one replacement's ``done.json``."""

    ok: bool
    note: str


def replacement_end(done: Mapping[str, Any]) -> _ReplacementEnd | None:
    """Return how a replacement ended, or ``None`` while it has no outcome."""
    outcome = done.get("outcome")
    if not isinstance(outcome, str) or not outcome.strip():
        return None
    outcome = outcome.strip()
    kind = _TURN_KINDS.get(outcome)
    if kind is None:
        # Any other recorded outcome is terminal and success-shaped
        # (completed, noop, epic_approved, plan_committed, ...).
        return _ReplacementEnd(
            ok=outcome not in _FAILED_OUTCOMES,
            note=f"replacement {outcome}",
        )
    state = str(done.get(f"{kind}_state") or "").strip() or "ended in an unknown state"
    note = f"{kind} {state}"
    exit_code = done.get(f"{kind}_exit_code")
    if type(exit_code) is int and exit_code != 0:
        note += f" (exit {exit_code})"
    followup_error = done.get(f"{kind}_followup_error")
    if isinstance(followup_error, str) and followup_error.strip():
        return _ReplacementEnd(
            ok=False,
            note=f"{note}; follow-up did not start: "
            f"{' '.join(followup_error.split())[:120]}",
        )
    return _ReplacementEnd(ok=state in _OK_TURN_STATES, note=note)


__all__ = ["replacement_end"]
