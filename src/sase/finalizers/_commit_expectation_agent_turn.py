"""Settle the commit expectation of a finished agent turn."""

from __future__ import annotations

import logging
from collections.abc import Iterable, Mapping
from pathlib import Path

from sase.axe.commit_expectation_stamp import (
    COMMIT_EXPECTATION_FIELD,
    coerce_commit_expectation,
)
from sase.finalizers._commit_expectation_settle import (
    record_settlement_error,
    settle_commit_expectation,
)
from sase.finalizers.commit_expectation_core import CommitExpectationStatus
from sase.finalizers.commit_expectation_facts import (
    TERMINAL_DEAD_CHAIN,
    TERMINAL_HANDOFF_PENDING,
    TERMINAL_SETTLED,
    read_agent_meta,
)

_LOGGER = logging.getLogger(__name__)

# Agent loop outcomes whose next turn continues the same assignment.
_HANDOFF_LOOP_OUTCOMES = frozenset({"monitored", "gated", "failed_retried"})
# Agent loop outcomes that end the assignment's work normally.
_SETTLED_LOOP_OUTCOMES = frozenset(
    {"completed", "noop", "epic_approved", "plan_committed"}
)


def settle_agent_turn_commit_expectation(
    artifacts_dir: str,
    *,
    loop_outcome: str | None,
    extra_turn_dirs: Iterable[str] = (),
) -> CommitExpectationStatus | None:
    """Settle after the agent runner's finalize step; never raises.

    A monitor, gate, or spawn-on-retry handoff, or an adopted staged handoff
    whose detached successor carries the same assignment, settles
    ``pending``; a normal finish settles now; anything else (failed, killed,
    hijacked, rejected plan, ...) ends the chain with that outcome as cause.
    """
    try:
        terminal, cause = _agent_terminal(artifacts_dir, loop_outcome)
    except Exception as exc:  # noqa: BLE001 - warn-only: never block a commit.
        _LOGGER.warning(
            "commit expectation classification failed for %s",
            artifacts_dir,
            exc_info=True,
        )
        record_settlement_error(artifacts_dir, exc)
        return None
    return settle_commit_expectation(
        artifacts_dir,
        terminal=terminal,
        terminal_cause=cause,
        extra_turn_dirs=extra_turn_dirs,
    )


def _agent_terminal(
    artifacts_dir: str,
    loop_outcome: str | None,
) -> tuple[str, str | None]:
    outcome = (loop_outcome or "").strip() or "unknown"
    if outcome in _HANDOFF_LOOP_OUTCOMES:
        return TERMINAL_HANDOFF_PENDING, None
    if outcome in _SETTLED_LOOP_OUTCOMES:
        if _detached_successor_inherits(artifacts_dir):
            return TERMINAL_HANDOFF_PENDING, None
        return TERMINAL_SETTLED, None
    return TERMINAL_DEAD_CHAIN, f"agent {outcome}"


def _detached_successor_inherits(artifacts_dir: str) -> bool:
    """Return whether an adopted handoff launched a same-assignment successor."""
    from sase.agent._staged_handoff_receipts import read_adoption_receipt

    own = read_agent_meta(artifacts_dir)
    stamp = coerce_commit_expectation(own.get(COMMIT_EXPECTATION_FIELD))
    if stamp is None:
        return False
    try:
        receipt = read_adoption_receipt(artifacts_dir)
    except Exception:  # noqa: BLE001 - an unreadable receipt proves nothing.
        return False
    if not isinstance(receipt, Mapping) or receipt.get("outcome") != "adopted":
        return False
    refs = receipt.get("refs")
    if not isinstance(refs, Mapping):
        return False
    own_dir = Path(artifacts_dir).resolve(strict=False)
    for key in ("successor_artifacts_dir", "member_artifacts_dir"):
        candidate = refs.get(key)
        if not isinstance(candidate, str) or not candidate.strip():
            continue
        if Path(candidate).resolve(strict=False) == own_dir:
            continue
        successor = coerce_commit_expectation(
            read_agent_meta(candidate).get(COMMIT_EXPECTATION_FIELD)
        )
        if successor is not None and (
            successor["assignment_id"] == stamp["assignment_id"]
        ):
            return True
    return False
