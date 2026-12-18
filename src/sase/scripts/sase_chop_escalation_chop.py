#!/usr/bin/env python3
"""Reconcile escalation incidents and recover eligible stranded leaves."""

from __future__ import annotations

from pathlib import Path
import time

from sase.agent.escalation_ledger import (
    arm_strand_rollout_cutoff,
    eligibility_ledger_view,
)
from sase.agent.escalation_strand_facts import strand_eligibility
from sase.bead.cross_project import BeadStoreSnapshot, enabled_project_store_snapshots
from sase.bead.stranded_facts import collect_stranded_work_input
from sase.chops.builtin import BuiltinChopRuntime, builtin_chop, run_builtin_chop
from sase.chops.sdk import ChopResultBuilder
from sase.config import get_escalation_config
from sase.notification_gates.durability import file_lock
from sase.core.stranded_work_facade import reduce_stranded_work
from sase.scripts._escalation_chop_common import Counts
from sase.scripts._escalation_chop_reconcile import reconcile_incidents
from sase.scripts._escalation_chop_state import (
    STATE_FILENAME,
    EscalationChopCursor,
    read_cursor,
    rotate_after,
    rotate_to,
    write_cursor,
)
from sase.scripts._escalation_chop_strand import forward_restranded, reserve_and_launch

_TERMINAL_STATES = frozenset(
    {"failed", "resolved", "forwarded", "cancelled", "fail_open"}
)
_NON_STRAND_RESERVED_TRIGGERS = frozenset(
    {"question", "tale_plan", "epic_plan", "legend_plan", "voluntary"}
)

CHOP_NAME = "escalation_chop"
_PASS_WORK_BUDGET_SECONDS = 30.0
_LOCK_FILENAME = "escalation_chop.lock"


def _project_key(snapshot: BeadStoreSnapshot) -> str:
    return snapshot.origin.project_key


def _persist_cursor(path: Path, cursor: EscalationChopCursor, counts: Counts) -> None:
    try:
        write_cursor(path, cursor)
    except Exception as exc:  # noqa: BLE001 - next pass safely restarts fairly.
        counts.warnings.append(f"failed to persist escalation cursor: {exc}")


