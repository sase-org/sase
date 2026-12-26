"""Idempotent recovery submission for zombie and reboot-killed epics.

This module consumes the published recovery-claim permit from
:mod:`sase.bead.recovery` without changing its identity or cutoff rules, and
submits one stable proc per ``(project, epic, close-token)`` event through an
operational lease with origin ``axe``. The proc executes the normal bead-work
launch path (``sase bead work <epic-id> --yes-to-all``) with an execution-time
guard, so an epic that stopped qualifying after scheduling aborts before any
cleanup or agent spawn.

Two kinds of event share the claim, replay, consumed, and conflict handling:

- **Zombie recovery** (:func:`submit_recovery_launch`) keys the claim by the
  zombie close token and guards with :func:`check_recovery_close_token`. A
  retry with all phases closed launches only the land agent.
- **Re-arm** (:func:`submit_rearm_launch`) keys the claim by
  ``rearm:<boot_id>``, so it fires at most once per epic per boot, and guards
  with :func:`sase.bead.epic_rearm.check_rearm_guard`. It relaunches the
  epic's waiters that a reboot killed, under their original names.

Crash replay never mints a new proc identity: the proc id, request
fingerprint, and concurrency keys are pure functions of the claim key, so a
repeated call after a completed or failed proc returns the consumed row, a
concurrent or restarted call replays the active row, and only a missing row
reaches the store. The bounded ``epic_liveness`` AXE job
(:mod:`sase.scripts.sase_chop_epic_liveness`) is the periodic caller.
"""

from __future__ import annotations

import os
import socket
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any

from sase.bead.recovery import RecoveryPublicationResult, publish_recovery_claim
from sase.bead.zombie import ZombieReport, ZombieVerdict, load_zombie_report
from sase.core.recovery_facade import RecoveryClaim, recovery_claim_key
from sase.procs.models import ACTIVE_PROC_STATUSES, Proc
from sase.procs.request import ProcSubmitRequest
from sase.procs.store import get_proc

SASE_RECOVERY_CLOSE_TOKEN_ENV = "SASE_RECOVERY_CLOSE_TOKEN"
"""Env carrier for the recovery-only expected-close-token guard.

The recovery proc sets this; the ``sase bead work`` entry point converts it
into a :class:`RecoveryLaunchGuard`. Manual runs never set it, so normal
bead-work behavior is unchanged.
"""

SASE_RECOVERY_REARM_BOOT_ID_ENV = "SASE_RECOVERY_REARM_BOOT_ID"
"""Env carrier for the re-arm guard: the boot ID the re-arm was claimed for.

The re-arm proc sets this instead of :data:`SASE_RECOVERY_CLOSE_TOKEN_ENV`.
A run that carries both refuses to launch.
"""

SASE_RECOVERY_PROJECT_ENV = "SASE_RECOVERY_PROJECT"
"""Env carrier for the project key the claim was published under.

Both proc kinds set it beside their guard. The proc runs in a leased checkout
of the epic's own project, where bead routing finds the epic locally and never
names a project, so the guard would otherwise not know which one to verify.
"""

RECOVERY_GUARD_KIND_ZOMBIE = "zombie"
RECOVERY_GUARD_KIND_REARM = "rearm"

RECOVERY_PROC_ORIGIN = "axe"
RECOVERY_LEASE_WORKFLOW = "epic-recovery"
RECOVERY_LEASE_HOLDER = "epic-recovery"
RECOVERY_PROC_TAGS = ("epic-recovery",)
REARM_PROC_TAGS = ("epic-recovery", "epic-rearm")
REARM_CLOSE_TOKEN_PREFIX = "rearm:"

OUTCOME_SUBMITTED = "submitted"
OUTCOME_REPLAYED = "replayed"
OUTCOME_CONSUMED = "consumed"
OUTCOME_ABORTED = "aborted"

