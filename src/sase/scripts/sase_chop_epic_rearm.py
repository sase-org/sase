#!/usr/bin/env python3
"""Re-arm epic waiters that a reboot killed, once per epic per boot.

A reboot kills every waiting phase and land agent of every open epic. This
host-owned job finds those dead previous-boot waiters, asks the sase-core
re-arm reducer which epics may be relaunched, and submits one durable
``sase bead work <epic> --yes-to-all`` proc per eligible epic and boot
through the shared recovery claim. Bead work re-checks the verdict before it
touches anything, and relaunches the waiters under their original names.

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
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import TYPE_CHECKING

from sase.bead.epic_rearm import evaluate_rearm
from sase.bead.recovery_submit import (
    OUTCOME_ABORTED,
    OUTCOME_CONSUMED,
    OUTCOME_REPLAYED,
    OUTCOME_SUBMITTED,
    RecoverySubmission,
    default_owner_machine,
    submit_rearm_launch,
)
from sase.chops.builtin import BuiltinChopRuntime, builtin_chop, run_builtin_chop
from sase.chops.sdk import ChopResultBuilder, SummaryValue
from sase.core import process_identity
from sase.core.epic_rearm_facade import (
    EPIC_REARM_ACTION_NOTIFY_LIVE_OWNER,
    EPIC_REARM_ACTION_REARM,
    EPIC_REARM_WIRE_SCHEMA_VERSION,
    EpicRearmCrashedSlot,
    EpicRearmVerdict,
    evaluate_epic_rearm,
)
from sase.core.paths import sase_projects_dir
from sase.notification_gates.durability import file_lock
from sase.procs.models import ACTIVE_PROC_STATUSES, Proc
from sase.procs.store import get_proc
from sase.scripts._epic_rearm_notices import (
    CrashNoticeTarget,
    RearmNoticeTarget,
    crash_dedup_key,
    failure_dedup_key,
    live_owner_dedup_key,
    post_crash_notice,
    post_failure_notice,
    post_live_owner_notice,
    post_rearm_notice,
    rearm_dedup_key,
)
from sase.scripts._epic_rearm_scan import (
    EpicGroup,
    WaiterScan,
    artifact_dir_key,
    scan_epic_waiters,
    still_pending,
)
from sase.scripts._epic_rearm_state import (
    STATE_FILENAME,
    EpicBootKey,
    EpicRearmState,
    EpicSettlement,
    read_state,
    write_state,
)
from sase.scripts._epic_liveness_state import rotate_to
from sase.scripts._epic_recovery_activation import (
    ProjectActivation,
    project_activation,
)

if TYPE_CHECKING:
    from sase.bead.cli_work_cleanup_targets import OwnerRecordLookup
    from sase.core.agent_identity_facade import AgentIdentitySnapshot
    from sase.core.agent_scan_wire import AgentArtifactRecordWire

CHOP_NAME = "epic_rearm"
_PASS_WORK_BUDGET_SECONDS = 30.0
_MAX_SUBMISSIONS_PER_PASS = 3
_DEFERRALS_BEFORE_FAILURE_NOTICE = 10
_LOCK_FILENAME = "epic_rearm.lock"

#: Settlement reasons the job writes besides the reducer's skip reasons.
SETTLED_REARMED = "rearmed"
SETTLED_REARM_ENDED = "rearm_ended"
SETTLED_REARM_FAILED = "rearm_failed"
SETTLED_LIVE_OWNER = "live_owner"
SETTLED_CRASH_NOTICED = "crash_noticed"
_REARMED_SETTLEMENTS = frozenset(
    {SETTLED_REARMED, SETTLED_REARM_ENDED, SETTLED_REARM_FAILED}
)
#: Reducer skip reasons that cannot change for the covered dirs in this boot.
_SETTLING_SKIP_REASONS = frozenset(
    {"epic_closed", "pre_cutoff", "already_rearmed", "no_previous_boot_waiters"}
)
#: Epic reasons the reducer gives before it classifies slots: nothing settles.
_UNCLASSIFIED_EPIC_REASONS = frozenset(
    {"no_boot_id", "epic_unknown", "zombie_deferred"}
)
#: Aborts that may clear on a later pass; anything else is a failure.
_TRANSIENT_ABORT_PREFIXES = ("guard_refused:", "no_launch_permit:")


@dataclass
class _Counts:
    """Counters surfaced in every summary."""

    armed: bool = False
    projects: int = 0
    waiters: int = 0
    dead_previous_boot: int = 0
    dead_same_boot: int = 0
    epics: int = 0
    settled: int = 0
    eligible: int = 0
    submitted: int = 0
    would_submit: int = 0
    consumed: int = 0
    deferred: int = 0
    failed: int = 0
    notices: int = 0
    reasons: dict[str, int] = field(default_factory=dict)
    warnings: list[str] = field(default_factory=list)

    def add_scan(self, scan: WaiterScan) -> None:
        self.projects = scan.projects
        self.waiters = scan.waiters
        self.dead_previous_boot = scan.dead_previous_boot
        self.dead_same_boot = scan.dead_same_boot
        self.epics = len(scan.groups)

    def add_reasons(self, counts: Mapping[str, int]) -> None:
        for key, value in counts.items():
            self.reasons[key] = self.reasons.get(key, 0) + value

    def fields(self, *, dry_run: bool) -> dict[str, SummaryValue]:
        fields: dict[str, SummaryValue] = {
            "armed": "true" if self.armed else "false",
            "projects": self.projects,
            "waiters": self.waiters,
            "dead_previous_boot": self.dead_previous_boot,
            "dead_same_boot": self.dead_same_boot,
            "epics": self.epics,
            "settled": self.settled,
            "eligible": self.eligible,
            "submitted": self.submitted,
        }
        if dry_run:
            fields["would_submit"] = self.would_submit
        fields.update(
            {
                "consumed": self.consumed,
                "deferred": self.deferred,
                "failed": self.failed,
                "notices": self.notices,
            }
        )
        fields.update(sorted(self.reasons.items()))
        return fields


@dataclass
class _Pass:
    """One pass's inputs, state, and counters."""

    runtime: BuiltinChopRuntime
    dry_run: bool
    boot_id: str
    now: float
    deadline: float
    state: EpicRearmState
    state_path: Path
    counts: _Counts
    activations: dict[str, ProjectActivation] = field(default_factory=dict)
    verdicts: dict[EpicBootKey, EpicRearmVerdict] = field(default_factory=dict)
    submissions: int = 0

    def key(self, group: EpicGroup) -> EpicBootKey:
        return (group.project, group.epic_id, self.boot_id)

    def out_of_time(self) -> bool:
        return time.monotonic() >= self.deadline

    def persist(self) -> None:
        if self.dry_run:
            return
        try:
            write_state(self.state_path, self.state)
        except Exception as exc:  # noqa: BLE001 - next pass can safely retry.
            self.counts.warnings.append(f"failed to persist re-arm state: {exc}")

    def settle(
        self,
        group: EpicGroup,
        reason: str,
        *,
        proc_id: str = "",
        keep_existing: bool = False,
    ) -> None:
        key = self.key(group)
        existing = self.state.settled.get(key)
        dirs = frozenset(group.dirs)
        if existing is not None:
            dirs |= existing.dirs
            if keep_existing:
                self.state.settled[key] = replace(existing, dirs=dirs)
                return
        self.state.settled[key] = EpicSettlement(
            reason=reason, dirs=dirs, proc_id=proc_id
        )

    def notice_target(self, group: EpicGroup) -> RearmNoticeTarget:
        verdict = self.verdicts.get(self.key(group))
        land_agent = (verdict.land_agent if verdict else None) or (
            f"{group.epic_id}.land"
        )
        return RearmNoticeTarget(
            project=group.project,
            epic_id=group.epic_id,
            boot_id=self.boot_id,
            cl_name=group.jump_cl_name,
            land_agent=land_agent,
        )

    def notify(
        self,
        dedup_key: str,
        post: Callable[..., bool],
        *args: object,
        **kwargs: object,
    ) -> bool:
        """Post one notice unless this boot already recorded *dedup_key*.

        Returns whether *dedup_key* is recorded for this boot, so a caller
        settles only after its notices are; report mode records nothing.
        """
        if self.dry_run:
            return False
        if dedup_key in self.state.notified:
            return True
        try:
            posted = post(*args, **kwargs)
        except Exception as exc:  # noqa: BLE001 - retried on the next pass.
            self.counts.warnings.append(f"notice {dedup_key} failed: {exc}")
            return False
        self.state.notified[dedup_key] = self.boot_id
        if posted:
            self.counts.notices += 1
        return True


