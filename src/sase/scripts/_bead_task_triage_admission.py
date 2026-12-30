"""One approved-launch admission pass, shared by two scheduler jobs.

The ``approved_launch_admission`` job runs it as soon as a grant is recorded.
TaskTriage runs it at the end of its reconcile, so grants are admitted with
that job disabled too. One host-wide lock lets one pass run at a time, whoever
runs it. With the ``approved_launch`` beta flag off a pass does nothing.

For each granted bead in journal order the core evaluator decides admit,
hold, defer, or retire. An admitted launch passes four durable steps:

1. Reserve ``(project, request_id)`` idempotently; the row says ``preparing``.
2. Lease and prepare a checkout.
3. Record the planned proc ID; the row says ``submitting``.
4. Submit that proc and record the acknowledgement.

A crash before step 3 provably submitted nothing, so the evaluator admits the
reservation again as ``submit_resumable`` for a bounded time and a later pass
finishes the launch, from either job. That is safe because the admission lock
is held for the whole pass: the interrupted submitter is gone before another
pass starts.

From step 3 on, a proc may exist, so the launch is never submitted again. The
reservation stays reserved until a later pass proves the launch (a live agent
names the bead, the bead is in progress, or a done marker exists) or a human
resolves it. A launch refused for an open blocker releases its reservation, so
the next pass retires the grant instead of wedging on an unproven hold.

The launch proc can also record that it started no agent. That verified refusal
settles the failed attempt even when a blocker, a source hold or a cap would hold
new work: the evaluator answers ``launch_refused``, the reservation is released,
and the grant retires. Its daily slot stays spent, and nothing is submitted again.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass
from pathlib import Path
from time import monotonic
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from sase.bead.model import Issue
    from sase.core.agent_scan_wire import AgentArtifactRecordWire

from sase.bead.approved_launch import (
    launch_refusal,
    approved_launch_journal_path,
    build_evaluation_input,
    evaluate,
    issue_to_evaluator_dict,
    current_time_unix,
    retire_grant,
    status,
)
from sase.core.rust import require_rust_binding
from sase.scripts._approved_launch_lock import admission_lock

ADMISSION_BUSY = "admission_busy"
_ACTIVE_GRANT_STATES = ("granted", "admitted")
_SUBMIT_RESUMABLE = "submit_resumable"
_ADMISSION_PASS_BUDGET_SECONDS = 45.0


def _flag_enabled() -> bool:
    """Return whether approved launches may be admitted at all.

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


def _active_grants(snapshot: dict[str, Any]) -> list[dict[str, Any]]:
    return [
        row
        for row in snapshot.get("grants", [])
        if isinstance(row, dict) and row.get("state") in _ACTIVE_GRANT_STATES
    ]


def _launch_fact_records(projects: tuple[str, ...]) -> list[AgentArtifactRecordWire]:
    """Walk all workflows for marker presence without parsing marker payloads."""
    from sase.core.agent_scan_facade import scan_agent_artifacts
    from sase.core.agent_scan_wire import AgentArtifactScanOptionsWire
    from sase.core.paths import sase_projects_dir

    options = AgentArtifactScanOptionsWire(
        only_projects=projects,
        include_done_markers=False,
        include_prompt_step_markers=False,
        include_raw_prompt_snippets=False,
        include_workflow_state=False,
        include_waiting=False,
    )
    return scan_agent_artifacts(sase_projects_dir(), options).records


def _submit_task_launch(
    project: str, bead_id: str, before_submit: Callable[[str], None]
) -> Any:
    from sase.bead.task_launch import submit_task_launch_for_project

    return submit_task_launch_for_project(
        project, bead_id, origin="api", before_submit=before_submit
    )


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


def _mark_submitting(project: str, request_id: str, proc_id: str) -> None:
    """Record the imminent submit; raise unless that one submit is allowed."""
    binding = require_rust_binding("approved_launch_mark_submitting")
    binding(
        str(approved_launch_journal_path()),
        project,
        request_id,
        proc_id,
    )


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


@dataclass(frozen=True)
class _JobLog:
    """Name the job that runs the pass on every line it logs."""

    log: Any
    job: str

    def info(self, message: str) -> None:
        self.log.info(f"[{self.job}] {message}")

    def warning(self, message: str) -> None:
        self.log.warning(f"[{self.job}] {message}")


