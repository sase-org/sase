"""Settle the commit expectation of a finished monitor or gate member turn."""

from __future__ import annotations

import logging
from collections.abc import Mapping
from typing import Any

from sase.axe.commit_expectation_stamp import (
    COMMIT_EXPECTATION_FIELD,
    coerce_commit_expectation,
)
from sase.finalizers._commit_expectation_record import str_or_none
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

_LAUNCHED_FOLLOWUP_OUTCOMES = frozenset({"launched", "launched-degraded"})
_MONITOR_HOST_COMPLETED_OUTCOME = "host-completed"
_GATE_LAUNCH_FAILED_OUTCOMES = frozenset({"failed", "not-launchable"})
_GATE_ANSWERED_STATES = frozenset({"answered", "completed"})
# Turn states whose own name already says why no follow-up ran.
_SELF_EXPLAINING_TURN_STATES = frozenset({"lost", "stopped"})


def settle_monitor_turn_commit_expectation(
    artifacts_dir: str,
    *,
    hijacked: bool = False,
) -> CommitExpectationStatus | None:
    """Settle after a monitor member's follow-up disposition; never raises.

    Reads the disposition the monitor settlement already persisted: a
    launched follow-up inherits the assignment (``pending``), a host-completed
    prepared monitor settles now, and anything else (stopped, lost, refused,
    no ``--next``) ends the chain with that cause. A hijacked monitor ends
    the chain as ``--mon hijacked``.
    """
    try:
        terminal, cause = _monitor_terminal(
            read_agent_meta(artifacts_dir), hijacked=hijacked
        )
    except Exception as exc:  # noqa: BLE001 - warn-only: never block a commit.
        _LOGGER.warning(
            "commit expectation classification failed for %s",
            artifacts_dir,
            exc_info=True,
        )
        record_settlement_error(artifacts_dir, exc)
        return None
    return settle_commit_expectation(
        artifacts_dir, terminal=terminal, terminal_cause=cause
    )


def settle_gate_turn_commit_expectation(
    artifacts_dir: str,
    *,
    hijacked: bool = False,
) -> CommitExpectationStatus | None:
    """Settle after a terminal gate member's follow-up disposition; never raises.

    A launched follow-up inherits the assignment (``pending``); a gate that
    ends with no follow-up (an unanswered reserved state with no declared
    branch, ``prompt: null``, or a failed launch) ends the chain with that
    cause. A hijacked gate ends the chain as ``--gate hijacked``. Unstamped
    members, such as planners' plan-approval gates, return before any write.
    """
    try:
        meta = read_agent_meta(artifacts_dir)
        if coerce_commit_expectation(meta.get(COMMIT_EXPECTATION_FIELD)) is None:
            return None
        terminal, cause = _gate_terminal(meta, hijacked=hijacked)
    except Exception as exc:  # noqa: BLE001 - warn-only: never block a commit.
        _LOGGER.warning(
            "commit expectation classification failed for %s",
            artifacts_dir,
            exc_info=True,
        )
        record_settlement_error(artifacts_dir, exc)
        return None
    return settle_commit_expectation(
        artifacts_dir, terminal=terminal, terminal_cause=cause
    )


def unlaunched_monitor_cause(role_suffix: str | None = None) -> str:
    """Return the dead-chain cause of a monitor that settles with no follow-up.

    The live ``sase final context`` advisory predicts a staged monitor's
    settlement before it runs, so the state reads as ``settled``.
    """
    return _monitor_terminal({"role_suffix": role_suffix})[1] or ""


def _monitor_terminal(
    meta: Mapping[str, Any],
    *,
    hijacked: bool = False,
) -> tuple[str, str | None]:
    suffix = _role_suffix(meta, "mon")
    if hijacked:
        return TERMINAL_DEAD_CHAIN, f"--{suffix} hijacked"
    outcome = str_or_none(meta.get("monitor_followup_outcome"))
    if outcome in _LAUNCHED_FOLLOWUP_OUTCOMES:
        return TERMINAL_HANDOFF_PENDING, None
    if outcome == _MONITOR_HOST_COMPLETED_OUTCOME:
        return TERMINAL_SETTLED, None
    if str_or_none(meta.get("monitor_followup_canceled_reason")):
        # The bead was canceled, so nobody waits for this commit any more.
        return TERMINAL_HANDOFF_PENDING, None
    state = str_or_none(meta.get("monitor_state")) or "settled"
    cause = f"--{suffix} {state}"
    if outcome == "not-launchable" and state not in _SELF_EXPLAINING_TURN_STATES:
        cause += " (follow-up not launched)"
    elif outcome is None and not str_or_none(meta.get("monitor_next_action")):
        cause += " (no --next)"
    return TERMINAL_DEAD_CHAIN, cause


def _gate_terminal(
    meta: Mapping[str, Any],
    *,
    hijacked: bool = False,
) -> tuple[str, str | None]:
    suffix = _role_suffix(meta, "gate")
    if hijacked:
        return TERMINAL_DEAD_CHAIN, f"--{suffix} hijacked"
    outcome = str_or_none(meta.get("gate_followup_outcome"))
    state = str_or_none(meta.get("gate_state")) or "settled"
    requested = str_or_none(meta.get("gate_next_action")) is not None
    if outcome in _LAUNCHED_FOLLOWUP_OUTCOMES:
        return TERMINAL_HANDOFF_PENDING, None
    if str_or_none(meta.get("gate_followup_canceled_reason")):
        # The bead was canceled, so nobody waits for this commit any more.
        return TERMINAL_HANDOFF_PENDING, None
    # Outside a stop, ``suppressed`` without a hijack means the creator was
    # still live and continues in-process; a requested follow-up with no
    # recorded disposition means the core refused to pick between ambiguous
    # successors. Either way a live turn may still carry the assignment.
    if (outcome == "suppressed" and state != "stopped") or (
        outcome is None and requested
    ):
        return TERMINAL_HANDOFF_PENDING, None
    cause = f"--{suffix} {state}"
    selected = meta.get("gate_selected_option_ids")
    if state in _GATE_ANSWERED_STATES and isinstance(selected, list):
        options = ",".join(str(item) for item in selected if str(item).strip())
        if options:
            cause += f" {options}"
    if (
        outcome in _GATE_LAUNCH_FAILED_OUTCOMES
        and state not in _SELF_EXPLAINING_TURN_STATES
    ):
        cause += " (follow-up not launched)"
    elif outcome is None:
        cause += " (no follow-up)"
    return TERMINAL_DEAD_CHAIN, cause


def _role_suffix(meta: Mapping[str, Any], default: str) -> str:
    """Return the member's suffix without dashes (metadata stores ``--mon``)."""
    raw = str_or_none(meta.get("role_suffix")) or ""
    return raw.lstrip("-") or default
