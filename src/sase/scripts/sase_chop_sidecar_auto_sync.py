#!/usr/bin/env python3
"""Fetch and fast-forward opted-in primary sidecar clones, project-wide.

The generic backstop half of primary-sidecar auto-sync: it scans every
enabled project and every ``auto_sync`` sidecar role (plans, beads, research,
and arbitrary custom roles), preferring roles with a pending sync hint but
otherwise re-checking each role only every ``_BACKSTOP_INTERVAL_SECONDS``.
Only ``sase._sidecar_auto_sync.sync_primary_sidecar_role`` touches an
existing clone, and only to fetch and fast-forward a clean, attached,
non-diverged checkout.

Projects with a live, unresolved bead waiter are hinted into the ``beads``
role every tick, unblocking waiters even when a project has not opted that
role into ``auto_sync``: the sync performed is still the same conservative
fetch/fast-forward, so this implicit coverage is strictly less invasive than
the managed-integration waiter refresh path it replaces. A pending hint left
by a verified bead publication or launch claim also forces one beads-role
convergence, even without the ``auto_sync`` opt-in.

Individual missing role clones are only reported, never cloned. A whole
project that is enabled and SASE-managed but not yet connected on this
machine (registered, never launched here) is different: the connect leg in
``sase._sidecar_auto_connect`` gives it the same connect-only first-use
connection that its first agent launch would, at most one project per tick.
Artifact-run retention needs those sidecars as protection sources.
"""

from __future__ import annotations

import time
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from pathlib import Path

from sase._sidecar_alerts import dirty_porcelain_paths, reconcile_sidecar_alerts
from sase._sidecar_auto_connect import ConnectFailure, ConnectLegResult, run_connect_leg
from sase._sidecar_auto_sync import (
    SidecarSyncResult,
    auto_sync_roles,
    sync_primary_sidecar_role,
)
from sase._sidecar_auto_sync_schedule import (
    BACKOFF_STATE_FILENAME,
    ROLE_STREAK_SECONDS,
    ScheduleEntry,
    bound_last_error,
    connect_schedule_key,
    read_schedule_state,
    write_schedule_state,
)
from sase._sidecar_sync_hints import (
    clear_sidecar_sync_hint,
    mark_sidecar_sync_hint,
    pending_sidecar_sync_roles,
)
from sase.axe.wait_marker_scan import scan_waiting_markers, waiting_runner_liveness
from sase.bead.sync import bead_refresh_mode
from sase.chops.builtin import BuiltinChopRuntime, builtin_chop, run_builtin_chop
from sase.chops.sdk import ChopResultBuilder
from sase.core.paths import sase_projects_dir
from sase.core.wait_dependency_resolution import read_json_dict
from sase.core.project_lifecycle_facade import list_project_records
from sase.core.project_lifecycle_wire import ProjectRecordWire
from sase.sdd._store_maintenance import (
    maintain_hidden_sidecar_clones,
    maybe_gc_sidecar_clone,
)
from sase.sdd._store_types import BEADS_SIDECAR_ROLE

_BACKOFF_STATE_FILENAME = BACKOFF_STATE_FILENAME
# Keep in sync with the ``sidecar_auto_sync`` chop timeout in default_config.yml.
# The chop is SIGKILLed at that deadline, so every sync this run attempts has
# to fit inside it; the whole pass declines once it has spent the work budget.
_CHOP_TIMEOUT_SECONDS = 120.0
_WORK_BUDGET_SECONDS = 0.75 * _CHOP_TIMEOUT_SECONDS
_MAX_BACKOFF_SECONDS = 30 * 60
# A role with no pending hint is only re-checked this often, so scanning
# every enabled project each tick stays cheap even at fleet scale.
_BACKSTOP_INTERVAL_SECONDS = 5 * 60
_ScheduleEntry = ScheduleEntry


@dataclass(frozen=True)
class _Target:
    project_key: str
    project_file: str | None
    primary_workspace_dir: str
    role: str
    hinted: bool
    require_auto_sync_opt_in: bool = True

    @property
    def schedule_key(self) -> str:
        return f"{self.project_key}:{self.role}"


def _utc_now() -> datetime:
    return datetime.now(UTC)


def _read_schedule_state(path: Path) -> dict[str, _ScheduleEntry]:
    return read_schedule_state(path)


