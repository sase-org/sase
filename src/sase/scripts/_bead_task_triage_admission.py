"""Approved-launch admission step for the bead_task_triage tick.

Runs at the end of the TaskTriage reconcile, under the same lock, only when
the ``approved_launch`` beta flag is on. With the flag off this step does
nothing, so the existing TaskTriage behavior is unchanged.

For each granted bead in journal order the core evaluator decides admit,
hold, defer, or retire. Admits reserve ``(project, request_id)``
idempotently, submit through ``submit_task_launch_task``, and record the
proc acknowledgement. A crash between reserve and submit, or between submit
and the acknowledgement, never resubmits: the reservation stays reserved
until a later pass proves the launch (a live agent names the bead, the bead
is in progress, or a done marker exists) or a human resolves it. A submit
that fails before any proc exists releases the reservation so the next pass
retires the grant instead of wedging on an unproven hold.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from sase.bead.approved_launch import (
    approved_launch_journal_path,
    build_evaluation_input,
    evaluate,
    issue_to_evaluator_dict,
    current_time_unix,
    retire_grant,
    status,
)
from sase.bead.model import Issue, Status
from sase.core.rust import require_rust_binding

_ACTIVE_GRANT_STATES = ("granted", "admitted")
_PROOF_STATUSES = (Status.IN_PROGRESS, Status.CLOSED)


def _flag_enabled() -> bool:
    """Return whether approved-launch admission runs this tick.

    Fails closed: any flag-resolution failure means no admission.
    """
    try:
        from sase.feature_flags import FeatureFlag
        from sase.feature_flags.snapshot import current_flags

        return bool(current_flags().enabled(FeatureFlag.approved_launch))
    except Exception:  # noqa: BLE001 - admission fails closed.
        return False


def _list_project_issues(beads_dir: Path | str) -> list[Issue]:
    from sase.core import bead_read_facade as rust_beads

    return rust_beads.list_issues(beads_dir)


def _live_agent_beads() -> dict[tuple[str, str], str]:
    from sase.bead.work_liveness import beads_with_live_agents

    return beads_with_live_agents(use_index=False)


def _done_marker_beads() -> set[tuple[str, str]]:
    """Return ``{(project, bead_id)}`` with a done marker on disk."""
    from sase.core.agent_scan_facade import scan_agent_artifacts
    from sase.core.paths import sase_projects_dir

    records = scan_agent_artifacts(sase_projects_dir()).records
    beads: set[tuple[str, str]] = set()
    for record in records:
        meta = record.agent_meta
        if record.has_done_marker and meta is not None and meta.bead_id:
            beads.add((record.project_name, meta.bead_id))
    return beads


def _submit_task_launch(project: str, bead_id: str) -> Any:
    from sase.bead.task_launch import submit_task_launch_for_project

    return submit_task_launch_for_project(project, bead_id, origin="api")


def _reserve(
    project: str, request_id: str, bead_id: str, now_unix: int
) -> dict[str, Any]:
    binding = require_rust_binding("approved_launch_reserve")
    payload: dict[str, Any] = binding(
        str(approved_launch_journal_path()),
        project,
        request_id,
        bead_id,
        now_unix,
    )
    return payload


def _mark_submitted(project: str, request_id: str, proc_id: str, now_unix: int) -> None:
    binding = require_rust_binding("approved_launch_mark_submitted")
    binding(
        str(approved_launch_journal_path()),
        project,
        request_id,
        proc_id,
        now_unix,
    )


def _mark_launched(project: str, request_id: str) -> None:
    binding = require_rust_binding("approved_launch_mark_launched")
    binding(
        str(approved_launch_journal_path()),
        project,
        request_id,
        None,
        None,
    )


def _release(project: str, request_id: str) -> None:
    binding = require_rust_binding("approved_launch_release")
    binding(
        str(approved_launch_journal_path()),
        project,
        request_id,
    )


def run_approved_launch_admission(
    runtime: Any,
    *,
    inventory_stores: list[tuple[str, Path | str]],
) -> dict[str, int]:
    """Run one admission pass; return nonzero chop-result counters.

    Returns ``{}`` when the flag is off or there is nothing to evaluate, so
    the tick summary is unchanged unless admission ran.
    """
    log = runtime.log
    if not _flag_enabled():
        return {}
    try:
        snapshot = status()
    except Exception as exc:  # noqa: BLE001 - admission fails closed.
        log.warning(f"[bead_task_triage] approved launch unavailable: {exc}")
        return {}
    grants = [
        row
        for row in snapshot.get("grants", [])
        if isinstance(row, dict) and row.get("state") in _ACTIVE_GRANT_STATES
    ]
    reservations = [
        row for row in snapshot.get("reservations", []) if isinstance(row, dict)
    ]
    if not grants and not reservations:
        return {}
    try:
        project_beads, statuses = _read_project_beads(log, inventory_stores)
        live = _safe_live_agents(log)
        done = _safe_done_markers(log)
    except RuntimeError as exc:
        log.warning(f"[bead_task_triage] approved launch facts unavailable: {exc}")
        return {}
    admitted = 0
    tick_slots = 0
    retired = 0
    retired_keys: set[tuple[str, str]] = set()
    attempted: set[tuple[str, str]] = set()
    for iteration in range(len(grants) + 1):
        # Re-read every admission fact on each pass. In particular, no decision
        # made before a journal refresh is allowed to authorize a submission.
        if iteration:
            refreshed = _refresh_snapshot(log)
            if refreshed is None:
                break
            snapshot = refreshed
            try:
                project_beads, statuses = _read_project_beads(log, inventory_stores)
                live = _safe_live_agents(log)
                done = _safe_done_markers(log)
            except RuntimeError as exc:
                log.warning(
                    f"[bead_task_triage] approved launch facts unavailable: {exc}"
                )
                break
        grants = [
            row
            for row in snapshot.get("grants", [])
            if isinstance(row, dict) and row.get("state") in _ACTIVE_GRANT_STATES
        ]
        if not grants:
            return _counters(admitted, 0, 0, retired)
        observed_at = current_time_unix()
        proofs = _launch_proofs(grants, statuses, live, done)
        try:
            evaluation_input = build_evaluation_input(
                project_beads=project_beads,
                launch_proofs=proofs,
                tick_admitted=tick_slots,
                snapshot=snapshot,
                now_unix=observed_at,
            )
            decisions = evaluate(evaluation_input, now_unix=observed_at)
        except Exception as exc:  # noqa: BLE001 - one bad pass holds.
            log.warning(f"[bead_task_triage] approved launch evaluate failed: {exc}")
            break
        by_key = {
            (str(d.get("project")), str(d.get("request_id"))): d
            for d in decisions
            if isinstance(d, dict)
        }
        newly_retired = _apply_retire_decisions(
            log, grants, by_key, retired_keys, snapshot
        )
        retired += newly_retired
        if newly_retired:
            refreshed = _refresh_snapshot(log)
            if refreshed is None:
                break
            snapshot = refreshed
            continue
        target = _first_admit(grants, by_key, snapshot, attempted)
        if target is None:
            held, deferred = _count_waiting(grants, by_key)
            return _counters(admitted, held, deferred, retired)
        key = (str(target.get("project")), str(target.get("request_id")))
        attempted.add(key)
        outcome = _apply_admit(log, target, snapshot)
        if outcome == "confirmed":
            admitted += 1
        if outcome in ("confirmed", "uncertain"):
            # The reservation charged the tick even when submit's outcome is
            # unknown. The confirmed counter remains limited to returned procs.
            tick_slots += 1
        refreshed = _refresh_snapshot(log)
        if refreshed is None or outcome in ("uncertain", "stop"):
            break
        snapshot = refreshed
    return _counters(admitted, 0, 0, retired)


def collect_dry_run_input(
    inventory_stores: list[tuple[str, Path | str]],
    *,
    log: Any = None,
    now_unix: int | None = None,
) -> dict[str, Any]:
    """Assemble the admission evaluator input without mutating anything.

    Used by ``sase bead approved-launch dry-run`` and status-adjacent
    tooling. Store-read failures warn (when *log* is given) and hold the
    affected grants, exactly like the tick.
    """
    diagnostic_log = log or _quiet_log()
    project_beads, statuses = _read_project_beads(diagnostic_log, inventory_stores)
    live = _safe_live_agents(diagnostic_log)
    done = _safe_done_markers(diagnostic_log)
    snapshot = status()
    grants = [
        row
        for row in snapshot.get("grants", [])
        if isinstance(row, dict) and row.get("state") in _ACTIVE_GRANT_STATES
    ]
    return build_evaluation_input(
        project_beads=project_beads,
        launch_proofs=_launch_proofs(grants, statuses, live, done),
        snapshot=snapshot,
        now_unix=now_unix,
    )


class _QuietLog:
    """Log sink that drops admission diagnostics."""

    def warning(self, _message: str) -> None:
        return None

    def info(self, _message: str) -> None:
        return None


def _quiet_log() -> _QuietLog:
    return _QuietLog()


def _read_project_beads(
    log: Any, inventory_stores: list[tuple[str, Path | str]]
) -> tuple[list[dict[str, Any]], dict[tuple[str, str], Issue]]:
    """Read every project store into evaluator wire dicts."""
    project_beads: list[dict[str, Any]] = []
    statuses: dict[tuple[str, str], Issue] = {}
    for project_name, beads_dir in inventory_stores:
        try:
            issues = _list_project_issues(beads_dir)
        except Exception as exc:  # noqa: BLE001 - one store never stops admission.
            log.warning(
                f"[bead_task_triage] approved launch could not read "
                f"{project_name}: {exc}"
            )
            raise RuntimeError(f"bead store {project_name} could not be read") from exc
        project_beads.append(
            {
                "project": project_name,
                "issues": [issue_to_evaluator_dict(issue) for issue in issues],
            }
        )
        for issue in issues:
            statuses[(project_name, issue.id)] = issue
    return project_beads, statuses


def _safe_live_agents(log: Any) -> dict[tuple[str, str], str]:
    try:
        return dict(_live_agent_beads())
    except Exception as exc:  # noqa: BLE001 - proof degrades, never fails.
        log.warning(f"[bead_task_triage] approved launch live-agent scan failed: {exc}")
        raise RuntimeError("live-agent scan failed") from exc


def _safe_done_markers(log: Any) -> set[tuple[str, str]]:
    try:
        return set(_done_marker_beads())
    except Exception as exc:  # noqa: BLE001 - proof degrades, never fails.
        log.warning(
            f"[bead_task_triage] approved launch done-marker scan failed: {exc}"
        )
        raise RuntimeError("done-marker scan failed") from exc


def _launch_proofs(
    grants: list[dict[str, Any]],
    statuses: dict[tuple[str, str], Issue],
    live: dict[tuple[str, str], str],
    done: set[tuple[str, str]],
) -> list[dict[str, Any]]:
    """Return launch-proof facts for every active grant."""
    proofs: list[dict[str, Any]] = []
    for grant in grants:
        project = str(grant.get("project"))
        bead_id = str(grant.get("bead_id"))
        key = (project, bead_id)
        issue = statuses.get(key)
        proofs.append(
            {
                "project": project,
                "bead_id": bead_id,
                "live_agent_named_bead": key in live,
                "done_marker_exists": key in done
                or (issue is not None and issue.status in _PROOF_STATUSES),
            }
        )
    return proofs


def _apply_retire_decisions(
    log: Any,
    grants: list[dict[str, Any]],
    by_key: dict[tuple[str, str], dict[str, Any]],
    retired_keys: set[tuple[str, str]],
    snapshot: dict[str, Any],
) -> int:
    """Retire grants the evaluator retired; prove proven launches."""
    retired = 0
    reservations = {
        (str(row.get("project")), str(row.get("request_id"))): row
        for row in snapshot.get("reservations", [])
        if isinstance(row, dict)
    }
    for grant in grants:
        key = (str(grant.get("project")), str(grant.get("request_id")))
        decision = by_key.get(key)
        if (
            decision is None
            or decision.get("verdict") != "retire"
            or key in retired_keys
        ):
            continue
        reservation = reservations.get(key)
        if reservation is not None and reservation.get("state") not in (
            "launched",
            "released",
        ):
            if decision.get("reason_code") == "launch_proven":
                try:
                    _mark_launched(key[0], key[1])
                except Exception as exc:  # noqa: BLE001 - retry next pass.
                    log.warning(
                        f"[bead_task_triage] approved launch could not mark "
                        f"{key[1]} launched: {exc}"
                    )
                    continue
            else:
                # The grant is going away but an unproven reservation blocks
                # the retire: release it so the grant retires instead of
                # wedging on an unproven hold.
                try:
                    _release(key[0], key[1])
                except Exception as exc:  # noqa: BLE001 - retry next pass.
                    log.warning(
                        f"[bead_task_triage] approved launch could not "
                        f"release {key[1]}: {exc}"
                    )
                    continue
        try:
            retire_grant(key[0], key[1])
        except Exception as exc:  # noqa: BLE001 - retry next pass.
            log.warning(
                f"[bead_task_triage] approved launch could not retire {key[1]}: {exc}"
            )
            continue
        retired_keys.add(key)
        retired += 1
    return retired


def _first_admit(
    grants: list[dict[str, Any]],
    by_key: dict[tuple[str, str], dict[str, Any]],
    snapshot: dict[str, Any],
    attempted: set[tuple[str, str]],
) -> dict[str, Any] | None:
    """Return the first grant the evaluator admits, in journal order."""
    for grant in grants:
        key = (str(grant.get("project")), str(grant.get("request_id")))
        decision = by_key.get(key)
        if (
            decision is not None
            and decision.get("verdict") == "admit"
            and key not in attempted
            and not _already_reserved(snapshot, key[0], key[1])
        ):
            return grant
    return None


def _apply_admit(log: Any, grant: dict[str, Any], snapshot: dict[str, Any]) -> str:
    """Reserve and submit once; return confirmed, uncertain, blocked, or stop."""
    from sase.bead.task_launch import TaskLaunchBlocked

    project = str(grant.get("project"))
    request_id = str(grant.get("request_id"))
    bead_id = str(grant.get("bead_id"))
    now_unix = current_time_unix()
    if _already_reserved(snapshot, project, request_id):
        return "stop"
    try:
        reservation = _reserve(project, request_id, bead_id, now_unix)
        created = True
    except Exception as exc:  # noqa: BLE001 - a concurrent pass may hold it.
        if _already_reserved(snapshot, project, request_id):
            log.warning(
                f"[bead_task_triage] approved launch {bead_id} already "
                f"reserved; leaving it for proof."
            )
            return "stop"
        log.warning(
            f"[bead_task_triage] approved launch could not reserve {bead_id}: {exc}"
        )
        return "stop"
    if reservation.get("state") != "reserved":
        log.warning(
            f"[bead_task_triage] approved launch {bead_id} reservation was "
            "already settled; leaving it for proof."
        )
        return "stop"
    try:
        proc = _submit_task_launch(project, bead_id)
    except TaskLaunchBlocked as exc:
        # The blocker check runs before any proc exists, so nothing was
        # submitted: release the reservation and let the next pass retire
        # the grant instead of wedging on an unproven hold.
        log.warning(
            f"[bead_task_triage] approved launch submit refused for {bead_id}: {exc}"
        )
        _release_after_known_failure(log, project, request_id, created)
        return "blocked"
    except Exception as exc:  # noqa: BLE001 - unknown ack stays reserved.
        # Unknown submit outcome (a proc may exist): fail closed and leave
        # the reservation reserved. The next pass proves it or a human
        # resolves it; nothing is ever submitted twice.
        log.warning(
            f"[bead_task_triage] approved launch submit failed for {bead_id}: {exc}"
        )
        return "uncertain"
    try:
        _mark_submitted(project, request_id, str(proc.proc_id), now_unix)
    except Exception as exc:  # noqa: BLE001 - unknown ack stays reserved.
        log.warning(
            f"[bead_task_triage] approved launch submitted {bead_id} but "
            f"the acknowledgement is unknown: {exc}"
        )
        return "confirmed"
    return "confirmed"


def _already_reserved(snapshot: dict[str, Any], project: str, request_id: str) -> bool:
    return any(
        isinstance(row, dict)
        and row.get("project") == project
        and row.get("request_id") == request_id
        for row in snapshot.get("reservations", [])
    )


def _release_after_known_failure(
    log: Any, project: str, request_id: str, created: bool
) -> None:
    """Release a reservation no submit ever consumed.

    The grant retires on the next pass so the bridge can grant again under
    a new request; a failed submit never wedges on an unproven hold.
    """
    if not created:
        return
    binding = require_rust_binding("approved_launch_release")
    try:
        binding(
            str(approved_launch_journal_path()),
            project,
            request_id,
        )
    except Exception as exc:  # noqa: BLE001 - retry next pass.
        log.warning(
            f"[bead_task_triage] approved launch could not release {request_id}: {exc}"
        )


def _refresh_snapshot(log: Any) -> dict[str, Any] | None:
    try:
        return status()
    except Exception as exc:  # noqa: BLE001 - stale facts never authorize work.
        log.warning(f"[bead_task_triage] approved launch status refresh failed: {exc}")
        return None


def _count_waiting(
    grants: list[dict[str, Any]],
    by_key: dict[tuple[str, str], dict[str, Any]],
) -> tuple[int, int]:
    """Return ``(held, deferred)`` for the latest decisions."""
    held = 0
    deferred = 0
    for grant in grants:
        key = (str(grant.get("project")), str(grant.get("request_id")))
        verdict = (by_key.get(key) or {}).get("verdict")
        if verdict == "hold":
            held += 1
        elif verdict == "defer":
            deferred += 1
    return held, deferred


def _counters(admitted: int, held: int, deferred: int, retired: int) -> dict[str, int]:
    """Return only nonzero admission counters for the chop result."""
    counters: dict[str, int] = {}
    if admitted:
        counters["admitted"] = admitted
    if held:
        counters["admission_held"] = held
    if deferred:
        counters["admission_deferred"] = deferred
    if retired:
        counters["admission_retired"] = retired
    return counters


__all__ = ["collect_dry_run_input", "run_approved_launch_admission"]
