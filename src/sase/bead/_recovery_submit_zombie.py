"""Zombie recovery: one stable proc per ``(project, epic, close-token)`` event.

The claim is keyed by the zombie close token and guarded by
:func:`~sase.bead._recovery_submit_guard.check_recovery_close_token`. A retry
with all phases closed launches only the land agent.
"""

from __future__ import annotations

from collections.abc import Callable

from sase.bead._recovery_submit_guard import check_recovery_close_token
from sase.bead._recovery_submit_identity import (
    recovery_proc_id,
    recovery_request_fingerprint,
)
from sase.bead._recovery_submit_permit import PublishClaim, publish_then_submit
from sase.bead._recovery_submit_types import (
    OUTCOME_ABORTED,
    REASON_UNSUPPORTED_CORE,
    RECOVERY_PROC_ORIGIN,
    RECOVERY_PROC_TAGS,
    SASE_RECOVERY_CLOSE_TOKEN_ENV,
    SASE_RECOVERY_PROJECT_ENV,
    RecoverySubmission,
)
from sase.bead.zombie import ZombieReport
from sase.procs.models import Proc
from sase.procs.request import ProcSubmitRequest


def _recovery_concurrency_keys(
    project_id: str, epic_id: str, close_token: str
) -> tuple[str, ...]:
    """Return the concurrency keys serializing one recovery event."""
    return (f"epic-recovery:{project_id}:{epic_id}:{close_token}",)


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
    from sase.bead.recovery_queue import recovery_work_argv
    from sase.dev_update.code_swap_lock import guarded_exec_argv

    resolved_proc_id = proc_id or recovery_proc_id(project, epic_id, close_token)
    resolved_fingerprint = request_fingerprint or recovery_request_fingerprint(
        project, epic_id, close_token
    )
    logical_argv = recovery_work_argv(project, epic_id)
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


def submit_recovery_launch(
    project: str,
    epic_id: str,
    *,
    close_token: str,
    owner_machine: str = "",
    publish_claim: PublishClaim | None = None,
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
        proc_id = recovery_proc_id(project, epic_id, close_token)
        fingerprint = recovery_request_fingerprint(project, epic_id, close_token)
    except RuntimeError as exc:
        return RecoverySubmission(
            outcome=OUTCOME_ABORTED,
            reason=REASON_UNSUPPORTED_CORE,
            proc_id="",
            diagnostic=str(exc),
        )
    return publish_then_submit(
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