def _write_schedule_state(path: Path, state: dict[str, _ScheduleEntry]) -> None:
    write_schedule_state(path, state)


def _persist_schedule_state(
    runtime: BuiltinChopRuntime,
    state_path: Path,
    state: dict[str, _ScheduleEntry],
) -> None:
    try:
        _write_schedule_state(state_path, state)
    except Exception as exc:  # noqa: BLE001 - state failure cannot fail the chop.
        runtime.log.warning(
            f"[sidecar_auto_sync] Failed to persist sync schedule state: {exc}"
        )


def _first_failed_at(previous: _ScheduleEntry | None, *, now: datetime) -> datetime:
    if previous is not None and previous.first_failed_at is not None:
        return previous.first_failed_at
    if previous is not None and previous.failures > 0:
        return now - timedelta(seconds=ROLE_STREAK_SECONDS)
    return now


def _next_backoff_entry(
    previous: _ScheduleEntry | None,
    *,
    now: datetime,
    last_reason: str | None = None,
    last_error: str | None = None,
    missing_repos: tuple[str, ...] = (),
    missing_roles: tuple[str, ...] = (),
    last_status: str | None = None,
    clone_dir: str | None = None,
    dirty_paths: tuple[str, ...] = (),
    project_root: str | None = None,
) -> _ScheduleEntry:
    failures = (previous.failures if previous is not None else 0) + 1
    exponent = min(failures, 5)
    delay_seconds = min(
        _BACKSTOP_INTERVAL_SECONDS * (2**exponent),
        _MAX_BACKOFF_SECONDS,
    )
    return _ScheduleEntry(
        failures=failures,
        next_attempt_at=now + timedelta(seconds=delay_seconds),
        last_reason=last_reason,
        last_error=last_error,
        missing_repos=missing_repos,
        missing_roles=missing_roles,
        first_failed_at=_first_failed_at(previous, now=now),
        last_status=last_status,
        clone_dir=clone_dir,
        dirty_paths=dirty_paths,
        project_root=project_root,
        announced_missing_repos=(
            previous.announced_missing_repos if previous is not None else None
        ),
        announced_status=previous.announced_status if previous is not None else None,
        announced_dirty_paths=(
            previous.announced_dirty_paths if previous is not None else None
        ),
    )


def _next_backstop_entry(*, now: datetime) -> _ScheduleEntry:
    return _ScheduleEntry(
        failures=0,
        next_attempt_at=now + timedelta(seconds=_BACKSTOP_INTERVAL_SECONDS),
    )


def _enrich_connect_failure(
    schedule_state: dict[str, _ScheduleEntry],
    failure: ConnectFailure,
    *,
    now: datetime,
) -> None:
    key = connect_schedule_key(failure.project_key)
    entry = schedule_state.get(key)
    if entry is None:
        return
    schedule_state[key] = replace(
        entry,
        last_reason=failure.reason,
        last_error=bound_last_error(failure.last_error),
        missing_repos=failure.missing_repos,
        missing_roles=failure.missing_roles,
        first_failed_at=entry.first_failed_at or now,
        project_root=failure.primary,
    )


def _project_labels(records: list[ProjectRecordWire]) -> dict[str, str]:
    labels: dict[str, str] = {}
    for record in records:
        name = getattr(record, "project_name", "") or ""
        if not name:
            continue
        display = getattr(record, "display_name", None)
        labels[name] = display or name
    return labels


def _reconcile_alerts(
    runtime: BuiltinChopRuntime,
    state_path: Path,
    schedule_state: dict[str, _ScheduleEntry],
    records: list[ProjectRecordWire],
    *,
    now: datetime,
) -> None:
    try:
        changed = reconcile_sidecar_alerts(
            schedule_state,
            now=now,
            project_labels=_project_labels(records),
        )
    except Exception as exc:  # noqa: BLE001 - alerts cannot fail the chop.
        runtime.log.warning(f"[sidecar_auto_sync] Sidecar alerts failed: {exc}")
        return
    if changed:
        _persist_schedule_state(runtime, state_path, schedule_state)


def _enabled_project_records() -> list[ProjectRecordWire]:
    return [
        record
        for record in list_project_records(
            sase_projects_dir(),
            include_states=("enabled",),
            include_home=False,
            projects_only=True,
        )
        if record.is_project and record.workspace_dir
    ]


