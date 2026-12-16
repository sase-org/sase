"""Take an accepted-but-failed gate turn's declared ``failed`` branch.

An accepted decision whose execution fails before a response is published
(an option command exits nonzero, prints invalid output, or terminal
preparation fails) leaves the gate ``accepted_failed``. The receipt stays,
the journal records the failure, and one recovery notification offers
resume, restart, and cancel. That human-recoverable state is the default.

A gate whose turn block declares ``branches.failed`` has said what to do on
failure instead. Its gate turn settles ``failed`` through
:func:`~sase.gate_turn.settlement.settle_gate_turn`, the same path that
launches answered follow-ups, so the failed branch's follow-up launches at
most once.

Two callers converge here:

- the answering process, right after the failure;
- the reclaim chop, after a crash between recording the failure and settling.

The first caller settles the turn. The second finds it terminal under the
follow-up lock and does nothing. The bundle itself is left untouched. Its
one failure notification remains the human's record of what failed, and its
recovery actions stay available.
"""

from __future__ import annotations

import logging
import time
from pathlib import Path

from sase.gate_turn.followup_policy import declares_branch
from sase.gate_turn.lifecycle import (
    DISPOSITION_ACCEPTED_FAILED,
    classify_gate_lifecycle,
    collect_gate_lifecycle_facts,
)
from sase.gate_turn.models import GateTurnRecord
from sase.gate_turn.settlement import settle_gate_turn
from sase.gate_turn.store import read_gate_turn_marker
from sase.notification_gates.decision import (
    ACCEPTANCE_LOCK_FILENAME,
    ACCEPTANCE_LOCK_TIMEOUT_SECONDS,
)
from sase.notification_gates.durability import file_lock
from sase.notification_gates.hashing import load_and_verify_bundle
from sase.notification_gates.journal import current_gate_execution_failure

logger = logging.getLogger(__name__)

#: The reserved turn-block branch an accepted-but-failed gate settles into.
FAILED_BRANCH_KEY = "failed"


def settle_accepted_failed_branch(
    record: GateTurnRecord,
    *,
    wait_out_contention: bool = False,
) -> GateTurnRecord | None:
    """Settle *record* ``failed`` when its gate qualifies for the failed branch.

    A gate qualifies when its accepted decision failed and its turn block
    declares ``branches.failed``. The evidence is re-checked under the
    follow-up lock, and the lifecycle under the gate's acceptance lock, so
    nothing settles when the decision is no longer failed. That happens when
    a resume or a different answer superseded the failure, or when another
    settler already won.

    Returns the settled record, or ``None`` when this call settled nothing.
    """
    bundle = Path(record.bundle_path) if record.bundle_path else None
    if record.is_terminal or bundle is None or not bundle.is_dir():
        return None
    reason = _failed_branch_reason(bundle)
    if reason is None:
        return None
    verdicts: list[bool] = []

    def revalidate() -> bool:
        verdicts.append(_still_qualifies(record, bundle))
        return verdicts[-1]

    settled = settle_gate_turn(
        record,
        gate_state="failed",
        reason=reason,
        wait_out_contention=wait_out_contention,
        revalidate=revalidate,
    )
    return settled if verdicts and verdicts[-1] else None


def take_declared_failed_branch(gate_turn: GateTurnRecord) -> None:
    """Best-effort failed-branch settle for a surface whose answer just failed.

    The answering surface re-raises its execution failure either way, so
    the failure is still reported. If settling fails here, the gate stays
    ``accepted_failed`` and the reclaim chop settles it on a later pass.
    """
    try:
        settle_accepted_failed_branch(gate_turn, wait_out_contention=True)
    except Exception:
        logger.warning(
            "could not take the failed branch of gate %s; reclaim will retry",
            gate_turn.gate_id,
            exc_info=True,
        )


def _failed_branch_reason(bundle: Path) -> str | None:
    """Return the settle reason when *bundle* qualifies, else ``None``.

    A cheap read without the acceptance lock, so a gate that cannot qualify
    never contends for either lock.
    """
    try:
        envelope, _adapter = load_and_verify_bundle(bundle)
        if not declares_branch(envelope, FAILED_BRANCH_KEY):
            return None
        facts = collect_gate_lifecycle_facts(
            bundle, envelope, now=time.time(), deadline=None, grace_seconds=0.0
        )
        if classify_gate_lifecycle(facts)["disposition"] != (
            DISPOSITION_ACCEPTED_FAILED
        ):
            return None
        failure = current_gate_execution_failure(
            bundle, facts.receipt, response_exists=False
        )
    except Exception:
        logger.warning(
            "could not read gate bundle %s for its failed branch",
            bundle,
            exc_info=True,
        )
        return None
    if failure is None:
        return "accepted decision failed"
    reason = f"{failure.code}: {failure.message or failure.stage}"
    if failure.error_record:
        reason += f"; error report: {bundle / failure.error_record}"
    return reason


def _still_qualifies(record: GateTurnRecord, bundle: Path) -> bool:
    """Re-check, under the follow-up lock, that the failed branch still applies.

    The lifecycle is classified under the gate's acceptance lock, the same
    lock a resume, restart, new answer, or cancel takes to change it. Lock
    order is follow-up then acceptance, and no path takes them the other way
    round. Any error leaves the gate as it is, in its human-recoverable
    state.
    """
    fresh = read_gate_turn_marker(record.project_name, record.artifacts_dir)
    if fresh is None or fresh.is_terminal:
        return False
    try:
        with file_lock(
            bundle / ACCEPTANCE_LOCK_FILENAME,
            timeout=ACCEPTANCE_LOCK_TIMEOUT_SECONDS,
        ):
            return _failed_branch_reason(bundle) is not None
    except Exception:
        logger.warning(
            "could not revalidate the failed branch of gate %s",
            record.gate_id,
            exc_info=True,
        )
        return False


__all__ = [
    "FAILED_BRANCH_KEY",
    "settle_accepted_failed_branch",
    "take_declared_failed_branch",
]