def run_approved_launch_admission(
    runtime: Any,
    *,
    inventory_stores: Iterable[tuple[str, Path | str]],
) -> dict[str, int]:
    """Run one admission pass; return nonzero chop-result counters.

    Returns ``{}`` when the flag is off or there is nothing to evaluate, so
    the tick summary is unchanged unless admission ran. While another pass is
    running, returns ``ADMISSION_BUSY`` at once. *inventory_stores* is read
    only when a grant is active.
    """
    if not _flag_enabled():
        return {}
    log = _JobLog(runtime.log, runtime.name)
    with admission_lock() as holder:
        if holder is not None:
            log.info(f"approved launch: nothing checked, {holder}")
            return {ADMISSION_BUSY: 1}
        return _run_pass(log, inventory_stores)


def _run_pass(
    log: _JobLog, inventory_stores: Iterable[tuple[str, Path | str]]
) -> dict[str, int]:
    started = monotonic()
    try:
        snapshot = status()
        grants = _active_grants(snapshot)
        # Terminal reservations stay in the journal forever. A reservation only
        # needs attention while its grant is active.
        if not grants:
            return {}
        stores = list(inventory_stores)
    except Exception as exc:  # noqa: BLE001 - admission fails closed.
        log.warning(f"approved launch unavailable: {exc}")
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
            grants = _active_grants(snapshot)
            if not grants:
                return _counters(admitted, 0, 0, retired)
        try:
            # Read before the bead and launch proofs, which always win.
            refusals = _launch_refusals(snapshot, grants)
            project_beads = _read_project_beads(log, stores)
            proofs = _launch_proofs(grants)
        except RuntimeError as exc:
            log.warning(f"approved launch facts unavailable: {exc}")
            break
        observed_at = current_time_unix()
        try:
            evaluation_input = build_evaluation_input(
                project_beads=project_beads,
                launch_proofs=proofs,
                launch_refusals=[refusal.identity for refusal in refusals],
                tick_admitted=tick_slots,
                snapshot=snapshot,
                now_unix=observed_at,
            )
            decisions = evaluate(evaluation_input, now_unix=observed_at)
        except Exception as exc:  # noqa: BLE001 - one bad pass holds.
            log.warning(f"approved launch evaluate failed: {exc}")
            break
        by_key = {
            (str(d.get("project")), str(d.get("request_id"))): d
            for d in decisions
            if isinstance(d, dict)
        }
        newly_retired = _apply_retire_decisions(
            log, grants, by_key, retired_keys, snapshot, refusals
        )
        retired += newly_retired
        if newly_retired:
            continue
        eligible = _eligible_admits(grants, by_key, snapshot, attempted)
        target = next(eligible, None)
        if target is None or monotonic() - started >= _ADMISSION_PASS_BUDGET_SECONDS:
            held, deferred = _count_waiting(grants, by_key)
            if target is not None:
                log.info(
                    "approved launch: pass budget "
                    f"({_ADMISSION_PASS_BUDGET_SECONDS:g}s) spent; "
                    "remaining grants wait for the next pass"
                )
                deferred += 1 + sum(1 for _ in eligible)
            return _counters(admitted, held, deferred, retired)
        key = (str(target.get("project")), str(target.get("request_id")))
        attempted.add(key)
        outcome = _apply_admit(log, target, by_key[key], snapshot)
        if outcome == "confirmed":
            admitted += 1
        if outcome in ("confirmed", "uncertain"):
            # The reservation charged the tick even when submit's outcome is
            # unknown. The confirmed counter remains limited to returned procs.
            tick_slots += 1
        if outcome in ("uncertain", "stop"):
            break
    return _counters(admitted, 0, 0, retired)


def collect_dry_run_input(
    inventory_stores: list[tuple[str, Path | str]],
    *,
    log: Any = None,
    now_unix: int | None = None,
) -> dict[str, Any]:
    """Assemble the admission evaluator input without mutating anything.

    Used by ``sase bead approved-launch dry-run`` and status-adjacent
    tooling. Store or launch proof failures raise rather than returning
    incomplete facts.
    """
    snapshot = status()
    grants = _active_grants(snapshot)
    refusals = _launch_refusals(snapshot, grants)
    project_beads = _read_project_beads(log or _quiet_log(), inventory_stores)
    return build_evaluation_input(
        project_beads=project_beads,
        launch_proofs=_launch_proofs(grants),
        launch_refusals=[refusal.identity for refusal in refusals],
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
) -> list[dict[str, Any]]:
    """Read every project store into evaluator wire dicts."""
    project_beads: list[dict[str, Any]] = []
    for project_name, beads_dir in inventory_stores:
        try:
            issues = _list_project_issues(beads_dir)
        except Exception as exc:  # noqa: BLE001 - one store never stops admission.
            log.warning(f"approved launch could not read {project_name}: {exc}")
            raise RuntimeError(f"bead store {project_name} could not be read") from exc
        project_beads.append(
            {
                "project": project_name,
                "issues": [issue_to_evaluator_dict(issue) for issue in issues],
            }
        )
    return project_beads