def _run_locked(runtime: BuiltinChopRuntime) -> ChopResultBuilder:
    deadline = time.monotonic() + _PASS_WORK_BUDGET_SECONDS
    now = time.time()
    counts = Counts()
    cursor_path = Path(runtime.context.state_dir) / STATE_FILENAME
    cursor = read_cursor(cursor_path)
    reconcile_incidents(now=now, deadline=deadline, counts=counts, cursor=cursor)
    _persist_cursor(cursor_path, cursor, counts)
    config = get_escalation_config()
    if counts.submission_attempts:
        _persist_cursor(cursor_path, cursor, counts)
        reason = "incident_replayed" if counts.submitted else "submission_attempted"
        return _finish(runtime, counts, reason=reason)
    if not config.strand_chop_enabled:
        return _finish(runtime, counts, reason="strand_recovery_disabled")

    try:
        snapshots = sorted(enabled_project_store_snapshots(), key=_project_key)
    except Exception as exc:  # noqa: BLE001 - incident reconciliation already ran.
        counts.errors += 1
        counts.warnings.append(f"project enumeration failed: {exc}")
        return _finish(runtime, counts, reason="project_enumeration_failed")
    snapshots = rotate_to(snapshots, cursor.next_project, item_key=_project_key)
    counts.projects = len(snapshots)
    if not snapshots:
        return _finish(runtime, counts, reason="no_enabled_projects")

    cutoffs: dict[str, float] = {}
    newly_armed = False
    for snapshot in snapshots:
        project = _project_key(snapshot)
        try:
            cutoff, armed = arm_strand_rollout_cutoff(project, now=now)
            cutoffs[project] = cutoff
            if armed:
                newly_armed = True
        except Exception as exc:  # noqa: BLE001 - fail closed for this project's rollout.
            counts.errors += 1
            counts.warnings.append(f"{project}: rollout cutoff failed: {exc}")
    if newly_armed:
        cursor.next_project = _project_key(snapshots[0])
        _persist_cursor(cursor_path, cursor, counts)
        return _finish(runtime, counts, reason="rollout_cutoff_armed")

    ledger = eligibility_ledger_view()
    submitted = False
    for index, snapshot in enumerate(snapshots):
        project = _project_key(snapshot)
        if time.monotonic() >= deadline:
            counts.deferred += 1
            cursor.next_project = project
            _persist_cursor(cursor_path, cursor, counts)
            return _finish(runtime, counts, reason="budget_exhausted")
        try:
            facts = collect_stranded_work_input(project, now=now)
            report = reduce_stranded_work(facts)
        except Exception as exc:  # noqa: BLE001 - isolate project store failures.
            counts.errors += 1
            counts.warnings.append(f"{project}: stranded-work collection failed: {exc}")
            continue
        verdicts = sorted(
            (item for item in report.verdicts if item.state == "stranded"),
            key=lambda item: item.bead_id,
        )
        verdicts = rotate_after(
            verdicts,
            cursor.candidate_after.get(project),
            item_key=lambda item: item.bead_id,
        )
        for verdict in verdicts:
            if time.monotonic() >= deadline:
                counts.deferred += 1
                break
            counts.examined += 1
            cursor.candidate_after[project] = verdict.bead_id
            try:
                if forward_restranded(verdict, counts=counts):
                    continue
                result, strand_facts = strand_eligibility(
                    project,
                    verdict,
                    now=now,
                    rollout_cutoff=cutoffs.get(project, now),
                    ledger=ledger,
                )
                if result is None or strand_facts is None:
                    counts.skipped += 1
                    counts.warnings.append(
                        f"{project}/{verdict.bead_id}: last-turn artifacts unavailable"
                    )
                    continue
                if not result.get("eligible"):
                    counts.skipped += 1
                    continue
                counts.eligible += 1
                submitted = reserve_and_launch(
                    project,
                    verdict,
                    result,
                    strand_facts,
                    counts=counts,
                    now=now,
                )
            except Exception as exc:  # noqa: BLE001 - isolate one leaf.
                counts.errors += 1
                counts.warnings.append(
                    f"{project}/{verdict.bead_id}: strand evaluation failed: {exc}"
                )
            _persist_cursor(cursor_path, cursor, counts)
            if submitted or counts.submission_attempts:
                submitted = True
                break
        next_index = (index + 1) % len(snapshots)
        cursor.next_project = _project_key(snapshots[next_index])
        _persist_cursor(cursor_path, cursor, counts)
        if submitted:
            break
    completion_reason: str | None = (
        "submission_created"
        if counts.submitted
        else "submission_attempted"
        if submitted
        else None
    )
    if time.monotonic() >= deadline:
        completion_reason = "budget_exhausted"
    return _finish(runtime, counts, reason=completion_reason)


def _finish(
    runtime: BuiltinChopRuntime,
    counts: Counts,
    *,
    reason: str | None,
) -> ChopResultBuilder:
    for warning in counts.warnings:
        runtime.log.warning(f"[{CHOP_NAME}] {warning}")
    result = runtime.emit_summary(counts.fields(), reason=reason)
    if counts.errors:
        result.status = "check_error"
    return result


@builtin_chop(CHOP_NAME)
def _run(runtime: BuiltinChopRuntime) -> ChopResultBuilder:
    """Run one bounded fair pass; overlap never submits duplicate work."""
    if runtime.context.dry_run:
        return _finish(runtime, Counts(), reason="dry_run")
    state_dir = Path(runtime.context.state_dir)
    try:
        with file_lock(state_dir / _LOCK_FILENAME, timeout=0.0):
            return _run_locked(runtime)
    except Exception as exc:  # lock contention is an intentional skipped tick.
        if getattr(exc, "code", None) == "lock_timeout":
            return _finish(runtime, Counts(), reason="already_running")
        raise


def main() -> None:
    run_builtin_chop(CHOP_NAME)


if __name__ == "__main__":
    main()


__all__ = ["CHOP_NAME", "_run"]
