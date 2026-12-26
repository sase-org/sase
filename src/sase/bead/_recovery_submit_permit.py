"""Publish a recovery claim, then submit or replay its one stable proc.

Zombie recovery and re-arm share this path: the launch permit, the replay and
consumed checks, the pre-submit guard, conflict handling, and the operational
lease are the same for both. Each kind supplies its own identity, *verify*
check, and proc request.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from typing import Any

from sase.bead._recovery_submit_identity import (
    default_owner_machine,
    recovery_proc_id,
    recovery_request_fingerprint,
)
from sase.bead._recovery_submit_types import (
    OUTCOME_CONSUMED,
    OUTCOME_REPLAYED,
    OUTCOME_SUBMITTED,
    REASON_PROC_ACTIVE,
    REASON_PROC_LOOKUP_FAILED,
    REASON_PROC_TERMINAL,
    REASON_SUBMIT_CONFLICT,
    RECOVERY_LEASE_HOLDER,
    RECOVERY_LEASE_WORKFLOW,
    RecoveryGuardError,
    RecoverySubmission,
    aborted_submission,
)
from sase.bead.recovery import RecoveryPublicationResult, publish_recovery_claim
from sase.core.recovery_facade import RecoveryClaim
from sase.procs.models import ACTIVE_PROC_STATUSES, Proc
from sase.procs.request import ProcSubmitRequest
from sase.procs.store import get_proc

_ACTIVE_STATUSES = ACTIVE_PROC_STATUSES

type PublishClaim = Callable[[str, Mapping[str, Any]], RecoveryPublicationResult]


def _recovery_claim_request(
    *,
    project: str,
    epic_id: str,
    close_token: str,
    owner_machine: str = "",
    proc_id: str = "",
    request_fingerprint: str = "",
) -> dict[str, str]:
    """Build the claim publication request for one recovery event.

    Defaults derive from the deterministic proc identity, so crash replay on
    the owning host resumes the same reservation instead of minting a new one.
    """
    resolved_proc_id = proc_id or recovery_proc_id(project, epic_id, close_token)
    return {
        "project_id": project,
        "epic_id": epic_id,
        "close_token": close_token,
        "owner_machine": owner_machine or default_owner_machine(),
        "proc_id": resolved_proc_id,
        "request_fingerprint": request_fingerprint
        or recovery_request_fingerprint(project, epic_id, close_token),
    }


def _submit_with_permit(
    *,
    claim: RecoveryClaim,
    verify: Callable[[], object],
    build_request: Callable[[RecoveryClaim], ProcSubmitRequest],
    lookup_proc: Callable[[str], Proc | None] | None = None,
    submit_proc: Callable[[ProcSubmitRequest], Proc] | None = None,
) -> RecoverySubmission:
    """Guard, then submit or replay the stable proc for a permitted claim.

    An existing active row replays and an existing terminal row stays
    consumed, both before *verify* runs. Only a missing row is verified:
    *verify* raises :class:`RecoveryGuardError` to abort the submission.
    """
    lookup = lookup_proc or get_proc
    try:
        existing = lookup(claim.proc_id)
    except Exception as exc:  # noqa: BLE001 - an unreadable store cannot submit.
        return aborted_submission(
            proc_id=claim.proc_id,
            reason=REASON_PROC_LOOKUP_FAILED,
            claim=claim,
            diagnostic=str(exc),
        )
    if existing is not None and existing.status in _ACTIVE_STATUSES:
        return RecoverySubmission(
            outcome=OUTCOME_REPLAYED,
            reason=REASON_PROC_ACTIVE,
            proc_id=claim.proc_id,
            proc=existing,
            claim=claim,
        )
    if existing is not None:
        return RecoverySubmission(
            outcome=OUTCOME_CONSUMED,
            reason=REASON_PROC_TERMINAL,
            proc_id=claim.proc_id,
            proc=existing,
            claim=claim,
        )
    try:
        verify()
    except RecoveryGuardError as exc:
        return aborted_submission(
            proc_id=claim.proc_id,
            reason=f"guard_refused:{exc}",
            claim=claim,
            diagnostic=str(exc),
        )
    request = build_request(claim)
    submit = submit_proc or _lease_and_submit
    try:
        proc = submit(request)
    except Exception as exc:  # noqa: BLE001 - report conflicts, do not raise.
        replayed = _reread_active_proc(lookup, claim.proc_id)
        if replayed is not None:
            return RecoverySubmission(
                outcome=OUTCOME_REPLAYED,
                reason=f"{REASON_SUBMIT_CONFLICT}:{exc}",
                proc_id=claim.proc_id,
                proc=replayed,
                claim=claim,
                diagnostic=str(exc),
            )
        return aborted_submission(
            proc_id=claim.proc_id,
            reason=f"{REASON_SUBMIT_CONFLICT}:{exc}",
            claim=claim,
            diagnostic=str(exc),
        )
    return RecoverySubmission(
        outcome=OUTCOME_SUBMITTED,
        reason="claim_permit_submitted",
        proc_id=claim.proc_id,
        proc=proc,
        claim=claim,
    )


def _reread_active_proc(
    lookup: Callable[[str], Proc | None], proc_id: str
) -> Proc | None:
    """Return the active proc row after a submit conflict, if there is one."""
    try:
        current = lookup(proc_id)
    except Exception:  # noqa: BLE001 - conflict already reported; stay quiet.
        return None
    if current is not None and current.status in _ACTIVE_STATUSES:
        return current
    return None


def _lease_and_submit(request: ProcSubmitRequest) -> Proc:
    """Submit *request* inside an operational lease with origin axe.

    The lease checkout replaces the placeholder cwd and the claim transfers
    to the acknowledged supervisor, so a restarted host resumes the same
    reservation instead of spawning a duplicate.
    """
    from sase.workspace_provider.lease import (
        acquire_operational_lease,
        submit_via_lease,
    )

    lease_project = request.project or "sase"
    lease = acquire_operational_lease(
        lease_project,
        workflow=RECOVERY_LEASE_WORKFLOW,
        holder=RECOVERY_LEASE_HOLDER,
    )
    return submit_via_lease(request, lease)


def publish_then_submit(
    project: str,
    epic_id: str,
    *,
    close_token: str,
    proc_id: str,
    request_fingerprint: str,
    owner_machine: str,
    publish_claim: PublishClaim | None,
    verify: Callable[[], object],
    build_request: Callable[[RecoveryClaim], ProcSubmitRequest],
    lookup_proc: Callable[[str], Proc | None] | None,
    submit_proc: Callable[[ProcSubmitRequest], Proc] | None,
) -> RecoverySubmission:
    """Publish one claim, require its launch permit, then guard and submit."""
    publish = publish_claim or publish_recovery_claim
    permit = publish(
        project,
        _recovery_claim_request(
            project=project,
            epic_id=epic_id,
            close_token=close_token,
            owner_machine=owner_machine or default_owner_machine(),
            proc_id=proc_id,
            request_fingerprint=request_fingerprint,
        ),
    )
    if not permit.launch_permit or permit.claim is None:
        return aborted_submission(
            proc_id=proc_id,
            reason=f"no_launch_permit:{permit.reason}",
            claim=permit.claim,
            diagnostic=permit.diagnostic,
        )
    return _submit_with_permit(
        claim=permit.claim,
        verify=verify,
        build_request=build_request,
        lookup_proc=lookup_proc,
        submit_proc=submit_proc,
    )
