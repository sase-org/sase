"""Settle a stamped assignment's commit expectation once its work settles.

Every completion path calls in here after its own outcome is final:

- the agent runner's finalize step calls
  :func:`settle_agent_turn_commit_expectation` once the loop outcome, done
  marker, and staged-handoff classification are written;
- the monitor supervisor and its recovery sweeps call
  :func:`settle_monitor_turn_commit_expectation` once the monitor's follow-up
  disposition (launched, host-completed, suppressed, refused, or none) is
  recorded;
- gate-turn settlement calls :func:`settle_gate_turn_commit_expectation`
  once a gate member is terminal and its follow-up disposition (launched,
  suppressed, failed, or none) is recorded.

Each call gathers the assignment's session-span facts
(:mod:`sase.finalizers.commit_expectation_facts`), asks the sase-core
projection for a verdict exactly once, and persists one
``commit_expectation_status.json`` record in the turn's artifacts directory.
The record is the core status wire dict plus a ``settlement`` block naming the
project, assignment, and turns it covers. Every surface (TUI chip, receipt,
notification, bead note, CLI status) reads it through
:func:`read_commit_expectation_record`.

A per-assignment ledger under the project's state directory registers every
turn that reached settlement, so a later turn finds earlier turns even when no
metadata link reaches them, and the ledger's settlement block keeps
re-settlement idempotent.

Settlement is warn-only and fail-open: for an unstamped turn nothing runs;
any exception is logged, written to ``commit_expectation_error.json``, and
swallowed, so a commit is never blocked or failed by this module.
"""

from __future__ import annotations

from sase.finalizers._commit_expectation_agent_turn import (
    settle_agent_turn_commit_expectation,
)
from sase.finalizers._commit_expectation_ledger import (
    COMMIT_EXPECTATION_LEDGER_DIRNAME,
    LEDGER_PUBLISHED_FIELD,
    claim_commit_expectation_publication,
    latest_commit_expectation_record,
    record_commit_expectation_publication,
    recorded_assignment_turn_dirs,
)
from sase.finalizers._commit_expectation_member_turns import (
    settle_gate_turn_commit_expectation,
    settle_monitor_turn_commit_expectation,
    unlaunched_monitor_cause,
)
from sase.finalizers._commit_expectation_record import (
    COMMIT_EXPECTATION_STATUS_FILENAME,
    SETTLEMENT_FIELD,
    SETTLEMENT_SCHEMA_VERSION,
    CommitExpectationRecord,
    commit_expectation_record_from_payload,
    read_commit_expectation_record,
)
from sase.finalizers._commit_expectation_settle import (
    COMMIT_EXPECTATION_ERROR_FILENAME,
)

__all__ = [
    "COMMIT_EXPECTATION_ERROR_FILENAME",
    "COMMIT_EXPECTATION_LEDGER_DIRNAME",
    "COMMIT_EXPECTATION_STATUS_FILENAME",
    "CommitExpectationRecord",
    "LEDGER_PUBLISHED_FIELD",
    "SETTLEMENT_FIELD",
    "SETTLEMENT_SCHEMA_VERSION",
    "claim_commit_expectation_publication",
    "commit_expectation_record_from_payload",
    "latest_commit_expectation_record",
    "read_commit_expectation_record",
    "record_commit_expectation_publication",
    "recorded_assignment_turn_dirs",
    "settle_agent_turn_commit_expectation",
    "settle_gate_turn_commit_expectation",
    "settle_monitor_turn_commit_expectation",
    "unlaunched_monitor_cause",
]