def _now() -> float:
    return time.time()


def _lookup_proc(proc_id: str) -> Proc | None:
    """Return the proc row for *proc_id*; a lookup failure reads as missing."""
    if not proc_id:
        return None
    try:
        return get_proc(proc_id)
    except Exception:  # noqa: BLE001 - checked again on the next pass.
        return None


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


def _slot_names(run: _Pass, group: EpicGroup) -> list[str]:
    """Return the re-armed agent names, else the dead waiters' names."""
    verdict = run.verdicts.get(run.key(group))
    if verdict is not None and verdict.rearm_slots:
        return sorted(verdict.rearm_slots)
    return sorted(group.names)


def _post_rearm(run: _Pass, group: EpicGroup, settlement: EpicSettlement) -> None:
    """Post the re-arm notice for a settled re-arm, once."""
    run.notify(
        rearm_dedup_key(group.project, group.epic_id, run.boot_id),
        post_rearm_notice,
        run.notice_target(group),
        slots=_slot_names(run, group),
        proc_id=settlement.proc_id,
    )


def _post_crash(run: _Pass, group: EpicGroup, slot: EpicRearmCrashedSlot) -> bool:
    """Post one crash notice for *slot*; return whether it is recorded."""
    key = artifact_dir_key(slot.artifact_dir)
    return run.notify(
        crash_dedup_key(group.project, key),
        post_crash_notice,
        CrashNoticeTarget(
            project=group.project,
            epic_id=group.epic_id,
            name=slot.name,
            artifact_dir=key,
            cl_name=group.crashed.get(key) or group.jump_cl_name or group.project,
        ),
    )


