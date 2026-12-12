#!/usr/bin/env python3
"""Reconcile escalation incidents and recover eligible stranded leaves."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, datetime
import json
from pathlib import Path
import time
from typing import Any

from sase.agent.escalation_facts import EscalationFacts
from sase.agent.escalation_ledger import (
    EpisodeAlreadyReserved,
    apply_incident_event,
    arm_strand_rollout_cutoff,
    boundary_was_published,
    cancel_incident,
    eligibility_ledger_view,
    fail_incident,
    incident_by_id,
    launch_incident,
    list_incidents,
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

_TERMINAL_STATES = frozenset(
    {"failed", "resolved", "forwarded", "cancelled", "fail_open"}
)
_NON_STRAND_RESERVED_TRIGGERS = frozenset(
    {"question", "tale_plan", "epic_plan", "voluntary"}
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
    errors: int = 0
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
            "errors": self.errors,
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
    from sase.agent.escalation_publish import (
        PublishedBoundary,
        publish_withheld_boundary,
    )

    incident_id = str(incident.get("incident_id") or "").strip()
    if not incident_id:
        return False
    state = str(incident.get("state") or "")
    reason = str(incident.get("reason") or "successor failed").strip()
    headline = (
        "escalation stopped" if state == "cancelled" else f"escalation failed: {reason}"
    )
    result = publish_withheld_boundary(incident, headline=headline, now=now)
    return isinstance(result, PublishedBoundary) and result.created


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


def _incident_anchor(incident: dict[str, Any]) -> float | None:
    return _epoch(incident.get("updated_at") or incident.get("created_at"))


def _predecessor_artifacts_dir(incident: dict[str, Any]) -> str | None:
    payload = incident.get("payload")
    if isinstance(payload, dict):
        for key in ("predecessor_artifacts_dir", "last_turn_artifact_dir"):
            value = payload.get(key)
            if isinstance(value, str) and value.strip():
                return value.strip()
    predecessor = incident.get("predecessor")
    if isinstance(predecessor, str) and predecessor.strip():
        try:
            found = find_named_agent(predecessor.strip(), include_dead=True)
        except Exception:  # noqa: BLE001 - predecessor lookup is best-effort.
            found = None
        path = getattr(found, "artifacts_dir", None) if found is not None else None
        if isinstance(path, str) and path.strip():
            return path.strip()
    return None


def _predecessor_turn_ended(artifacts_dir: str | None) -> bool:
    if not artifacts_dir:
        return True
    root = Path(artifacts_dir)
    if not root.is_dir():
        return True
    try:
        meta_raw = json.loads((root / "agent_meta.json").read_text(encoding="utf-8"))
    except (FileNotFoundError, json.JSONDecodeError, OSError, UnicodeError):
        return True
    if not isinstance(meta_raw, dict):
        return True
    try:
        from sase.agent.names._common import is_process_alive
    except Exception:  # noqa: BLE001 - fail open to settling past the grace.
        return True
    try:
        return not bool(is_process_alive(meta_raw, root))
    except Exception:  # noqa: BLE001 - fail open to settling past the grace.
        return True


def _staged_still_carries(artifacts_dir: str | None, incident: dict[str, Any]) -> bool:
    if not artifacts_dir:
        return False
    try:
        from sase.agent._staged_handoff_store import read_staged_handoff
    except Exception:  # noqa: BLE001 - without the store, do not settle.
        return True
    try:
        staged = read_staged_handoff(artifacts_dir)
    except Exception:  # noqa: BLE001 - malformed staged state must not settle.
        return True
    if not isinstance(staged, dict):
        return False
    staged_id = str(incident.get("staged_identity") or "")
    if staged_id and str(staged.get("staged_id") or "") == staged_id:
        return True
    escalation = staged.get("escalation")
    if isinstance(escalation, dict) and str(escalation.get("incident_id") or "") == str(
        incident.get("incident_id") or ""
    ):
        return True
    return False


def _reserved_settle_reason(artifacts_dir: str | None) -> tuple[str, bool]:
    """Return (reason, stopped) for a never-adopted reserved incident."""
    if artifacts_dir:
        try:
            from sase.agent._user_kill_intent import has_user_kill_intent
        except Exception:  # noqa: BLE001 - fall through to the fail variant.
            has_user_kill_intent = None  # type: ignore[assignment]
        if has_user_kill_intent is not None:
            try:
                if bool(has_user_kill_intent(artifacts_dir)):
                    return "escalation stopped", True
            except Exception:  # noqa: BLE001 - fall through to the fail variant.
                pass
    return "escalation never adopted", False


def _reconcile_reserved_non_strand(
    incident: dict[str, Any], *, now: float, counts: _Counts
) -> bool:
    incident_id = str(incident.get("incident_id") or "")
    anchor = _incident_anchor(incident)
    if anchor is None or now - anchor < _SETTLEMENT_GRACE_SECONDS:
        counts.deferred += 1
        return False
    successor_name = str(incident.get("successor") or "").strip()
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
        if successor is not None:
            return False
    artifacts_dir = _predecessor_artifacts_dir(incident)
    if not _predecessor_turn_ended(artifacts_dir):
        counts.deferred += 1
        return False
    if _staged_still_carries(artifacts_dir, incident):
        counts.deferred += 1
        return False
    reason, stopped = _reserved_settle_reason(artifacts_dir)
    _finish_failure(incident_id, reason, stopped=stopped, counts=counts, now=now)
    return False


def _successor_is_lost(successor: Any, incident: dict[str, Any], *, now: float) -> bool:
    if getattr(successor, "is_done", False):
        return False
    artifacts_dir = str(getattr(successor, "artifacts_dir", "") or "")
    if artifacts_dir and (Path(artifacts_dir) / "done.json").exists():
        return False
    if artifacts_dir:
        try:
            meta_raw = json.loads(
                (Path(artifacts_dir) / "agent_meta.json").read_text(encoding="utf-8")
            )
        except (FileNotFoundError, json.JSONDecodeError, OSError, UnicodeError):
            meta_raw = {}
        if isinstance(meta_raw, dict) and artifacts_dir:
            try:
                from sase.agent.names._common import is_process_alive

                if bool(is_process_alive(meta_raw, Path(artifacts_dir))):
                    return False
            except Exception:  # noqa: BLE001 - fall through to the grace check.
                pass
    anchor = _incident_anchor(incident)
    if anchor is None or now - anchor < _SETTLEMENT_GRACE_SECONDS:
        return False
    return True


def _named_from_artifacts(artifacts_dir: str) -> Any | None:
    from sase.agent.names._common import NamedAgent

    root = Path(artifacts_dir)
    try:
        meta_raw = json.loads((root / "agent_meta.json").read_text(encoding="utf-8"))
    except (FileNotFoundError, json.JSONDecodeError, OSError, UnicodeError):
        meta_raw = {}
    name = meta_raw.get("name") if isinstance(meta_raw, dict) else None
    if not isinstance(name, str) or not name.strip():
        return None
    done_path = root / "done.json"
    is_done = done_path.exists()
    outcome: str | None = None
    if is_done:
        try:
            done_raw = json.loads(done_path.read_text(encoding="utf-8"))
        except (FileNotFoundError, json.JSONDecodeError, OSError, UnicodeError):
            done_raw = {}
        if isinstance(done_raw, dict):
            raw_outcome = done_raw.get("outcome")
            outcome = raw_outcome if isinstance(raw_outcome, str) else None
    return NamedAgent(
        name=name.strip(),
        artifacts_dir=str(root),
        is_done=is_done,
        outcome=outcome,
    )


def _find_newer_lineage_member(incident_id: str, after_dir_name: str) -> Any | None:
    from sase.agent.escalation_lineage import read_escalation_lineage
    from sase.agent.names._lookup_artifacts import iter_ace_run_artifact_dirs

    best: Any | None = None
    best_key = after_dir_name
    try:
        candidates = iter_ace_run_artifact_dirs()
    except Exception:  # noqa: BLE001 - chain following is best-effort.
        return None
    for candidate in candidates:
        try:
            key = Path(candidate).name
        except Exception:  # noqa: BLE001 - skip an unreadable candidate path.
            continue
        if key <= best_key:
            continue
        try:
            lineage = read_escalation_lineage(str(candidate))
        except Exception:  # noqa: BLE001 - skip an unreadable candidate.
            continue
        if lineage is None or lineage.incident_id != incident_id:
            continue
        named = _named_from_artifacts(str(candidate))
        if named is None:
            continue
        best = named
        best_key = key
    return best


def _resolve_chain_head(incident: dict[str, Any], successor: Any) -> Any:
    incident_id = str(incident.get("incident_id") or "")
    if not incident_id or successor is None:
        return successor
    current = successor
    seen: set[str] = set()
    for _ in range(8):
        key = str(getattr(current, "artifacts_dir", "") or "") or getattr(
            current, "name", ""
        )
        if key in seen:
            break
        seen.add(key)
        try:
            from sase.agent.escalation_lineage import read_escalation_lineage

            lineage = read_escalation_lineage(
                str(getattr(current, "artifacts_dir", "") or "")
            )
        except Exception:  # noqa: BLE001 - reconcile on the current member.
            break
        if lineage is None or lineage.incident_id != incident_id:
            break
        if not bool(getattr(current, "is_done", False)):
            break
        try:
            after = Path(str(getattr(current, "artifacts_dir", "") or "")).name
        except Exception:  # noqa: BLE001 - reconcile on the current member.
            break
        try:
            newer = _find_newer_lineage_member(incident_id, after)
        except Exception:  # noqa: BLE001 - reconcile on the current member.
            break
        if newer is None:
            break
        current = newer
    return current


def _reconcile_strand_outcome(
    incident: dict[str, Any], *, now: float, counts: _Counts
) -> None:
    """Resolve or forward a finished strand attempt from the current bead state."""
    incident_id = str(incident.get("incident_id") or "")
    payload = incident.get("payload")
    if not isinstance(payload, dict):
        counts.deferred += 1
        counts.warnings.append(f"{incident_id}: strand incident has no bead payload")
        return
    project = payload.get("project")
    bead_id = payload.get("bead_id")
    if (
        not isinstance(project, str)
        or not project.strip()
        or not isinstance(bead_id, str)
        or not bead_id.strip()
    ):
        counts.deferred += 1
        counts.warnings.append(
            f"{incident_id}: strand incident has incomplete bead identity"
        )
        return
    try:
        from sase.bead.store_locator import canonical_beads_dir_for_project

        if canonical_beads_dir_for_project(project.strip()) is None:
            counts.deferred += 1
            counts.warnings.append(f"{incident_id}: bead store unavailable for outcome")
            return
        facts = collect_stranded_work_input(
            project.strip(), now=now, bead_ids=(bead_id.strip(),)
        )
        report = reduce_stranded_work(facts)
    except Exception as exc:  # noqa: BLE001 - retain launched state for a later pass.
        counts.deferred += 1
        counts.warnings.append(f"{incident_id}: strand outcome lookup failed: {exc}")
        return

    verdict = next(
        (item for item in report.verdicts if item.bead_id == bead_id.strip()), None
    )
    if verdict is not None and (
        verdict.state == "unknown" or verdict.reason == "records_unavailable"
    ):
        counts.deferred += 1
        return

    if verdict is not None and verdict.state == "stranded":
        if not verdict.last_turn_artifact_dir:
            counts.deferred += 1
            return
        from sase.agent.escalation_lineage import read_escalation_lineage

        lineage = read_escalation_lineage(verdict.last_turn_artifact_dir)
        if (
            lineage is None
            or lineage.trigger != "strand"
            or lineage.incident_id != incident_id
        ):
            counts.deferred += 1
            return
        from sase.agent.strand_escalation_launch import already_escalated_reason

        rung = str(incident.get("to_rung") or "unknown")
        event = {
            "event": "forward",
            "incident_id": incident_id,
            "category": "stranded",
            "reason": already_escalated_reason(rung),
        }
        expected_state = "forwarded"
    else:
        event = {"event": "resolve", "incident_id": incident_id}
        expected_state = "resolved"

    try:
        result = apply_incident_event(stamp_event(event))
    except Exception as exc:  # noqa: BLE001 - the next chop pass retries transition.
        counts.deferred += 1
        counts.warnings.append(
            f"{incident_id}: strand outcome transition failed: {exc}"
        )
        return
    updated = result.get("incident")
    if not isinstance(updated, dict) or updated.get("state") != expected_state:
        return
    if expected_state == "forwarded":
        counts.forwarded += 1
    else:
        counts.reconciled += 1


def _reconcile_one(incident: dict[str, Any], *, now: float, counts: _Counts) -> bool:
    """Reconcile one stored incident; return whether it submitted a proc."""
    state = str(incident.get("state") or "")
    incident_id = str(incident.get("incident_id") or "")
    if not incident_id:
        return False
    if state in {"failed", "cancelled"}:
        if boundary_was_published(incident_id):
            return False
        if _publish_boundary(incident, now=now):
            counts.boundaries += 1
        return False
    if state in {"resolved", "forwarded", "fail_open"}:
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
            return _reconcile_reserved_non_strand(incident, now=now, counts=counts)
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
        if not get_escalation_config().strand_chop_enabled:
            _finish_failure(
                incident_id,
                "strand recovery disabled",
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
    successor = _resolve_chain_head(incident, successor)
    if not successor.is_done:
        if _successor_is_lost(successor, incident, now=now):
            _finish_failure(
                incident_id,
                "successor lost",
                stopped=False,
                counts=counts,
                now=now,
            )
            return False
        return False
    outcome = str(successor.outcome or "").strip().lower()
    if outcome in {"failed", "epic_launch_failed", "timeout"}:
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
    if trigger == "strand":
        _reconcile_strand_outcome(incident, now=now, counts=counts)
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


def _reconcile_incidents(
    *,
    now: float,
    deadline: float,
    counts: _Counts,
    cursor: EscalationChopCursor | None = None,
) -> None:
    incidents = list_incidents()
    counts.incidents = len(incidents)
    ordered = sorted(incidents, key=lambda item: str(item.get("incident_id") or ""))
    if cursor is not None and cursor.incident_after:
        ordered = rotate_after(
            ordered,
            cursor.incident_after,
            item_key=lambda item: str(item.get("incident_id") or ""),
        )
    for incident in ordered:
        if time.monotonic() >= deadline:
            counts.deferred += 1
            break
        if cursor is not None:
            cursor.incident_after = str(incident.get("incident_id") or "") or None
        try:
            submitted = _reconcile_one(incident, now=now, counts=counts)
        except Exception as exc:  # noqa: BLE001 - isolate one malformed incident.
            counts.errors += 1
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
    from sase.agent.strand_escalation_launch import already_escalated_reason

    rung = str(incident.get("to_rung") or "unknown")
    apply_incident_event(
        stamp_event(
            {
                "event": "forward",
                "incident_id": lineage.incident_id,
                "category": "stranded",
                "reason": already_escalated_reason(rung),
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
    from sase.agent.strand_escalation_launch import reserve_strand_escalation_incident

    decision_for_reserve = dict(decision)
    if not decision_for_reserve.get("to_rung"):
        decision_for_reserve["to_rung"] = facts.policy.get("floors", {}).get("strand")
    try:
        incident = reserve_strand_escalation_incident(
            project,
            bead_id=verdict.bead_id,
            stranded_since=verdict.since,
            last_turn=verdict.last_turn or "unknown",
            last_turn_artifact_dir=verdict.last_turn_artifact_dir,
            cause=verdict.reason or "kept",
            episode_key=episode_key,
            decision=decision_for_reserve,
            predecessor=verdict.last_turn or "unknown",
        )
    except EpisodeAlreadyReserved:
        counts.skipped += 1
        return False
    counts.reserved += 1
    try:
        _launch_reserved(incident, counts=counts)
    except Exception as exc:  # noqa: BLE001 - failed launch restores the boundary.
        _finish_failure(
            str(incident["incident_id"]),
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
    _reconcile_incidents(now=now, deadline=deadline, counts=counts, cursor=cursor)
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
    counts: _Counts,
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