REASON_PROC_ACTIVE = "proc_already_active"
REASON_PROC_TERMINAL = "proc_already_terminal"
REASON_SUBMIT_CONFLICT = "submit_conflict"
REASON_UNSUPPORTED_CORE = "unsupported_core_binding"
REASON_PROC_LOOKUP_FAILED = "proc_lookup_failed"
REASON_NO_BOOT_ID = "no_boot_id"

_ACTIVE_STATUSES = ACTIVE_PROC_STATUSES


class RecoveryGuardError(RuntimeError):
    """A recovery or re-arm guard refused submission or launch."""


@dataclass(frozen=True, slots=True)
class RecoveryLaunchGuard:
    """Execution-time guard for one recovery or re-arm launch.

    ``project`` is the durable project identity. ``kind`` picks the check:

    - ``zombie``: ``expected_close_token`` is the close event the recovery
      claim was published for. The guard passes only while the shared zombie
      predicate still reports the epic as an eligible zombie with that exact
      token.
    - ``rearm``: ``rearm_boot_id`` is the boot the re-arm was claimed for. The
      guard passes only while that is still the current boot and the re-arm
      reducer, in guard mode, still returns ``rearm`` for the epic.
    """

    project: str
    expected_close_token: str = ""
    kind: str = RECOVERY_GUARD_KIND_ZOMBIE
    rearm_boot_id: str = ""


@dataclass(frozen=True, slots=True)
class RecoverySubmission:
    """Outcome of one recovery submission attempt.

    ``outcome`` is ``submitted`` (fresh proc), ``replayed`` (the existing
    active proc for this token), ``consumed`` (the token already has a
    terminal proc; never relaunched), or ``aborted`` (no proc touched).
    ``proc`` is the submitted, replayed, or consumed row when known.
    """

    outcome: str
    reason: str
    proc_id: str
    proc: Proc | None = None
    claim: RecoveryClaim | None = None
    diagnostic: str | None = None


def default_owner_machine() -> str:
    """Return this host's stable recovery-claim owner identity."""
    try:
        from sase.config.core import get_machine_name
    except Exception:  # noqa: BLE001 - config must never block a guard read.
        get_machine_name = None  # type: ignore[assignment]
    if get_machine_name is not None:
        try:
            configured = get_machine_name()
        except Exception:  # noqa: BLE001 - fall back to the hostname.
            configured = None
        if isinstance(configured, str) and configured.strip():
            return configured.strip()
    return socket.gethostname().split(".", 1)[0].strip() or "local"


def _recovery_proc_id(project_id: str, epic_id: str, close_token: str) -> str:
    """Return the deterministic proc id for one recovery event."""
    return f"epic-recovery-{recovery_claim_key(project_id, epic_id, close_token)}"


def _recovery_request_fingerprint(
    project_id: str, epic_id: str, close_token: str
) -> str:
    """Return the deterministic request fingerprint for one recovery event."""
    return f"epic-recovery:{recovery_claim_key(project_id, epic_id, close_token)}"


def _recovery_concurrency_keys(
    project_id: str, epic_id: str, close_token: str
) -> tuple[str, ...]:
    """Return the concurrency keys serializing one recovery event."""
    return (f"epic-recovery:{project_id}:{epic_id}:{close_token}",)


def _rearm_close_token(boot_id: str) -> str:
    """Return the claim close token for re-arming an epic in *boot_id*."""
    return f"{REARM_CLOSE_TOKEN_PREFIX}{boot_id}"


def _rearm_proc_id(project_id: str, epic_id: str, boot_id: str) -> str:
    """Return the deterministic proc id for one (epic, boot) re-arm."""
    key = recovery_claim_key(project_id, epic_id, _rearm_close_token(boot_id))
    return f"epic-rearm-{key}"


def _rearm_request_fingerprint(project_id: str, epic_id: str, boot_id: str) -> str:
    """Return the deterministic request fingerprint for one re-arm."""
    key = recovery_claim_key(project_id, epic_id, _rearm_close_token(boot_id))
    return f"epic-rearm:{key}"