def _projects_with_live_bead_waits(projects_root: Path) -> frozenset[str]:
    """Return projects with a live agent parked on an unresolved bead wait.

    Reuses the shared waiting-marker walk plus tri-state runner liveness:
    a marker counts when it carries a non-empty ``wait_for_beads`` list, has
    no ``ready.json``, and its runner is not provably dead.
    """
    projects: set[str] = set()
    for marker in scan_waiting_markers(projects_root).pending:
        waiting = read_json_dict(marker.waiting_path)
        if not isinstance(waiting, dict):
            continue
        wait_for_beads = waiting.get("wait_for_beads")
        if not isinstance(wait_for_beads, list) or not wait_for_beads:
            continue
        meta = read_json_dict(marker.waiting_path.parent / "agent_meta.json")
        if waiting_runner_liveness(marker.waiting_path.parent, meta) == "dead":
            continue
        projects.add(marker.project_name)
    return frozenset(projects)


def _targets_for_project(
    runtime: BuiltinChopRuntime,
    record: ProjectRecordWire,
    *,
    live_bead_wait_projects: frozenset[str],
) -> list[_Target]:
    primary = record.workspace_dir
    assert primary is not None
    try:
        roles = auto_sync_roles(primary)
    except Exception as exc:  # noqa: BLE001 - one broken project cannot stall the rest.
        runtime.log.warning(
            f"[sidecar_auto_sync] Failed to resolve auto_sync roles for "
            f"{record.project_name}: {exc}"
        )
        roles = ()

    hinted = set(pending_sidecar_sync_roles(record.project_name))
    # Live bead waiters and verified bead publications/claims must converge
    # the beads role even when the project has not opted it into auto_sync.
    # The fetch/fast-forward policy remains the same conservative sync.
    force_beads = (
        bead_refresh_mode() != "off"
        and (
            record.project_name in live_bead_wait_projects
            or BEADS_SIDECAR_ROLE in hinted
        )
        and BEADS_SIDECAR_ROLE not in roles
    )
    if not roles and not force_beads:
        return []

    targets = [
        _Target(
            project_key=record.project_name,
            project_file=record.project_file,
            primary_workspace_dir=primary,
            role=role,
            hinted=role in hinted,
        )
        for role in roles
    ]
    if force_beads:
        targets.append(
            _Target(
                project_key=record.project_name,
                project_file=record.project_file,
                primary_workspace_dir=primary,
                role=BEADS_SIDECAR_ROLE,
                hinted=True,
                require_auto_sync_opt_in=False,
            )
        )
    return targets


def _maintain_synced_sidecar(
    runtime: BuiltinChopRuntime,
    target: _Target,
    result: SidecarSyncResult,
) -> bool:
    if result.status not in {"refreshed", "up_to_date"} or result.clone_dir is None:
        return False
    try:
        return maybe_gc_sidecar_clone(
            Path(result.clone_dir),
            Path(target.primary_workspace_dir),
        )
    except Exception as exc:  # noqa: BLE001 - maintenance cannot fail the chop.
        runtime.log.warning(
            f"[sidecar_auto_sync] Failed to run sidecar maintenance for "
            f"{target.project_key}:{target.role}: {exc}"
        )
        return False


def _summary(
    runtime: BuiltinChopRuntime,
    *,
    targets: int,
    refreshed: int = 0,
    up_to_date: int = 0,
    missing: int = 0,
    skipped: int = 0,
    failed: int = 0,
    backed_off: int = 0,
    deferred: int = 0,
    connect: ConnectLegResult | None = None,
    goals_published: int = 0,
    reason: str | None = None,
) -> ChopResultBuilder:
    # Connect failures only count; the retention chop reports the coverage gap.
    connect = connect or ConnectLegResult()
    return runtime.emit_summary(
        {
            "targets": targets,
            "refreshed": refreshed,
            "up_to_date": up_to_date,
            "missing": missing,
            "skipped": skipped,
            "failed": failed,
            "backed_off": backed_off,
            "deferred": deferred + connect.deferred,
            "connected": connect.connected,
            "connect_failed": connect.failed,
            "goals_published": goals_published,
        },
        reason=reason,
    )