def _launch_proofs(grants: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Derive both proofs from one fresh filesystem scan of the grants' projects."""
    projects = tuple(sorted({str(grant.get("project")) for grant in grants}))
    if not projects:
        return []  # An empty only_projects filter would walk every project.
    try:
        from sase.bead.work_liveness import live_bead_owners

        records = _launch_fact_records(projects)
        live = live_bead_owners(records)
        done = {
            (record.project_name, meta.bead_id)
            for record in records
            if record.has_done_marker
            and (meta := record.agent_meta) is not None
            and meta.bead_id
        }
    except Exception as exc:  # noqa: BLE001 - incomplete proof must stop admission.
        raise RuntimeError(f"launch proof scan failed: {exc}") from exc

    proofs: list[dict[str, Any]] = []
    for grant in grants:
        project = str(grant.get("project"))
        bead_id = str(grant.get("bead_id"))
        key = (project, bead_id)
        proofs.append(
            {
                "project": project,
                "bead_id": bead_id,
                "live_agent_named_bead": key in live,
                "done_marker_exists": key in done,
            }
        )
    return proofs


@dataclass(frozen=True)
class _RefusedAttempt:
    """One reservation whose exact proc recorded that it started no agent."""

    identity: dict[str, str]
    reason: str


def _launch_refusals(
    snapshot: dict[str, Any], grants: list[dict[str, Any]]
) -> list[_RefusedAttempt]:
    """Read the refusal of each active grant's submitted attempt, if any.

    Core decides which reservation states a refusal may settle.
    """
    active = {
        (str(grant.get("project")), str(grant.get("request_id"))): grant
        for grant in grants
    }
    refused: list[_RefusedAttempt] = []
    for row in snapshot.get("reservations", []):
        if not isinstance(row, dict) or row.get("state") == "launched":
            continue
        project, request_id = str(row.get("project")), str(row.get("request_id"))
        grant = active.get((project, request_id))
        bead_id, proc_id = row.get("bead_id"), row.get("proc_id")
        if (
            grant is None
            or not isinstance(bead_id, str)
            or bead_id != grant.get("bead_id")
            or not isinstance(proc_id, str)
            or not proc_id.strip()
        ):
            continue
        found = launch_refusal(project, bead_id, proc_id)
        if found is None:
            continue
        refused.append(
            _RefusedAttempt(
                identity={
                    "project": project,
                    "request_id": request_id,
                    "bead_id": bead_id,
                    "proc_id": proc_id,
                },
                reason=found["reason"],
            )
        )
    return refused


def _apply_retire_decisions(
    log: Any,
    grants: list[dict[str, Any]],
    by_key: dict[tuple[str, str], dict[str, Any]],
    retired_keys: set[tuple[str, str]],
    snapshot: dict[str, Any],
    refusals: list[_RefusedAttempt],
) -> int:
    """Retire grants the evaluator retired; prove proven launches."""
    retired = 0
    refusal_reasons = {
        (item.identity["project"], item.identity["request_id"]): item.reason
        for item in refusals
    }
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
                        f"approved launch could not mark {key[1]} launched: {exc}"
                    )
                    continue
            else:
                # The grant is going away but an unproven reservation blocks
                # the retire: release it so the grant retires instead of
                # wedging on an unproven hold.
                try:
                    _release(key[0], key[1])
                except Exception as exc:  # noqa: BLE001 - retry next pass.
                    log.warning(f"approved launch could not release {key[1]}: {exc}")
                    continue
        try:
            retire_grant(key[0], key[1])
        except Exception as exc:  # noqa: BLE001 - retry next pass.
            log.warning(f"approved launch could not retire {key[1]}: {exc}")
            continue
        if decision.get("reason_code") == "launch_refused":
            log.info(
                f"approved launch settled {grant.get('bead_id')}: "
                f"no agent started, {refusal_reasons.get(key, 'launch refused')}"
            )
        retired_keys.add(key)
        retired += 1
    return retired