def _rearm_concurrency_keys(
    project_id: str, epic_id: str, boot_id: str
) -> tuple[str, ...]:
    """Return the concurrency keys serializing one (epic, boot) re-arm."""
    return (f"epic-rearm:{project_id}:{epic_id}:{boot_id}",)


def claim_replays_under(project: str, claim: RecoveryClaim) -> bool:
    """Return whether *project*'s own request for this event matches *claim*.

    A claim moved to *project* must not match. If it did, the owner would
    count as the winner again and could launch the consumed recovery twice.
    """
    epic_id, token = claim.epic_id, claim.close_token
    if token.startswith(REARM_CLOSE_TOKEN_PREFIX):
        boot_id = token.removeprefix(REARM_CLOSE_TOKEN_PREFIX)
        own = (
            _rearm_proc_id(project, epic_id, boot_id),
            _rearm_request_fingerprint(project, epic_id, boot_id),
        )
    else:
        own = (
            _recovery_proc_id(project, epic_id, token),
            _recovery_request_fingerprint(project, epic_id, token),
        )
    return (claim.proc_id, claim.request_fingerprint) == own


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
    resolved_proc_id = proc_id or _recovery_proc_id(project, epic_id, close_token)
    return {
        "project_id": project,
        "epic_id": epic_id,
        "close_token": close_token,
        "owner_machine": owner_machine or default_owner_machine(),
        "proc_id": resolved_proc_id,
        "request_fingerprint": request_fingerprint
        or _recovery_request_fingerprint(project, epic_id, close_token),
    }


def _recovery_proc_request(
    *,
    project: str,
    epic_id: str,
    close_token: str,
    proc_id: str = "",
    request_fingerprint: str = "",
) -> ProcSubmitRequest:
    """Build the stable leased proc request for one recovery event.

    Execution reaches :func:`launch_epic_bead_work
    <sase.bead.cli_work_handler_launch.launch_epic_bead_work>` for the
    existing epic bead id — never a plan-file helper — with the close token
    carried for the execution-time guard.
    """
    from sase.dev_update.code_swap_lock import guarded_exec_argv

    resolved_proc_id = proc_id or _recovery_proc_id(project, epic_id, close_token)
    resolved_fingerprint = request_fingerprint or _recovery_request_fingerprint(
        project, epic_id, close_token
    )
    logical_argv = ["sase", "bead", "work", epic_id, "--yes-to-all"]
    return ProcSubmitRequest(
        argv=guarded_exec_argv(logical_argv),
        command=logical_argv,
        label=f"Epic recovery · {epic_id}",
        cwd=".",
        origin=RECOVERY_PROC_ORIGIN,
        project=project,
        proc_id=resolved_proc_id,
        concurrency_keys=list(
            _recovery_concurrency_keys(project, epic_id, close_token)
        ),
        request_fingerprint=resolved_fingerprint,
        tags=list(RECOVERY_PROC_TAGS),
        env={
            SASE_RECOVERY_CLOSE_TOKEN_ENV: close_token,
            SASE_RECOVERY_PROJECT_ENV: project,
        },
    )


def _rearm_proc_request(
    *,
    project: str,
    epic_id: str,
    boot_id: str,
    proc_id: str = "",
    request_fingerprint: str = "",
) -> ProcSubmitRequest:
    """Build the stable leased proc request for one (epic, boot) re-arm.

    The argv is the same ``sase bead work <epic> --yes-to-all`` that zombie
    recovery runs, so bead work relaunches the dead waiters under their
    original forced-reuse names. Only the guard carrier differs.
    """
    from sase.dev_update.code_swap_lock import guarded_exec_argv

    resolved_proc_id = proc_id or _rearm_proc_id(project, epic_id, boot_id)
    resolved_fingerprint = request_fingerprint or _rearm_request_fingerprint(
        project, epic_id, boot_id
    )
    logical_argv = ["sase", "bead", "work", epic_id, "--yes-to-all"]
    return ProcSubmitRequest(
        argv=guarded_exec_argv(logical_argv),
        command=logical_argv,
        label=f"Epic re-arm · {epic_id}",
        cwd=".",
        origin=RECOVERY_PROC_ORIGIN,
        project=project,
        proc_id=resolved_proc_id,
        concurrency_keys=list(_rearm_concurrency_keys(project, epic_id, boot_id)),
        request_fingerprint=resolved_fingerprint,
        tags=list(REARM_PROC_TAGS),
        env={
            SASE_RECOVERY_REARM_BOOT_ID_ENV: boot_id,
            SASE_RECOVERY_PROJECT_ENV: project,
        },
    )


