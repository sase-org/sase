"""Why an agent of a run did not end as done.

The core turns these kinds into sentences, in ``bead/standing_log/cause.rs``.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from sase.bead.model import BeadContributionCause, ContributionOutcome

if TYPE_CHECKING:
    from sase.bead.model import BeadContribution

    from .standing_agents import RunAgent

_CRASHED_BEFORE_REPLY = "crashed_before_reply"
_FAILED_BEFORE_REPLY = "failed_before_reply"
_NEVER_STARTED = "never_started"
_STOPPED = "stopped"
_FAILED = "failed"
_VANISHED = "vanished"

#: An agent that ended like this never had its chance.
_INTERRUPTIONS = frozenset(
    {
        _CRASHED_BEFORE_REPLY,
        _FAILED_BEFORE_REPLY,
        _NEVER_STARTED,
        _STOPPED,
        _VANISHED,
    }
)


def cause_of(
    agent: RunAgent, outcome: ContributionOutcome
) -> BeadContributionCause | None:
    """Return why *agent* ended with *outcome*, or ``None`` if it was done."""
    from sase.agent.ending_error import error_line, provider_failed

    if outcome is ContributionOutcome.DONE:
        return None
    if outcome is ContributionOutcome.STOPPED:
        started = any(turn.meta.get("run_started_at") for turn in agent.turns)
        return BeadContributionCause(_STOPPED if started else _NEVER_STARTED)
    if not agent.outcome:
        return BeadContributionCause(_VANISHED)
    done = agent.final.done or {}
    if agent.replied:
        kind = _FAILED
    elif provider_failed(done):
        kind = _FAILED_BEFORE_REPLY
    else:
        kind = _CRASHED_BEFORE_REPLY
    return BeadContributionCause(kind, error_line(done) or None)


def is_interruption(saved: BeadContribution) -> bool:
    """Return whether the cause in *saved* says that the agent had no chance."""
    return saved.cause is not None and saved.cause.kind in _INTERRUPTIONS


__all__ = ["cause_of", "is_interruption"]