def _eligible_admits(
    grants: list[dict[str, Any]],
    by_key: dict[tuple[str, str], dict[str, Any]],
    snapshot: dict[str, Any],
    attempted: set[tuple[str, str]],
) -> Iterator[dict[str, Any]]:
    """Yield unattempted admits, new or resumable, in journal order."""
    for grant in grants:
        key = (str(grant.get("project")), str(grant.get("request_id")))
        decision = by_key.get(key)
        if (
            decision is not None
            and decision.get("verdict") == "admit"
            and key not in attempted
            and _may_submit(decision, snapshot, key[0], key[1])
        ):
            yield grant


def _may_submit(
    decision: dict[str, Any], snapshot: dict[str, Any], project: str, request_id: str
) -> bool:
    """Return whether an admit is new, or resumes a launch that never submitted.

    Any other existing reservation is left alone until proof or a human.
    """
    return decision.get("reason_code") == _SUBMIT_RESUMABLE or not _already_reserved(
        snapshot, project, request_id
    )


def _apply_admit(
    log: Any,
    grant: dict[str, Any],
    decision: dict[str, Any],
    snapshot: dict[str, Any],
) -> str:
    """Reserve or resume, then submit once.

    Returns confirmed, uncertain, blocked, or stop.
    """
    from sase.bead.task_launch import TaskLaunchBlocked

    project = str(grant.get("project"))
    request_id = str(grant.get("request_id"))
    bead_id = str(grant.get("bead_id"))
    now_unix = current_time_unix()
    if not _may_submit(decision, snapshot, project, request_id):
        return "stop"
    try:
        # Replaying an existing reservation returns it without a new debit.
        reservation = _reserve(project, request_id, bead_id, now_unix)
    except Exception as exc:  # noqa: BLE001 - an unreserved launch never submits.
        log.warning(f"approved launch could not reserve {bead_id}: {exc}")
        return "stop"
    if (
        reservation.get("state") != "reserved"
        or reservation.get("submit_phase") != "preparing"
    ):
        log.warning(
            f"approved launch {bead_id} reservation was "
            "already submitted or settled; leaving it for proof."
        )
        return "stop"
    if decision.get("reason_code") == _SUBMIT_RESUMABLE:
        log.info(
            f"approved launch resuming {bead_id}: "
            "an earlier pass stopped before submitting it"
        )
    marked = False

    def _before_submit(proc_id: str) -> None:
        nonlocal marked
        _mark_submitting(project, request_id, proc_id)
        marked = True

    try:
        proc = _submit_task_launch(project, bead_id, _before_submit)
    except TaskLaunchBlocked as exc:
        # The blocker check runs before any proc exists, so nothing was
        # submitted: release the reservation and let the next pass retire
        # the grant instead of wedging on an unproven hold.
        log.warning(f"approved launch submit refused for {bead_id}: {exc}")
        _release_after_known_failure(log, project, request_id)
        return "blocked"
    except Exception as exc:  # noqa: BLE001 - unknown ack stays reserved.
        if not marked:
            # Nothing was submitted, and the reservation still says so. End
            # the pass: a failed lease or journal may affect every grant.
            log.warning(
                f"approved launch did not submit {bead_id}; "
                f"a later pass may resume it: {exc}"
            )
            return "stop"
        # Unknown submit outcome (a proc may exist): fail closed and leave
        # the reservation reserved. The next pass proves it or a human
        # resolves it; nothing is ever submitted twice.
        log.warning(f"approved launch submit failed for {bead_id}: {exc}")
        return "uncertain"
    try:
        _mark_submitted(project, request_id, str(proc.proc_id), now_unix)
    except Exception as exc:  # noqa: BLE001 - unknown ack stays reserved.
        log.warning(
            f"approved launch submitted {bead_id} but "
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


def _release_after_known_failure(log: Any, project: str, request_id: str) -> None:
    """Release a reservation no submit ever consumed.

    The grant retires on the next pass so the bridge can grant again under
    a new request; a failed submit never wedges on an unproven hold.
    """
    binding = require_rust_binding("approved_launch_release")
    try:
        binding(
            str(approved_launch_journal_path()),
            project,
            request_id,
        )
    except Exception as exc:  # noqa: BLE001 - retry next pass.
        log.warning(f"approved launch could not release {request_id}: {exc}")


def _refresh_snapshot(log: Any) -> dict[str, Any] | None:
    try:
        return status()
    except Exception as exc:  # noqa: BLE001 - stale facts never authorize work.
        log.warning(f"approved launch status refresh failed: {exc}")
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
