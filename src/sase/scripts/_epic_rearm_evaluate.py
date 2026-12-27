"""Choose the epics an ``epic_rearm`` pass evaluates and act on each verdict.

Selection skips epics already settled for this boot and follows the proc of
a settled re-arm. Evaluation runs the sase-core reducer per project, posts
the crash and live-owner notices, settles what cannot change in this boot,
and returns the epics left to submit.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import replace
from typing import TYPE_CHECKING

from sase.bead.epic_rearm import evaluate_rearm
from sase.core.epic_rearm_facade import (
    EPIC_REARM_ACTION_NOTIFY_LIVE_OWNER,
    EPIC_REARM_ACTION_REARM,
    EpicRearmCrashedSlot,
    EpicRearmVerdict,
)
from sase.procs.models import ACTIVE_PROC_STATUSES, Proc
from sase.procs.store import get_proc
from sase.scripts._epic_liveness_state import rotate_to
from sase.scripts._epic_rearm_notices import (
    CrashNoticeTarget,
    crash_dedup_key,
    live_owner_dedup_key,
    post_crash_notice,
    post_live_owner_notice,
    rearm_dedup_key,
)
from sase.scripts._epic_rearm_outcomes import fail_epic, post_rearm, slot_names
from sase.scripts._epic_rearm_pass import (
    SETTLED_CRASH_NOTICED,
    SETTLED_LIVE_OWNER,
    SETTLED_REARM_ENDED,
    SETTLED_REARM_FAILED,
    SETTLED_REARMED,
    RearmPass,
)
from sase.scripts._epic_rearm_scan import EpicGroup, WaiterScan, artifact_dir_key
from sase.scripts._epic_rearm_state import EpicBootKey, EpicSettlement

if TYPE_CHECKING:
    from sase.bead.cli_work_cleanup_targets import OwnerRecordLookup
    from sase.core.agent_identity_facade import AgentIdentitySnapshot
    from sase.core.agent_scan_wire import AgentArtifactRecordWire

_REARMED_SETTLEMENTS = frozenset(
    {SETTLED_REARMED, SETTLED_REARM_ENDED, SETTLED_REARM_FAILED}
)
#: Reducer skip reasons that cannot change for the covered dirs in this boot.
_SETTLING_SKIP_REASONS = frozenset(
    {
        "epic_closed",
        "pre_cutoff",
        "already_rearmed",
        "no_previous_boot_waiters",
        "recovery_off",
        "left_to_restart",
    }
)
#: A restart still decides about agents of the epic. Its claim stays unspent.
_WAITS_FOR_RESTART = "restart_active"
#: Epic reasons the reducer gives before it classifies slots: nothing settles.
_UNCLASSIFIED_EPIC_REASONS = frozenset(
    {"no_boot_id", "epic_unknown", "zombie_deferred"}
)


def _lookup_proc(proc_id: str) -> Proc | None:
    """Return the proc row for *proc_id*; a lookup failure reads as missing."""
    if not proc_id:
        return None
    try:
        return get_proc(proc_id)
    except Exception:  # noqa: BLE001 - checked again on the next pass.
        return None


def _check_rearmed(
    run: RearmPass, group: EpicGroup, settlement: EpicSettlement
) -> bool:
    """Follow a settled re-arm; return true when its failed proc needs a recheck."""
    if rearm_dedup_key(group.project, group.epic_id, run.boot_id) not in (
        run.state.notified
    ):
        post_rearm(run, group, settlement)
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


def select_groups(
    run: RearmPass, scan: WaiterScan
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


def _post_crash(run: RearmPass, group: EpicGroup, slot: EpicRearmCrashedSlot) -> bool:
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
    run: RearmPass, group: EpicGroup, verdict: EpicRearmVerdict, *, proc_failed: bool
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


class _LazyOwnerView:
    """Load the agent owner view on first use, at most once per pass.

    The view is a full agent-artifact scan, the costliest read in a pass, and
    only open epics need slot records. A failed load raises on every use, so
    each epic that needs it fails closed.
    """

    def __init__(self, run: RearmPass) -> None:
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
    run: RearmPass,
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
            fail_epic(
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
    if verdict.reason == _WAITS_FOR_RESTART:
        run.counts.deferred += 1
        return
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
            dead_slots=slot_names(run, group),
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


def evaluate_groups(
    run: RearmPass,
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