def recovery_guard_from_env(
    routed_project: str | None,
    *,
    checkout_project: Callable[[], str | None] | None = None,
) -> RecoveryLaunchGuard | None:
    """Build the execution-time guard from the proc env carriers.

    Returns ``None`` for ordinary runs that set neither guard carrier, so
    manual bead-work behavior is unchanged. Both guard carriers set at once
    fail closed instead of launching unguarded.

    The project identity is the claim's key from ``SASE_RECOVERY_PROJECT`` or
    *routed_project*, the key cross-project routing selected. A guarded run
    with neither, or with two that disagree, is refused. Routing names no
    project when the epic is in the local store; the caller then passes
    *checkout_project*, which names the project of the current checkout, and a
    different answer from it is refused too. It is called only for guarded
    runs and may return ``None`` when it cannot tell.
    """
    token = os.environ.get(SASE_RECOVERY_CLOSE_TOKEN_ENV, "").strip()
    boot_id = os.environ.get(SASE_RECOVERY_REARM_BOOT_ID_ENV, "").strip()
    if not token and not boot_id:
        return None
    if token and boot_id:
        raise RecoveryGuardError(
            f"both {SASE_RECOVERY_CLOSE_TOKEN_ENV} and "
            f"{SASE_RECOVERY_REARM_BOOT_ID_ENV} are set; refusing the launch "
            "instead of guessing which guard applies"
        )
    claimed = os.environ.get(SASE_RECOVERY_PROJECT_ENV, "").strip()
    routed = (routed_project or "").strip()
    resolved_project = claimed or routed
    if not resolved_project:
        carrier = "recovery close-token" if token else "re-arm boot"
        raise RecoveryGuardError(
            f"{carrier} guard is set but the project identity is "
            "unknown; refusing the launch instead of running unguarded"
        )
    if routed and routed != resolved_project:
        raise RecoveryGuardError(
            f"the recovery claim is for project {claimed!r} but the epic is "
            f"routed to {routed!r}; refusing the launch"
        )
    checkout = ((checkout_project() if checkout_project else None) or "").strip()
    if checkout and checkout != resolved_project:
        raise RecoveryGuardError(
            f"the recovery claim is for project {resolved_project!r} but this "
            f"checkout belongs to {checkout!r}; refusing the launch"
        )
    if boot_id:
        return RecoveryLaunchGuard(
            project=resolved_project,
            kind=RECOVERY_GUARD_KIND_REARM,
            rearm_boot_id=boot_id,
        )
    return RecoveryLaunchGuard(project=resolved_project, expected_close_token=token)