def _post_crashes(
    run: _Pass, group: EpicGroup, verdict: EpicRearmVerdict, *, proc_failed: bool
) -> bool:
    """Post a notice per same-boot crash of a verdict that does not re-arm.

    Crashes a re-arm of this boot already covered stay silent: that re-arm
    relaunches them, unless its proc failed. Returns whether every notice is
    recorded, so the epic settles only once they all are.
    """
    settlement = run.state.settled.get(run.key(group))
    covered: frozenset[str] = frozenset()
    if (
        settlement is not None
        and settlement.reason in _REARMED_SETTLEMENTS
        and not proc_failed
    ):
        covered = settlement.dirs
    recorded = True
    for slot in verdict.crashed_slots:
        if artifact_dir_key(slot.artifact_dir) in covered:
            continue
        recorded = _post_crash(run, group, slot) and recorded
    return recorded


def _fail(run: _Pass, group: EpicGroup, reason: str) -> None:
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


def _defer(run: _Pass, group: EpicGroup, reason: str) -> None:
    """Count a transient refusal; the tenth in a row also posts one notice."""
    run.counts.deferred += 1
    run.counts.warnings.append(f"{group.project}/{group.epic_id}: deferred: {reason}")
    if run.dry_run:
        return
    key = run.key(group)
    run.state.deferrals[key] = run.state.deferrals.get(key, 0) + 1
    if run.state.deferrals[key] >= _DEFERRALS_BEFORE_FAILURE_NOTICE:
        run.notify(
            failure_dedup_key(group.project, group.epic_id, run.boot_id),
            post_failure_notice,
            run.notice_target(group),
            reason=(
                f"{run.state.deferrals[key]} consecutive passes deferred the "
                f"re-arm; last: {reason}"
            ),
        )


def _activation(run: _Pass, project: str) -> ProjectActivation:
    cached = run.activations.get(project)
    if cached is None:
        from sase.bead.store_locator import canonical_beads_dir_for_project

        try:
            beads_dir = canonical_beads_dir_for_project(project)
        except Exception:  # noqa: BLE001 - reported as unavailable below.
            beads_dir = None
        cached = project_activation(project, beads_dir, now=run.now)
        run.activations[project] = cached
    return cached


def _submit(run: _Pass, group: EpicGroup) -> None:
    """Submit (or find) one eligible epic's re-arm proc and record it."""
    key = run.key(group)
    inspected, newly_armed, error = _activation(run, group.project)
    if newly_armed:
        run.counts.deferred += 1
        return
    if error or inspected is None:
        _fail(run, group, f"recovery activation: {error}")
        return
    run.submissions += 1
    submission: RecoverySubmission = submit_rearm_launch(
        group.project,
        group.epic_id,
        boot_id=run.boot_id,
        owner_machine=default_owner_machine(),
    )
    if submission.outcome in {OUTCOME_SUBMITTED, OUTCOME_REPLAYED, OUTCOME_CONSUMED}:
        if submission.outcome == OUTCOME_SUBMITTED:
            run.counts.submitted += 1
        else:
            run.counts.consumed += 1
        run.state.deferrals.pop(key, None)
        run.settle(group, SETTLED_REARMED, proc_id=submission.proc_id)
        _post_rearm(run, group, run.state.settled[key])
        return
    detail = submission.diagnostic or submission.reason
    if submission.outcome == OUTCOME_ABORTED and submission.reason.startswith(
        _TRANSIENT_ABORT_PREFIXES
    ):
        _defer(run, group, detail)
        return
    if submission.outcome != OUTCOME_ABORTED:
        detail = f"unexpected submission outcome {submission.outcome!r} ({detail})"
    _fail(run, group, detail)


