"""Re-arm and failure outcomes the ``epic_rearm`` job records for an epic.

Both the evaluation of settled re-arms and a new submission end in one of
these, so each posts its notice at most once per epic and boot.
"""

from __future__ import annotations

from sase.scripts._epic_rearm_notices import (
    failure_dedup_key,
    post_failure_notice,
    post_rearm_notice,
    rearm_dedup_key,
)
from sase.scripts._epic_rearm_pass import SETTLED_REARM_FAILED, RearmPass
from sase.scripts._epic_rearm_scan import EpicGroup
from sase.scripts._epic_rearm_state import EpicSettlement


def slot_names(run: RearmPass, group: EpicGroup) -> list[str]:
    """Return the re-armed agent names, else the dead waiters' names."""
    verdict = run.verdicts.get(run.key(group))
    if verdict is not None and verdict.rearm_slots:
        return sorted(verdict.rearm_slots)
    return sorted(group.names)


def post_rearm(run: RearmPass, group: EpicGroup, settlement: EpicSettlement) -> None:
    """Post the re-arm notice for a settled re-arm, once."""
    run.notify(
        rearm_dedup_key(group.project, group.epic_id, run.boot_id),
        post_rearm_notice,
        run.notice_target(group),
        slots=slot_names(run, group),
        proc_id=settlement.proc_id,
    )


def fail_epic(run: RearmPass, group: EpicGroup, reason: str) -> None:
    """Count one failure, post its notice once, and settle the epic."""
    run.counts.failed += 1
    run.counts.warnings.append(f"{group.project}/{group.epic_id}: {reason}")
    run.notify(
        failure_dedup_key(group.project, group.epic_id, run.boot_id),
        post_failure_notice,
        run.notice_target(group),
        reason=reason,
    )
    if not run.dry_run:
        run.settle(group, SETTLED_REARM_FAILED)