def check_recovery_close_token(
    project: str,
    epic_id: str,
    expected_close_token: str,
    *,
    load_report: Callable[[str], ZombieReport] | None = None,
) -> ZombieVerdict:
    """Re-verify one epic against the shared zombie predicate.

    Returns the matching verdict when the epic is still an eligible zombie
    with exactly *expected_close_token*. Raises :class:`RecoveryGuardError`
    when the report failed, the epic has no zombie row, it is no longer
    eligible (reopened child, live owner, unknown evidence), or the token
    changed (a later close event superseded the claim), or a person canceled
    a bead above the epic. Python never
    re-implements the predicate: the verdict comes from the shared core
    evaluation through :func:`load_zombie_report
    <sase.bead.zombie.load_zombie_report>`.
    """
    from sase.agent.bead_cancel import canceled_work

    canceled = canceled_work(project, epic_id)
    if canceled is not None:
        raise RecoveryGuardError(f"recovery guard refused {epic_id}: {canceled.reason}")
    loader = load_report or load_zombie_report
    report = loader(project)
    if report.collection_failed:
        raise RecoveryGuardError(
            f"recovery guard cannot verify {epic_id}: "
            f"{report.failure_reason or 'zombie report collection failed'}"
        )
    row = next(
        (verdict for verdict in report.report.rows if verdict.plan_id == epic_id),
        None,
    )
    if row is None:
        raise RecoveryGuardError(
            f"recovery guard refused {epic_id}: no zombie-plan row for the epic"
        )
    if row.state != "zombie" or not row.recovery_eligible:
        detail = row.recovery_reason or row.unknown_reason or row.state
        raise RecoveryGuardError(
            f"recovery guard refused {epic_id}: epic is no longer an eligible "
            f"zombie ({detail})"
        )
    if not row.close_token or row.close_token != expected_close_token:
        raise RecoveryGuardError(
            f"recovery guard refused {epic_id}: close token changed "
            f"(expected {expected_close_token!r}, "
            f"now {row.close_token!r}); a child reopened or a later close "
            "event superseded the claim"
        )
    return row