def _check_rearmed(run: _Pass, group: EpicGroup, settlement: EpicSettlement) -> bool:
    """Follow a settled re-arm; return true when its failed proc needs a recheck."""
    if rearm_dedup_key(group.project, group.epic_id, run.boot_id) not in (
        run.state.notified
    ):
        _post_rearm(run, group, settlement)
    proc = _lookup_proc(settlement.proc_id)
    if proc is None or proc.status in ACTIVE_PROC_STATUSES:
        return False
    if proc.status == "success":
        if not run.dry_run:
            run.state.settled[run.key(group)] = replace(
                settlement, reason=SETTLED_REARM_ENDED
            )
        return False
    return True


def _select(
    run: _Pass, scan: WaiterScan
) -> tuple[dict[str, list[EpicGroup]], set[EpicBootKey]]:
    """Return the groups to evaluate by project, and the failed-proc keys."""
    selected: dict[str, list[EpicGroup]] = {}
    failed_procs: set[EpicBootKey] = set()
    for _, group in sorted(scan.groups.items()):
        key = run.key(group)
        settlement = run.state.settled.get(key)
        if settlement is not None and group.dirs <= settlement.dirs:
            if settlement.reason == SETTLED_REARMED and _check_rearmed(
                run, group, settlement
            ):
                failed_procs.add(key)
            else:
                run.counts.settled += 1
                continue
        selected.setdefault(group.project, []).append(group)
    return selected, failed_procs


class _LazyOwnerView:
    """Load the agent owner view on first use, at most once per pass.

    The view is a full agent-artifact scan, the costliest read in a pass, and
    only open epics need slot records. A failed load raises on every use, so
    each epic that needs it fails closed.
    """

    def __init__(self, run: _Pass) -> None:
        self._run = run
        self._view: OwnerRecordLookup | None = None
        self._error = ""

    def _load(self) -> OwnerRecordLookup:
        if self._view is None and not self._error:
            from sase.bead.cli_work_cleanup_targets import load_agent_owner_view

            try:
                self._view = load_agent_owner_view()
            except Exception as exc:  # noqa: BLE001 - collection fails closed.
                self._error = f"agent owner view failed: {exc}"
                self._run.counts.warnings.append(self._error)
        if self._view is None:
            raise RuntimeError(self._error)
        return self._view

    @property
    def identity(self) -> AgentIdentitySnapshot:
        return self._load().identity

    def records_for_agent_name(self, name: str) -> tuple[AgentArtifactRecordWire, ...]:
        return self._load().records_for_agent_name(name)


def _handle_verdict(
    run: _Pass,
    group: EpicGroup,
    verdict: EpicRearmVerdict,
    *,
    proc_failed: bool,
    eligible: list[EpicGroup],
) -> None:
    key = run.key(group)
    run.verdicts[key] = verdict
    if verdict.action == EPIC_REARM_ACTION_REARM:
        if proc_failed:
            settlement = run.state.settled[key]
            proc = _lookup_proc(settlement.proc_id)
            status = proc.status if proc is not None else "unknown"
            _fail(
                run,
                group,
                f"re-arm proc {settlement.proc_id} ended {status} and the epic "
                "is still eligible",
            )
            return
        run.counts.eligible += 1
        eligible.append(group)
        return
    run.state.deferrals.pop(key, None)
    # An unposted crash notice keeps the epic unsettled, so the next pass retries.
    crashes_recorded = _post_crashes(run, group, verdict, proc_failed=proc_failed)
    if proc_failed:
        if crashes_recorded and not run.dry_run:
            run.state.settled[key] = replace(
                run.state.settled[key], reason=SETTLED_REARM_ENDED
            )
        return
    if verdict.action == EPIC_REARM_ACTION_NOTIFY_LIVE_OWNER:
        posted = run.notify(
            live_owner_dedup_key(group.project, group.epic_id, run.boot_id),
            post_live_owner_notice,
            run.notice_target(group),
            dead_slots=_slot_names(run, group),
            live_slots=sorted(verdict.live_slots),
        )
        if posted and crashes_recorded and not run.dry_run:
            run.settle(group, SETTLED_LIVE_OWNER)
        return
    if run.dry_run or not crashes_recorded:
        return
    if verdict.reason in _SETTLING_SKIP_REASONS:
        run.settle(
            group, verdict.reason, keep_existing=verdict.reason == "already_rearmed"
        )
    elif (
        group.dirs <= set(group.crashed)
        and verdict.reason not in _UNCLASSIFIED_EPIC_REASONS
    ):
        # Only same-boot crashes, all noticed: nothing is left to relaunch.
        run.settle(group, SETTLED_CRASH_NOTICED)