# One bounded publish per project; the caller skips this leg when the main
# pass already exhausted the work budget (deferred > 0), so the leg shares
# the chop's budget without adding clock reads that disturb backoff tests.
_GOALS_PUSH_TIMEOUT_SECONDS = 10.0


def _maintain_hidden_sidecar_clones(
    runtime: BuiltinChopRuntime,
    records: list[ProjectRecordWire],
    work_deadline: float,
) -> int:
    """Gc fragmented host-owned hidden sidecar clones, project by project.

    The primary-clone gc above never reaches these clones. Uses the same
    try-lock semantics plus serialization with the machine artifact-link
    writer. Shares the chop's work budget; stops early when it is exhausted.
    Returns the number of clones gc'd.
    """

    collected = 0
    seen: set[str] = set()
    for record in records:
        if time.monotonic() >= work_deadline:
            break
        project_key = record.project_name
        if project_key in seen or not record.workspace_dir:
            continue
        seen.add(project_key)
        try:
            collected += maintain_hidden_sidecar_clones(
                project_key, Path(record.workspace_dir)
            )
        except Exception as exc:  # noqa: BLE001 - one project never stalls.
            runtime.log.warning(
                f"[sidecar_auto_sync] Hidden-clone maintenance for "
                f"{project_key} failed: {exc}"
            )
    return collected


def _prune_bead_push_logs(runtime: BuiltinChopRuntime) -> int:
    """Apply age-plus-count retention to the managed-sync push logs.

    Interval-gated inside ``prune_old_bead_sync_logs`` so most chop ticks do
    no work here. Returns the number of logs deleted.
    """

    try:
        from sase.bead._sync_logs import prune_old_bead_sync_logs

        return prune_old_bead_sync_logs()
    except Exception as exc:  # noqa: BLE001 - maintenance cannot fail chop.
        runtime.log.warning(
            f"[sidecar_auto_sync] Bead push-log retention failed: {exc}"
        )
        return 0


def _publish_pending_goals_outboxes(
    runtime: BuiltinChopRuntime,
    records: list[ProjectRecordWire],
) -> int:
    """Push one pending goals outbox per project within a fixed bound.

    Projects are visited once; failures log and continue. Returns the
    number of outboxes cleared by a successful publish.
    """
    published = 0
    seen: set[str] = set()
    for record in records:
        project_key = record.project_name
        if project_key in seen:
            continue
        seen.add(project_key)
        try:
            from sase.core.paths import sase_projects_dir

            from sase.goals.outbox import goals_outbox_pending
            from sase.goals.store import resolve_goal_ledger
            from sase.goals.write import retry_pending_goals_publish

            outbox_path = sase_projects_dir() / project_key / "goals-outbox.json"
            if not goals_outbox_pending(outbox_path):
                continue
            ledger = resolve_goal_ledger(project_key)
            result = retry_pending_goals_publish(
                ledger, push_timeout_seconds=_GOALS_PUSH_TIMEOUT_SECONDS
            )
            if result.get("published"):
                published += 1
            elif result.get("error"):
                runtime.log.warning(
                    f"[sidecar_auto_sync] Goals push for {project_key} failed: "
                    f"{result['error']}"
                )
        except Exception as exc:  # noqa: BLE001 - one project never stalls the chop.
            runtime.log.warning(
                f"[sidecar_auto_sync] Goals push leg for {project_key} failed: {exc}"
            )
    return published


