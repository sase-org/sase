"""Re-arm: one stable proc per ``(project, epic, boot)``.

The claim is keyed by ``rearm:<boot_id>``, so it fires at most once per epic
per boot, and is guarded by :func:`sase.bead.epic_rearm.check_rearm_guard`. It
relaunches the epic's waiters that a reboot killed, under their original names.
"""

from __future__ import annotations

from collections.abc import Callable

from sase.bead._recovery_submit_identity import (
    rearm_close_token,
    rearm_proc_id,
    rearm_request_fingerprint,
)
from sase.bead._recovery_submit_permit import PublishClaim, publish_then_submit
from sase.bead._recovery_submit_types import (
    REARM_PROC_TAGS,
    REASON_NO_BOOT_ID,
    REASON_UNSUPPORTED_CORE,
    RECOVERY_PROC_ORIGIN,
    SASE_RECOVERY_PROJECT_ENV,
    SASE_RECOVERY_REARM_BOOT_ID_ENV,
    RecoverySubmission,
    aborted_submission,
)
from sase.procs.models import Proc
from sase.procs.request import ProcSubmitRequest


def _rearm_concurrency_keys(
    project_id: str, epic_id: str, boot_id: str
) -> tuple[str, ...]:
    """Return the concurrency keys serializing one (epic, boot) re-arm."""
    return (f"epic-rearm:{project_id}:{epic_id}:{boot_id}",)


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
    original forced-reuse names. Both keep the queue flags of the launch that
    created the epic. Only the guard carrier differs.
    """
    from sase.bead.recovery_queue import recovery_work_argv
    from sase.dev_update.code_swap_lock import guarded_exec_argv

    resolved_proc_id = proc_id or rearm_proc_id(project, epic_id, boot_id)
    resolved_fingerprint = request_fingerprint or rearm_request_fingerprint(
        project, epic_id, boot_id
    )
    logical_argv = recovery_work_argv(project, epic_id)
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


def _default_rearm_verify(project: str, epic_id: str, boot_id: str) -> object:
    from sase.bead.epic_rearm import check_rearm_guard

    return check_rearm_guard(project, epic_id, boot_id)


def submit_rearm_launch(
    project: str,
    epic_id: str,
    *,
    boot_id: str,
    owner_machine: str = "",
    publish_claim: PublishClaim | None = None,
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
        return aborted_submission(
            proc_id="",
            reason=REASON_NO_BOOT_ID,
            diagnostic="re-arm needs the current boot ID; none was given",
        )
    try:
        proc_id = rearm_proc_id(project, epic_id, resolved_boot)
        fingerprint = rearm_request_fingerprint(project, epic_id, resolved_boot)
    except RuntimeError as exc:
        return aborted_submission(
            proc_id="", reason=REASON_UNSUPPORTED_CORE, diagnostic=str(exc)
        )
    check = verify or _default_rearm_verify
    return publish_then_submit(
        project,
        epic_id,
        close_token=rearm_close_token(resolved_boot),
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