def _evaluate(
    run: _Pass,
    selected: Mapping[str, list[EpicGroup]],
    failed_procs: set[EpicBootKey],
    observed: Iterable[str],
) -> list[EpicGroup]:
    """Run the reducer per project and act on every non-rearm verdict."""
    eligible: list[EpicGroup] = []
    if not selected:
        return eligible
    observed_dirs = frozenset(observed)
    view = _LazyOwnerView(run)
    projects = rotate_to(
        sorted(selected), run.state.next_project, item_key=lambda item: item
    )
    if not run.dry_run:
        run.state.next_project = None
    for index, project in enumerate(projects):
        if run.out_of_time():
            run.counts.deferred += sum(len(selected[p]) for p in projects[index:])
            if not run.dry_run:
                run.state.next_project = project
            break
        groups = {group.epic_id: group for group in selected[project]}
        already = {
            epic_id
            for (key_project, epic_id, boot), settlement in run.state.settled.items()
            if key_project == project
            and boot == run.boot_id
            and settlement.reason in _REARMED_SETTLEMENTS
            and (project, epic_id, boot) not in failed_procs
        }
        try:
            report = evaluate_rearm(
                project,
                sorted(groups),
                current_boot_id=run.boot_id,
                cutoff=run.state.armed_at,
                observed_dirs=observed_dirs,
                already_rearmed=already,
                include_zombie=True,
                owner_view=view,
            )
        except Exception as exc:  # noqa: BLE001 - isolate one project.
            run.counts.failed += 1
            run.counts.warnings.append(f"{project}: re-arm evaluation failed: {exc}")
            continue
        run.counts.add_reasons(report.counts)
        for verdict in report.verdicts:
            group = groups.get(verdict.epic_id)
            if group is None:
                continue
            _handle_verdict(
                run,
                group,
                verdict,
                proc_failed=run.key(group) in failed_procs,
                eligible=eligible,
            )
        # A pass killed at its timeout keeps every project settled so far.
        run.persist()
    return eligible


def _update_observed(run: _Pass, scan: WaiterScan) -> None:
    """Record live waiters as observed and forget dirs that stopped waiting."""
    observed = run.state.observed
    for key in scan.live_dirs:
        observed.setdefault(key, run.boot_id)
    for key in list(observed):
        if key not in scan.pending_dirs and not still_pending(Path(key)):
            del observed[key]


def _run_pass(runtime: BuiltinChopRuntime, *, dry_run: bool) -> ChopResultBuilder:
    started = time.monotonic()
    counts = _Counts()
    boot_id = process_identity.current_boot_id()
    state_path = Path(runtime.context.state_dir) / STATE_FILENAME
    state = read_state(state_path)
    counts.armed = state.armed
    if not boot_id:
        return _finish(runtime, counts, reason="no_boot_id", dry_run=dry_run)
    counts.reasons = _zero_reason_counts(boot_id)
    run = _Pass(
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
    selected, failed_procs = _select(run, scan)
    eligible = _evaluate(run, selected, failed_procs, observed)
    for group in eligible:
        if dry_run:
            counts.would_submit += 1
        elif run.submissions >= _MAX_SUBMISSIONS_PER_PASS or run.out_of_time():
            counts.deferred += 1
        else:
            _submit(run, group)
            run.persist()
    run.persist()
    reason = "budget_exhausted" if run.out_of_time() else None
    if reason is None and not scan.groups:
        reason = "no_dead_waiters"
    return _finish(runtime, counts, reason=reason, dry_run=dry_run)


def _finish(
    runtime: BuiltinChopRuntime,
    counts: _Counts,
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
            return _finish(runtime, _Counts(), reason="already_running", dry_run=False)
        raise


def main() -> None:
    run_builtin_chop(CHOP_NAME)


if __name__ == "__main__":
    main()


__all__ = ["CHOP_NAME", "_run"]
