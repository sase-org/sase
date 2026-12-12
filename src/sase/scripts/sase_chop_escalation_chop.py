#!/usr/bin/env python3
"""Reconcile escalation incidents and recover eligible stranded leaves."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
import time
from typing import Any
from uuid import NAMESPACE_URL, uuid4, uuid5

from sase.agent.escalation_facts import EscalationFacts
from sase.agent.escalation_ledger import (
    apply_incident_event,
    arm_strand_rollout_cutoff,
    boundary_was_published,
    cancel_incident,
    eligibility_ledger_view,
    fail_incident,
    incident_by_id,
    launch_incident,
    list_incidents,
    mark_boundary_published,
    stamp_event,
)
from sase.agent.escalation_strand_facts import strand_eligibility
from sase.agent.names import find_named_agent
from sase.agent.names._lookup_named import AgentNamedLookupUnavailable
from sase.bead.cross_project import BeadStoreSnapshot, enabled_project_store_snapshots
from sase.bead.stranded_facts import collect_stranded_work_input
from sase.chops.builtin import BuiltinChopRuntime, builtin_chop, run_builtin_chop
from sase.chops.sdk import ChopResultBuilder
from sase.config import get_escalation_config
from sase.core.escalation_facade import escalation_decision
from sase.notification_gates.durability import file_lock
from sase.core.stranded_work_facade import StrandedWorkVerdict, reduce_stranded_work
from sase.notifications.models import Notification, normalize_notification_tags
from sase.notifications.store import reconcile_notification_rows
from sase.procs.models import ACTIVE_PROC_STATUSES, Proc
from sase.procs.store import get_proc
from sase.scripts._escalation_chop_state import (
    STATE_FILENAME,
    EscalationChopCursor,
    read_cursor,
    rotate_after,
    rotate_to,
    write_cursor,
)

CHOP_NAME = "escalation_chop"
_PASS_WORK_BUDGET_SECONDS = 30.0
_SETTLEMENT_GRACE_SECONDS = 120.0
_LOCK_FILENAME = "escalation_chop.lock"


@dataclass
class _Counts:
    projects: int = 0
    incidents: int = 0
    reconciled: int = 0
    reserved: int = 0
    examined: int = 0
    eligible: int = 0
    skipped: int = 0
    submission_attempts: int = 0
    submitted: int = 0
    failed: int = 0
    cancelled: int = 0
    forwarded: int = 0
    boundaries: int = 0
    deferred: int = 0
    warnings: list[str] = field(default_factory=list)

    def fields(self) -> dict[str, int]:
        return {
            "projects": self.projects,
            "incidents": self.incidents,
            "reconciled": self.reconciled,
            "reserved": self.reserved,
            "examined": self.examined,
            "eligible": self.eligible,
            "skipped": self.skipped,
            "submission_attempts": self.submission_attempts,
            "submitted": self.submitted,
            "failed": self.failed,
            "cancelled": self.cancelled,
            "forwarded": self.forwarded,
            "boundaries": self.boundaries,
            "deferred": self.deferred,
        }


def _project_key(snapshot: BeadStoreSnapshot) -> str:
    return snapshot.origin.project_key


def _epoch(value: object) -> float | None:
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        parsed = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=UTC)
    return parsed.timestamp()


def _proc_for_incident(incident: dict[str, Any]) -> Proc | None:
    from sase.agent.strand_escalation_launch import strand_launch_proc_id

    launch_identity = incident.get("launch_identity")
    proc_id = (
        launch_identity.strip()
        if isinstance(launch_identity, str) and launch_identity.strip()
        else strand_launch_proc_id(str(incident.get("incident_id") or ""))
    )
    return get_proc(proc_id)


def _publish_boundary(incident: dict[str, Any], *, now: float) -> bool:
    """Publish a stable human boundary for a failed or stopped incident."""
    incident_id = str(incident.get("incident_id") or "").strip()
    if not incident_id:
        return False
    if boundary_was_published(incident_id):
        return False
    state = str(incident.get("state") or "")
    reason = str(incident.get("reason") or "successor failed").strip()
    if state == "cancelled":
        headline = "escalation stopped"
    else:
        headline = f"escalation failed: {reason}"
    payload = incident.get("payload")
    payload = payload if isinstance(payload, dict) else {}
    notes = [
        f"Escalation boundary for incident {incident_id}",
        headline,
    ]
    project = payload.get("project")
    bead_id = payload.get("bead_id")
    if isinstance(project, str) and isinstance(bead_id, str):
        notes.append(f"Stranded work: {project}:{bead_id}")
    if incident.get("to_rung"):
        notes.append(f"Requested floor: {incident['to_rung']}")
    questions = payload.get("questions_json")
    if isinstance(questions, list):
        for question in questions:
            if not isinstance(question, dict):
                continue
            text = question.get("question") or question.get("text")
            if isinstance(text, str) and text.strip():
                notes.append(f"Boundary question: {text.strip()}")
    files: list[str] = []
    artifact_dir = payload.get("last_turn_artifact_dir")
    if isinstance(artifact_dir, str) and artifact_dir:
        files.append(artifact_dir)
    key = f"escalation:boundary:{incident_id}"
    notification = Notification(
        id=str(uuid5(NAMESPACE_URL, f"sase:{key}")),
        timestamp=datetime.fromtimestamp(now, tz=UTC).isoformat(timespec="seconds"),
        sender="escalation_chop",
        icon="!",
        color="#D14343",
        notes=notes,
        files=files,
        tags=normalize_notification_tags(["escalation", "boundary", state]),
        action_data={"incident_id": incident_id},
        dedup_key=key,
    )
    reconcile_notification_rows([notification], refresh_files=True)
    mark_boundary_published(incident_id)
    return True


def _finish_failure(
    incident_id: str,
    reason: str,
    *,
    stopped: bool,
    counts: _Counts,
    now: float,
) -> None:
    transition = (
        cancel_incident(incident_id, reason)
        if stopped
        else fail_incident(incident_id, reason)
    )
    if transition is None:
        return
    incident = transition.get("incident")
    if not isinstance(incident, dict):
        incident = incident_by_id(incident_id)
    if incident is None:
        return
    if stopped:
        counts.cancelled += 1
    else:
        counts.failed += 1
    if incident.get("state") in {"failed", "cancelled"} and _publish_boundary(
        incident, now=now
    ):
        counts.boundaries += 1


def _launch_reserved(incident: dict[str, Any], *, counts: _Counts) -> bool:
    """Submit the stable proc for a reserved strand incident."""
    from sase.agent.strand_escalation_launch import (
        launch_strand_escalation,
        strand_launch_proc_id,
        strand_successor_name,
    )

    payload = incident.get("payload")
    if not isinstance(payload, dict):
        raise ValueError("reserved strand incident has no launch payload")
    project = payload.get("project")
    bead_id = payload.get("bead_id")
    last_turn = payload.get("last_turn")
    cause = payload.get("cause")
    if not isinstance(project, str) or not project.strip():
        raise ValueError("reserved strand incident is missing its project")
    if not isinstance(bead_id, str) or not bead_id.strip():
        raise ValueError("reserved strand incident is missing its bead id")
    if not isinstance(last_turn, str) or not last_turn.strip():
        raise ValueError("reserved strand incident is missing its last turn")
    if not isinstance(cause, str) or not cause.strip():
        raise ValueError("reserved strand incident has incomplete launch facts")
    counts.submission_attempts += 1
    proc = launch_strand_escalation(
        project.strip(),
        bead_id.strip(),
        incident=incident,
        last_turn=last_turn.strip(),
        cause=cause.strip(),
    )
    counts.submitted += 1
    result = launch_incident(
        incident_id=str(incident["incident_id"]),
        staged_identity=str(incident.get("staged_identity") or ""),
        launch_identity=str(
            getattr(proc, "proc_id", None)
            or strand_launch_proc_id(str(incident["incident_id"]))
        ),
        successor=strand_successor_name(str(incident["incident_id"])),
    )
    if result is None:
        raise RuntimeError("reserved incident disappeared after durable submission")
    return True


def _reconcile_one(incident: dict[str, Any], *, now: float, counts: _Counts) -> bool:
    """Reconcile one stored incident; return whether it submitted a proc."""
    state = str(incident.get("state") or "")
    incident_id = str(incident.get("incident_id") or "")
    if not incident_id:
        return False
    if state in {"failed", "cancelled"}:
        if _publish_boundary(incident, now=now):
            counts.boundaries += 1
        return False
    trigger = str(incident.get("trigger") or "")
    proc: Proc | None = None
    if trigger == "strand":
        from sase.agent.strand_escalation_launch import (
            strand_launch_proc_id,
            strand_successor_name,
        )

        try:
            proc = _proc_for_incident(incident)
        except Exception as exc:  # noqa: BLE001 - keep the incident for a later pass.
            counts.deferred += 1
            counts.warnings.append(f"{incident_id}: proc lookup failed: {exc}")
            return False
        successor_name = str(
            incident.get("successor") or strand_successor_name(incident_id)
        )
    else:
        successor_name = str(incident.get("successor") or "").strip()
    successor = None
    if successor_name:
        try:
            successor = find_named_agent(successor_name, include_dead=True)
        except AgentNamedLookupUnavailable as exc:
            counts.deferred += 1
            counts.warnings.append(f"{incident_id}: successor lookup incomplete: {exc}")
            return False
        except Exception as exc:  # noqa: BLE001 - keep the incident for a later pass.
            counts.deferred += 1
            counts.warnings.append(f"{incident_id}: successor lookup failed: {exc}")
            return False

    if state == "reserved":
        if trigger != "strand":
            return False
        from sase.agent.strand_escalation_launch import strand_launch_proc_id

        if successor is not None:
            launched = launch_incident(
                incident_id=incident_id,
                staged_identity=str(incident.get("staged_identity") or ""),
                launch_identity=str(
                    incident.get("launch_identity")
                    or (
                        proc.proc_id
                        if proc is not None
                        else strand_launch_proc_id(incident_id)
                    )
                ),
                successor=successor.name,
            )
            if launched is not None:
                counts.reconciled += 1
            return False
        if proc is not None:
            if proc.status in ACTIVE_PROC_STATUSES:
                return False
            if proc.status == "killed":
                _finish_failure(
                    incident_id,
                    proc.message or proc.stop_reason or "launch proc stopped",
                    stopped=True,
                    counts=counts,
                    now=now,
                )
                return False
            if proc.status == "error":
                _finish_failure(
                    incident_id,
                    proc.message or "launch proc failed",
                    stopped=False,
                    counts=counts,
                    now=now,
                )
                return False
            finished = _epoch(proc.finished_at or proc.settled_at)
            if finished is None or now - finished < _SETTLEMENT_GRACE_SECONDS:
                counts.deferred += 1
                return False
            _finish_failure(
                incident_id,
                "successor disappeared after launch proc completed",
                stopped=False,
                counts=counts,
                now=now,
            )
            return False
        try:
            _launch_reserved(incident, counts=counts)
        except Exception as exc:  # noqa: BLE001 - surface failure, then release waiters.
            _finish_failure(
                incident_id,
                f"launch submission failed: {exc}",
                stopped=False,
                counts=counts,
                now=now,
            )
        return counts.submission_attempts > 0

    if state != "launched":
        return False
    if successor is None:
        if proc is not None and proc.status in ACTIVE_PROC_STATUSES:
            return False
        anchor = _epoch(proc.finished_at if proc is not None else None) or _epoch(
            incident.get("updated_at") or incident.get("created_at")
        )
        if anchor is None or now - anchor < _SETTLEMENT_GRACE_SECONDS:
            counts.deferred += 1
            return False
        _finish_failure(
            incident_id,
            "successor disappeared",
            stopped=False,
            counts=counts,
            now=now,
        )
        return False
    if not successor.is_done:
        return False
    outcome = str(successor.outcome or "").strip().lower()
    if outcome in {"failed", "epic_launch_failed", "timeout", "lost"}:
        _finish_failure(
            incident_id,
            outcome,
            stopped=False,
            counts=counts,
            now=now,
        )
        return False
    if outcome in {"stopped", "killed", "cancelled", "canceled"}:
        _finish_failure(
            incident_id,
            outcome,
            stopped=True,
            counts=counts,
            now=now,
        )
        return False
    if outcome == "hijacked":
        return False
    try:
        from sase.agent.escalation_stage import maybe_resolve_escalation_incident

        maybe_resolve_escalation_incident(successor.artifacts_dir)
        refreshed = incident_by_id(incident_id)
        if refreshed is not None and refreshed.get("state") == "resolved":
            counts.reconciled += 1
    except Exception as exc:  # noqa: BLE001 - retry the transition on the next pass.
        counts.deferred += 1
        counts.warnings.append(f"{incident_id}: terminal resolution failed: {exc}")
    return False


def _reconcile_incidents(*, now: float, deadline: float, counts: _Counts) -> None:
    incidents = list_incidents()
    counts.incidents = len(incidents)
    for incident in incidents:
        if time.monotonic() >= deadline:
            counts.deferred += 1
            break
        try:
            submitted = _reconcile_one(incident, now=now, counts=counts)
        except Exception as exc:  # noqa: BLE001 - isolate one malformed incident.
            counts.failed += 1
            counts.warnings.append(
                f"{incident.get('incident_id', '<unknown>')}: reconciliation failed: {exc}"
            )
            submitted = False
        if submitted:
            break


def _forward_restranded(
    verdict: StrandedWorkVerdict,
    *,
    counts: _Counts,
) -> bool:
    """Stop another rung when an escalated successor itself re-strands."""
    if not verdict.last_turn_artifact_dir:
        return False
    from sase.agent.escalation_lineage import read_escalation_lineage

    lineage = read_escalation_lineage(verdict.last_turn_artifact_dir)
    if lineage is None or lineage.trigger != "strand":
        return False
    incident = incident_by_id(lineage.incident_id)
    if incident is None or incident.get("state") != "launched":
        return False
    rung = str(incident.get("to_rung") or "unknown")
    apply_incident_event(
        stamp_event(
            {
                "event": "forward",
                "incident_id": lineage.incident_id,
                "category": "stranded",
                "reason": f"already escalated to {rung}",
            }
        ),
        current=incident,
    )
    counts.forwarded += 1
    return True


def _reserve_and_launch(
    project: str,
    verdict: StrandedWorkVerdict,
    eligibility: dict[str, Any],
    facts: EscalationFacts,
    *,
    counts: _Counts,
    now: float,
) -> bool:
    decision = escalation_decision(facts.decision_request("strand"))
    if decision.get("verdict") != "escalate" or not isinstance(
        decision.get("concrete"), str
    ):
        counts.skipped += 1
        counts.warnings.append(
            f"{project}/{verdict.bead_id}: no concrete model at the strand floor"
        )
        return False
    episode_key = eligibility.get("episode_key")
    if not isinstance(episode_key, dict):
        counts.skipped += 1
        return False
    incident_id = str(uuid4())
    staged_identity = f"strand:{incident_id}"
    payload = {
        "project": project,
        "bead_id": verdict.bead_id,
        "stranded_since": verdict.since,
        "last_turn": verdict.last_turn or "unknown",
        "last_turn_artifact_dir": verdict.last_turn_artifact_dir,
        "cause": verdict.reason or "kept",
    }
    transition = apply_incident_event(
        stamp_event(
            {
                "event": "reserve",
                "incident_id": incident_id,
                "trigger": "strand",
                "episode_key": episode_key,
                "from_rung": decision.get("from_rung"),
                "to_rung": decision.get("to_rung")
                or facts.policy.get("floors", {}).get("strand"),
                "concrete": decision.get("concrete"),
                "provider_switched": bool(decision.get("provider_switched")),
                "policy_digest": decision.get("policy_digest"),
                "predecessor": verdict.last_turn or "unknown",
                "payload": payload,
                "staged_identity": staged_identity,
            }
        )
    )
    incident = transition.get("incident")
    if not isinstance(incident, dict):
        raise RuntimeError("strand reservation produced no incident")
    counts.reserved += 1
    try:
        _launch_reserved(incident, counts=counts)
    except Exception as exc:  # noqa: BLE001 - failed launch restores the boundary.
        _finish_failure(
            incident_id,
            f"launch submission failed: {exc}",
            stopped=False,
            counts=counts,
            now=now,
        )
        return counts.submission_attempts > 0
    return True


def _persist_cursor(path: Path, cursor: EscalationChopCursor, counts: _Counts) -> None:
    try:
        write_cursor(path, cursor)
    except Exception as exc:  # noqa: BLE001 - next pass safely restarts fairly.
        counts.warnings.append(f"failed to persist escalation cursor: {exc}")


def _run_locked(runtime: BuiltinChopRuntime) -> ChopResultBuilder:
    deadline = time.monotonic() + _PASS_WORK_BUDGET_SECONDS
    now = time.time()
    counts = _Counts()
    cursor_path = Path(runtime.context.state_dir) / STATE_FILENAME
    cursor = read_cursor(cursor_path)
    _reconcile_incidents(now=now, deadline=deadline, counts=counts)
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
        counts.failed += 1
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
            counts.failed += 1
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
            counts.failed += 1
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
                if _forward_restranded(verdict, counts=counts):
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
                submitted = _reserve_and_launch(
                    project,
                    verdict,
                    result,
                    strand_facts,
                    counts=counts,
                    now=now,
                )
            except Exception as exc:  # noqa: BLE001 - isolate one leaf.
                counts.failed += 1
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
    counts: _Counts,
    *,
    reason: str | None,
) -> ChopResultBuilder:
    for warning in counts.warnings:
        runtime.log.warning(f"[{CHOP_NAME}] {warning}")
    result = runtime.emit_summary(counts.fields(), reason=reason)
    if counts.failed:
        result.status = "check_error"
    return result


@builtin_chop(CHOP_NAME)
def _run(runtime: BuiltinChopRuntime) -> ChopResultBuilder:
    """Run one bounded fair pass; overlap never submits duplicate work."""
    if runtime.context.dry_run:
        return _finish(runtime, _Counts(), reason="dry_run")
    state_dir = Path(runtime.context.state_dir)
    try:
        with file_lock(state_dir / _LOCK_FILENAME, timeout=0.0):
            return _run_locked(runtime)
    except Exception as exc:  # lock contention is an intentional skipped tick.
        if getattr(exc, "code", None) == "lock_timeout":
            return _finish(runtime, _Counts(), reason="already_running")
        raise


def main() -> None:
    run_builtin_chop(CHOP_NAME)


if __name__ == "__main__":
    main()


__all__ = ["CHOP_NAME", "_run"]
