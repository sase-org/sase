"""Loaded presentation state for one settled commit-expectation record.

Settlement persists ``commit_expectation_status.json`` beside a stamped
turn's artifacts once the assignment's work settles. Agent loaders read it
off the UI thread into :class:`AgentCommitExpectation`, and the Agents-row
chip and prompt-panel detail line render only from that warm view, so no
render path touches the disk.

What renders:

- an amber chip for loud statuses (``unexplained`` and the ``blocked`` /
  ``incomplete`` explained kinds);
- a dim chip for neutral explained kinds and ``optional_none``;
- nothing for ``met``, ``pending``, ``not_expected``, or an unstamped row.

``unavailable`` (evidence read errors) stays off the row and shows only as a
dim prompt-panel detail line.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from sase.finalizers.commit_expectation_settlement import CommitExpectationRecord

    from .agent import Agent

COMMIT_EXPECTATION_GLYPH = "⊘"
COMMIT_EXPECTATION_LOUD_STYLE = "bold #FFAF00"
COMMIT_EXPECTATION_QUIET_STYLE = "dim #D7AF5F"

# Compact chip labels; the prompt-panel line keeps the canonical kind.
_KIND_CHIP_LABELS = {
    "already_done": "already done",
    "no_change_needed": "no change",
    "non_repository_work": "non-repo",
    "delegated": "delegated",
    "blocked": "blocked",
    "incomplete": "incomplete",
}
_CHIP_STATUSES = frozenset({"explained", "unexplained", "optional_none"})
_DETAIL_STATUSES = _CHIP_STATUSES | {"unavailable"}


@dataclass(frozen=True, slots=True)
class AgentCommitExpectation:
    """Warm view of one turn's settled commit-expectation record."""

    status: str
    loud: bool
    summary: str
    reason_kind: str | None = None
    detail: str | None = None
    cause: str | None = None
    error: str | None = None
    warnings: tuple[str, ...] = ()
    assignment_id: str | None = None
    settled_at: str | None = None

    @property
    def chip_label(self) -> str | None:
        """Return the compact Agents-row chip text, or ``None`` when silent."""
        if self.status not in _CHIP_STATUSES:
            return None
        if self.status == "unexplained":
            label = "unexplained"
        elif self.status == "optional_none":
            label = "optional"
        else:
            kind = self.reason_kind or ""
            label = _KIND_CHIP_LABELS.get(kind, kind.replace("_", " ")) or "explained"
        return f"{COMMIT_EXPECTATION_GLYPH} no commit: {label}"

    @property
    def style(self) -> str:
        """Return the amber style for loud statuses, dim amber otherwise."""
        if self.loud:
            return COMMIT_EXPECTATION_LOUD_STYLE
        return COMMIT_EXPECTATION_QUIET_STYLE

    @property
    def detail_line(self) -> str | None:
        """Return the prompt-panel detail line, or ``None`` when silent."""
        if self.status not in _DETAIL_STATUSES:
            return None
        line = self.summary.strip() or self._fallback_summary()
        for warning in self.warnings:
            if warning.strip():
                line += f" · {warning.strip()}"
        return f"{COMMIT_EXPECTATION_GLYPH} {line}"

    @property
    def token(self) -> tuple[object, ...]:
        """Return a hashable render-cache token for this view."""
        return (
            self.status,
            self.loud,
            self.summary,
            self.reason_kind,
            self.warnings,
            self.assignment_id,
            self.settled_at,
        )

    def _fallback_summary(self) -> str:
        if self.status == "explained":
            return f"NO COMMIT ({self.reason_kind}): {self.detail or ''}".rstrip()
        if self.status == "unexplained":
            return f"NO COMMIT (unexplained): {self.cause or 'no reason given'}"
        if self.status == "optional_none":
            return "no commit (optional)"
        return f"commit expectation unavailable: {self.error or 'unknown error'}"


def _commit_expectation_from_record(
    record: CommitExpectationRecord,
) -> AgentCommitExpectation:
    """Project one persisted settlement record to its warm view."""
    status = record.status
    return AgentCommitExpectation(
        status=status.status,
        loud=status.loud,
        summary=status.summary,
        reason_kind=status.reason_kind,
        detail=status.detail,
        cause=status.cause,
        error=status.error,
        warnings=status.warnings,
        assignment_id=record.assignment_id,
        settled_at=record.settled_at,
    )


def load_agent_commit_expectation(
    artifacts_dir: str | None,
) -> AgentCommitExpectation | None:
    """Read *artifacts_dir*'s settled record off the UI thread.

    Returns ``None`` with the ``expected_commit_policy`` flag off, for a
    turn with no record, or for an unreadable record, so every row falls
    back to today's rendering.
    """
    if not artifacts_dir:
        return None

    def load(policy_enabled: Callable[[], bool]) -> AgentCommitExpectation | None:
        if not policy_enabled():
            return None
        from sase.finalizers.commit_expectation_settlement import (
            read_commit_expectation_record,
        )

        record = read_commit_expectation_record(artifacts_dir)
        if record is None:
            return None
        return _commit_expectation_from_record(record)

    from ._loader_memos import current_agent_loader_memos

    memos = current_agent_loader_memos()
    if memos is None:
        return load(_commit_expectation_policy_enabled)
    return memos.commit_expectation(artifacts_dir, load)


def _commit_expectation_policy_enabled() -> bool:
    from sase.axe.commit_expectation_stamp import commit_expectation_policy_enabled

    return commit_expectation_policy_enabled()


def row_commit_expectation(agent: Agent) -> AgentCommitExpectation | None:
    """Return the commit-expectation view one Agents row presents.

    A sequential session row presents its newest settled turn, so a
    handoff's ``pending`` record yields to the successor's verdict and a
    later assignment's verdict replaces an earlier one. A turn still in
    flight after the newest record hides it: that verdict is no longer the
    session's current story. Every other row presents its own record. Pure
    in-memory walk; never touches the disk.
    """
    if agent.is_clan_container or not agent.is_agent_session_container_row:
        return agent.commit_expectation
    from .agent_session_members import (
        agent_row_is_in_flight,
        concrete_agent_session_turn_rows,
    )

    try:
        turns: tuple[Agent, ...] = concrete_agent_session_turn_rows(agent)
    except (ValueError, AttributeError):
        turns = ()
    if not turns:
        turns = (agent, *agent.followup_agents)
    for turn in reversed(turns):
        if turn.commit_expectation is not None:
            return turn.commit_expectation
        if agent_row_is_in_flight(turn):
            return None
    return None


def commit_expectation_token(agent: Agent) -> tuple[object, ...] | None:
    """Return *agent*'s own render-cache token (session rows fold members in)."""
    view = agent.commit_expectation
    return None if view is None else view.token


__all__ = [
    "AgentCommitExpectation",
    "COMMIT_EXPECTATION_GLYPH",
    "COMMIT_EXPECTATION_LOUD_STYLE",
    "COMMIT_EXPECTATION_QUIET_STYLE",
    "commit_expectation_token",
    "load_agent_commit_expectation",
    "row_commit_expectation",
]