@builtin_chop("sidecar_auto_sync")
def _run(runtime: BuiltinChopRuntime) -> ChopResultBuilder:
    records = _enabled_project_records()

    live_bead_wait_projects: frozenset[str] = frozenset()
    if bead_refresh_mode() != "off":
        live_bead_wait_projects = _projects_with_live_bead_waits(sase_projects_dir())
        for project_name in live_bead_wait_projects:
            mark_sidecar_sync_hint(project_name, BEADS_SIDECAR_ROLE)

    targets: list[_Target] = []
    for record in records:
        targets.extend(
            _targets_for_project(
                runtime, record, live_bead_wait_projects=live_bead_wait_projects
            )
        )

    now = _utc_now()
    state_path = Path(runtime.context.state_dir) / _BACKOFF_STATE_FILENAME
    schedule_state = _read_schedule_state(state_path)
    work_deadline = time.monotonic() + _WORK_BUDGET_SECONDS

    # Runs before the no-targets return so a project without auto_sync roles
    # still gets connected.
    connect = run_connect_leg(
        records,
        schedule_state=schedule_state,
        now=now,
        work_deadline=work_deadline,
        backoff_entry=lambda previous: _next_backoff_entry(previous, now=now),
        backstop_entry=lambda: _next_backstop_entry(now=now),
        log=runtime.log,
    )
    if connect.last_failure is not None:
        _enrich_connect_failure(schedule_state, connect.last_failure, now=now)
    live_keys = {target.schedule_key for target in targets} | connect.pending_keys
    stale_keys = [key for key in schedule_state if key not in live_keys]
    for stale_key in stale_keys:
        del schedule_state[stale_key]
    if stale_keys or connect.state_changed:
        _persist_schedule_state(runtime, state_path, schedule_state)

    if not targets:
        _reconcile_alerts(runtime, state_path, schedule_state, records, now=now)
        goals_published = _publish_pending_goals_outboxes(runtime, records)
        return _summary(
            runtime,
            targets=0,
            connect=connect,
            goals_published=goals_published,
            reason="no_auto_sync_roles",
        )

    refreshed = up_to_date = missing = skipped = failed = backed_off = deferred = 0

    for target in sorted(targets, key=lambda item: item.schedule_key):
        entry = schedule_state.get(target.schedule_key)
        if not target.hinted and entry is not None and now < entry.next_attempt_at:
            backed_off += 1
            continue

        if time.monotonic() >= work_deadline:
            deferred += 1
            continue

        result: SidecarSyncResult = sync_primary_sidecar_role(
            target.project_key,
            target.role,
            project_file=target.project_file,
            require_auto_sync_opt_in=target.require_auto_sync_opt_in,
        )

        if target.hinted:
            clear_sidecar_sync_hint(target.project_key, target.role)

        if result.skipped:
            dirty_paths = (
                dirty_porcelain_paths(result.clone_dir)
                if result.status == "dirty" and result.clone_dir
                else ()
            )
            schedule_state[target.schedule_key] = _next_backoff_entry(
                entry,
                now=now,
                last_reason=result.status,
                last_error=bound_last_error(result.detail),
                last_status=result.status,
                clone_dir=result.clone_dir,
                dirty_paths=dirty_paths,
                project_root=target.primary_workspace_dir,
            )
            failed += 1
        else:
            schedule_state[target.schedule_key] = _next_backstop_entry(now=now)
            if result.status == "refreshed":
                refreshed += 1
                if target.role == BEADS_SIDECAR_ROLE:
                    try:
                        from sase.turns.settlement import touch_turn_refresh_pulse

                        touch_turn_refresh_pulse(target.project_key)
                    except Exception:  # noqa: BLE001 - pulse is best-effort.
                        pass
            elif result.status == "up_to_date":
                up_to_date += 1
            elif result.status == "missing":
                missing += 1
            else:
                skipped += 1
            if result.status in {"refreshed", "up_to_date"} and result.clone_dir:
                if time.monotonic() >= work_deadline:
                    deferred += 1
                else:
                    _maintain_synced_sidecar(runtime, target, result)
        _persist_schedule_state(runtime, state_path, schedule_state)

    _reconcile_alerts(runtime, state_path, schedule_state, records, now=now)

    # These legs share the chop's work budget without adding clock reads
    # that disturb backoff scheduling: a nonzero deferred count means the
    # target pass already exhausted it.
    if not deferred:
        _maintain_hidden_sidecar_clones(runtime, records, work_deadline)

    if not deferred:
        _prune_bead_push_logs(runtime)

    goals_published = (
        0 if deferred else _publish_pending_goals_outboxes(runtime, records)
    )

    reason = None
    if refreshed == 0:
        if failed:
            reason = "sync_failed"
        elif backed_off and not (up_to_date or missing or skipped):
            reason = "all_backed_off"
        elif deferred:
            reason = "budget_exhausted"

    return _summary(
        runtime,
        targets=len(targets),
        refreshed=refreshed,
        up_to_date=up_to_date,
        missing=missing,
        skipped=skipped,
        failed=failed,
        backed_off=backed_off,
        deferred=deferred,
        connect=connect,
        goals_published=goals_published,
        reason=reason,
    )


def main() -> None:
    run_builtin_chop("sidecar_auto_sync")


if __name__ == "__main__":
    main()
