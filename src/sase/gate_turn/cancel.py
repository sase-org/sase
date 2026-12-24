"""Explicit cancellation for a pending gate turn."""

from __future__ import annotations

from pathlib import Path

from sase.axe.run_agent_helpers_artifacts import update_meta_field
from sase.gate_turn.lifecycle import (
    DISPOSITION_ANSWERED,
    resolve_already_answered_race,
)
from sase.gate_turn._lost_withdraw import withdraw_lost_gate
from sase.gate_turn.models import GateTurnRecord
from sase.gate_turn.reclaim import settle_lost_unless_creating
from sase.gate_turn.settlement import settle_gate_turn
from sase.gate_turn.store import read_gate_turn_marker
from sase.notification_gates.executor import cancel_gate
from sase.notification_gates.models import GateError
from sase.notification_gates.paths import RESPONSE_FILENAME

DEFAULT_CANCEL_REASON = "cancelled via sase gate cancel"


def cancel_gate_turn(
    record: GateTurnRecord,
    *,
    reason: str = DEFAULT_CANCEL_REASON,
    bead_canceled: bool = False,
) -> GateTurnRecord:
    """Cancel one pending gate turn, settling it into a terminal state.

    Mirrors the reclaim chop's terminal checks (:mod:`sase.gate_turn.reclaim`):
    an already-terminal shell is returned unchanged, an already-answered gate
    settles as answered rather than being cancelled out from under its
    reviewer, and an unreachable bundle settles as lost.

    A member whose gate creation is still running is returned unchanged: its
    bundle path is only recorded after ``create_gate()`` returns, so a
    missing bundle while the lane lock is held means "creating", not "lost".

    An accepted decision whose execution has not published a response yet
    also blocks cancellation (``cancel_gate`` raises the same
    ``already_answered`` code for a receipt as for a real response), but
    that is not "answered": the receipt is reread and, unless a response
    won the race in the meantime, this returns the record unchanged rather
    than settling it out from under still-running execution.

    With *bead_canceled*, *reason* names the canceled bead. The gate then also
    records it as why no follow-up starts, so nobody waits for its commit.
    """
    if record.is_terminal:
        return record
    bundle = Path(record.bundle_path) if record.bundle_path else None
    if bundle is None or not bundle.is_dir():
        outcome = settle_lost_unless_creating(record, "gate bundle unreachable")
        if outcome == "creating":
            return record
        fresh = read_gate_turn_marker(record.project_name, record.artifacts_dir)
        if fresh is None:
            return record
        if outcome == "settled" or fresh.is_terminal:
            if fresh.gate_state == "lost":
                withdraw_lost_gate(fresh)
            return fresh
        record = fresh
        bundle = Path(record.bundle_path) if record.bundle_path else None
        if bundle is None or not bundle.is_dir():
            return record
    if (bundle / RESPONSE_FILENAME).exists():
        return settle_gate_turn(record, gate_state="answered", reason="gate answered")
    try:
        cancel_gate(bundle, reason=reason, source="gate_turn_cancel")
    except GateError as exc:
        if exc.code != "already_answered":
            raise
        disposition = resolve_already_answered_race(bundle, record.gate_id)
        if disposition == DISPOSITION_ANSWERED:
            return settle_gate_turn(
                record, gate_state="answered", reason="gate answered"
            )
        return record
    if bead_canceled:
        update_meta_field(record.artifacts_dir, "gate_followup_canceled_reason", reason)
    return settle_gate_turn(record, gate_state="stopped", reason=reason)


__all__ = ["DEFAULT_CANCEL_REASON", "cancel_gate_turn"]
