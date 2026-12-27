#!/usr/bin/env python3
"""Re-arm epic waiters that a reboot killed, once per epic per boot.

A reboot kills every waiting phase and land agent of every open epic. This
host-owned job finds those dead previous-boot waiters, asks the sase-core
re-arm reducer which epics may be relaunched, and submits one durable
``sase bead work <epic> --yes-to-all`` proc per eligible epic and boot
through the shared recovery claim. Bead work re-checks the verdict before it
touches anything, and relaunches the waiters under their original names.

A restart brings back by itself every waiter that SASE knows how to start again
in place. This job is the fallback for older waiters. It leaves an epic alone
while a restart is busy with it, and does not touch it again once a restart
brought any of its agents back or left one to the user.

The first pass only arms a cutoff. Waiters that started before it are
history unless a later pass saw them alive (decision ``cutoff_basis =
observed``). Each re-arm, live-owner skip, and failure posts exactly one
notice. A waiter that died in the current boot, past the cutoff, without a
stop or a user kill, is never relaunched: it gets one crash notice naming
the manual command, unless its epic is re-armed anyway.
``sase axe job run epic_rearm -n`` classifies exactly like a real pass but
writes nothing, and prints the counts.
"""

from __future__ import annotations

import time
from collections.abc import Iterable
from pathlib import Path

from sase.chops.builtin import BuiltinChopRuntime, builtin_chop, run_builtin_chop
from sase.chops.sdk import ChopResultBuilder
from sase.core import process_identity
from sase.core.epic_rearm_facade import (
    EPIC_REARM_WIRE_SCHEMA_VERSION,
    evaluate_epic_rearm,
)
from sase.core.paths import sase_projects_dir
from sase.notification_gates.durability import file_lock
from sase.scripts._epic_rearm_evaluate import evaluate_groups, select_groups
from sase.scripts._epic_rearm_pass import (
    SETTLED_CRASH_NOTICED,
    SETTLED_LIVE_OWNER,
    SETTLED_REARM_ENDED,
    SETTLED_REARM_FAILED,
    SETTLED_REARMED,
    PassCounts,
    RearmPass,
)
from sase.scripts._epic_rearm_scan import WaiterScan, scan_epic_waiters, still_pending
from sase.scripts._epic_rearm_state import (
    STATE_FILENAME,
    EpicRearmState,
    read_state,
)
from sase.scripts._epic_rearm_submit import submit_epic

CHOP_NAME = "epic_rearm"
_PASS_WORK_BUDGET_SECONDS = 30.0
_MAX_SUBMISSIONS_PER_PASS = 3
_LOCK_FILENAME = "epic_rearm.lock"


def _now() -> float:
    return time.time()


def _zero_reason_counts(boot_id: str) -> dict[str, int]:
    """Return every reducer reason at zero, so each summary has every field."""
    report = evaluate_epic_rearm(
        {
            "schema_version": EPIC_REARM_WIRE_SCHEMA_VERSION,
            "current_boot_id": boot_id,
            "cutoff": None,
            "guard": False,
            "epics": [],
        }
    )
    return dict.fromkeys(report.counts, 0)


def _update_observed(run: RearmPass, scan: WaiterScan) -> None:
    """Record live waiters as observed and forget dirs that stopped waiting."""
    observed = run.state.observed
    for key in scan.live_dirs:
        observed.setdefault(key, run.boot_id)
    for key in list(observed):
        if key not in scan.pending_dirs and not still_pending(Path(key)):
            del observed[key]


def _run_pass(runtime: BuiltinChopRuntime, *, dry_run: bool) -> ChopResultBuilder:
    started = time.monotonic()
    counts = PassCounts()
    boot_id = process_identity.current_boot_id()
    state_path = Path(runtime.context.state_dir) / STATE_FILENAME
    state = read_state(state_path)
    counts.armed = state.armed
    if not boot_id:
        return _finish(runtime, counts, reason="no_boot_id", dry_run=dry_run)
    counts.reasons = _zero_reason_counts(boot_id)
    run = RearmPass(
        runtime=runtime,
        dry_run=dry_run,
        boot_id=boot_id,
        now=_now(),
        deadline=started + _PASS_WORK_BUDGET_SECONDS,
        state=state,
        state_path=state_path,
        counts=counts,
    )
    if not state.armed and not dry_run:
        run.state = EpicRearmState(armed_at=run.now, armed_boot_id=boot_id)
        run.persist()
        counts.armed = True
        return _finish(runtime, counts, reason="cutoff_armed", dry_run=dry_run)
    state.drop_other_boots(boot_id)
    projects_dir = sase_projects_dir()
    if not projects_dir.is_dir():
        run.persist()
        return _finish(runtime, counts, reason="no_projects", dry_run=dry_run)
    scan = scan_epic_waiters(
        projects_dir,
        boot_id=boot_id,
        cutoff=state.armed_at,
        observed=frozenset(state.observed),
    )
    counts.add_scan(scan)
    if dry_run:
        observed: Iterable[str] = set(state.observed) | scan.live_dirs
    else:
        _update_observed(run, scan)
        observed = state.observed
    selected, failed_procs = select_groups(run, scan)
    eligible = evaluate_groups(run, selected, failed_procs, observed)
    for group in eligible:
        if dry_run:
            counts.would_submit += 1
        elif run.submissions >= _MAX_SUBMISSIONS_PER_PASS or run.out_of_time():
            counts.deferred += 1
        else:
            submit_epic(run, group)
            run.persist()
    run.persist()
    reason = "budget_exhausted" if run.out_of_time() else None
    if reason is None and not scan.groups:
        reason = "no_dead_waiters"
    return _finish(runtime, counts, reason=reason, dry_run=dry_run)


def _finish(
    runtime: BuiltinChopRuntime,
    counts: PassCounts,
    *,
    reason: str | None,
    dry_run: bool,
) -> ChopResultBuilder:
    for warning in counts.warnings:
        runtime.log.warning(f"[{CHOP_NAME}] {warning}")
    if dry_run and reason is None:
        reason = "dry_run"
    result = runtime.emit_summary(counts.fields(dry_run=dry_run), reason=reason)
    if counts.failed:
        result.status = "check_error"
    return result


@builtin_chop(CHOP_NAME)
def _run(runtime: BuiltinChopRuntime) -> ChopResultBuilder:
    """Run one bounded pass; overlap never produces a second submission."""

    if runtime.context.dry_run:
        return _run_pass(runtime, dry_run=True)
    state_dir = Path(runtime.context.state_dir)
    try:
        with file_lock(state_dir / _LOCK_FILENAME, timeout=0.0):
            return _run_pass(runtime, dry_run=False)
    except Exception as exc:  # lock contention is an intentional skipped tick.
        if getattr(exc, "code", None) == "lock_timeout":
            return _finish(
                runtime, PassCounts(), reason="already_running", dry_run=False
            )
        raise


def main() -> None:
    run_builtin_chop(CHOP_NAME)


if __name__ == "__main__":
    main()


__all__ = [
    "CHOP_NAME",
    "SETTLED_CRASH_NOTICED",
    "SETTLED_LIVE_OWNER",
    "SETTLED_REARMED",
    "SETTLED_REARM_ENDED",
    "SETTLED_REARM_FAILED",
    "_run",
]
