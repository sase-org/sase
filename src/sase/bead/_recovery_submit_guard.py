"""The execution-time guards of a recovery or re-arm launch.

The recovery proc carries its guard in the environment. ``sase bead work``
rebuilds it here, and a launch that no longer qualifies is refused before any
cleanup or agent spawn.
"""

from __future__ import annotations

import os
from collections.abc import Callable

from sase.bead._recovery_submit_types import (
    RECOVERY_GUARD_KIND_REARM,
    SASE_RECOVERY_CLOSE_TOKEN_ENV,
    SASE_RECOVERY_PROJECT_ENV,
    SASE_RECOVERY_REARM_BOOT_ID_ENV,
    RecoveryGuardError,
    RecoveryLaunchGuard,
)
from sase.bead.zombie import ZombieReport, ZombieVerdict, load_zombie_report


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