def _aborted(
    *,
    proc_id: str,
    reason: str,
    claim: RecoveryClaim | None = None,
    diagnostic: str | None = None,
) -> RecoverySubmission:
    return RecoverySubmission(
        outcome=OUTCOME_ABORTED,
        reason=reason,
        proc_id=proc_id,
        claim=claim,
        diagnostic=diagnostic,
    )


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
        return _aborted(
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
        return _aborted(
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
        return _aborted(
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


type _PublishClaim = Callable[[str, Mapping[str, Any]], RecoveryPublicationResult]


def _publish_then_submit(
    project: str,
    epic_id: str,
    *,
    close_token: str,
    proc_id: str,
    request_fingerprint: str,
    owner_machine: str,
    publish_claim: _PublishClaim | None,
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
        return _aborted(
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


def submit_recovery_launch(
    project: str,
    epic_id: str,
    *,
    close_token: str,
    owner_machine: str = "",
    publish_claim: _PublishClaim | None = None,
    lookup_proc: Callable[[str], Proc | None] | None = None,
    load_report: Callable[[str], ZombieReport] | None = None,
    submit_proc: Callable[[ProcSubmitRequest], Proc] | None = None,
) -> RecoverySubmission:
    """Publish the recovery claim, then submit or replay the stable proc.

    This is the scheduler-facing entry: it publishes through the
    machine-owned store, requires the launch permit, rechecks the shared
    zombie predicate immediately before submission, and submits the stable
    proc through an operational lease. A missing permit, a failed guard, an
    active row, or a terminal row all return without spawning: the first two
    abort, the active row replays, and the terminal row stays consumed.
    """
    try:
        proc_id = _recovery_proc_id(project, epic_id, close_token)
        fingerprint = _recovery_request_fingerprint(project, epic_id, close_token)
    except RuntimeError as exc:
        return RecoverySubmission(
            outcome=OUTCOME_ABORTED,
            reason=REASON_UNSUPPORTED_CORE,
            proc_id="",
            diagnostic=str(exc),
        )
    return _publish_then_submit(
        project,
        epic_id,
        close_token=close_token,
        proc_id=proc_id,
        request_fingerprint=fingerprint,
        owner_machine=owner_machine,
        publish_claim=publish_claim,
        verify=lambda: check_recovery_close_token(
            project, epic_id, close_token, load_report=load_report
        ),
        build_request=lambda claim: _recovery_proc_request(
            project=project,
            epic_id=epic_id,
            close_token=close_token,
            proc_id=claim.proc_id,
            request_fingerprint=claim.request_fingerprint,
        ),
        lookup_proc=lookup_proc,
        submit_proc=submit_proc,
    )


def _default_rearm_verify(project: str, epic_id: str, boot_id: str) -> object:
    from sase.bead.epic_rearm import check_rearm_guard

    return check_rearm_guard(project, epic_id, boot_id)


def submit_rearm_launch(
    project: str,
    epic_id: str,
    *,
    boot_id: str,
    owner_machine: str = "",
    publish_claim: _PublishClaim | None = None,
    lookup_proc: Callable[[str], Proc | None] | None = None,
    verify: Callable[[str, str, str], object] | None = None,
    submit_proc: Callable[[ProcSubmitRequest], Proc] | None = None,
) -> RecoverySubmission:
    """Publish the (epic, boot) re-arm claim, then submit or replay its proc.

    The claim's close token is ``rearm:<boot_id>``, so a second call for the
    same epic and boot never submits again: it replays the active row or
    returns the consumed terminal row. Immediately before a fresh submission
    *verify* (default :func:`sase.bead.epic_rearm.check_rearm_guard`)
    re-checks the epic and raises :class:`RecoveryGuardError` to abort. The
    submitted proc carries ``SASE_RECOVERY_REARM_BOOT_ID`` so bead work runs
    the same guard again before any cleanup or launch.
    """
    resolved_boot = (boot_id or "").strip()
    if not resolved_boot:
        return _aborted(
            proc_id="",
            reason=REASON_NO_BOOT_ID,
            diagnostic="re-arm needs the current boot ID; none was given",
        )
    try:
        proc_id = _rearm_proc_id(project, epic_id, resolved_boot)
        fingerprint = _rearm_request_fingerprint(project, epic_id, resolved_boot)
    except RuntimeError as exc:
        return _aborted(proc_id="", reason=REASON_UNSUPPORTED_CORE, diagnostic=str(exc))
    check = verify or _default_rearm_verify
    return _publish_then_submit(
        project,
        epic_id,
        close_token=_rearm_close_token(resolved_boot),
        proc_id=proc_id,
        request_fingerprint=fingerprint,
        owner_machine=owner_machine,
        publish_claim=publish_claim,
        verify=lambda: check(project, epic_id, resolved_boot),
        build_request=lambda claim: _rearm_proc_request(
            project=project,
            epic_id=epic_id,
            boot_id=resolved_boot,
            proc_id=claim.proc_id,
            request_fingerprint=claim.request_fingerprint,
        ),
        lookup_proc=lookup_proc,
        submit_proc=submit_proc,
    )


__all__ = [
    "OUTCOME_ABORTED",
    "OUTCOME_CONSUMED",
    "OUTCOME_REPLAYED",
    "OUTCOME_SUBMITTED",
    "REARM_CLOSE_TOKEN_PREFIX",
    "REARM_PROC_TAGS",
    "REASON_NO_BOOT_ID",
    "REASON_PROC_ACTIVE",
    "REASON_PROC_LOOKUP_FAILED",
    "REASON_PROC_TERMINAL",
    "REASON_SUBMIT_CONFLICT",
    "REASON_UNSUPPORTED_CORE",
    "RECOVERY_GUARD_KIND_REARM",
    "RECOVERY_GUARD_KIND_ZOMBIE",
    "RECOVERY_LEASE_HOLDER",
    "RECOVERY_LEASE_WORKFLOW",
    "RECOVERY_PROC_ORIGIN",
    "RECOVERY_PROC_TAGS",
    "SASE_RECOVERY_CLOSE_TOKEN_ENV",
    "SASE_RECOVERY_PROJECT_ENV",
    "SASE_RECOVERY_REARM_BOOT_ID_ENV",
    "RecoveryGuardError",
    "RecoveryLaunchGuard",
    "RecoverySubmission",
    "check_recovery_close_token",
    "claim_replays_under",
    "default_owner_machine",
    "recovery_guard_from_env",
    "submit_rearm_launch",
    "submit_recovery_launch",
]
