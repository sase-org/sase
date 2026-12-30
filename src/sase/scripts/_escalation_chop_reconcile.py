"""Reconcile stored escalation incidents against their procs and successors."""

from __future__ import annotations

import time
from typing import Any

from sase.agent.bead_cancel import CanceledBead, canceled_work
from sase.agent.escalation_ledger import (
    apply_incident_event,
    boundary_was_published,
    incident_by_id,
    launch_incident,
    list_incidents,
    stamp_event,
)
from sase.agent.names import find_named_agent
from sase.agent.names._lookup_named import AgentNamedLookupUnavailable
from sase.bead.stranded_facts import collect_stranded_work_input
from sase.config import get_escalation_config
from sase.core.stranded_work_facade import reduce_stranded_work
from sase.procs.models import ACTIVE_PROC_STATUSES, Proc
from sase.procs.store import get_proc
from sase.scripts._escalation_chop_common import (
    SETTLEMENT_GRACE_SECONDS,
    Counts,
    epoch,
    incident_anchor,
)
from sase.scripts._escalation_chop_reserved import reconcile_reserved_non_strand
from sase.scripts._escalation_chop_state import EscalationChopCursor, rotate_after
from sase.scripts._escalation_chop_successor import (
    chain_followup_disposition,
    chain_member_is_live,
    read_chain_member_facts,
    receipt_published_successor_dir,
    resolve_chain_head,
)
from sase.scripts._escalation_chop_transitions import (
    finish_failure,
    launch_reserved,
    publish_boundary,
)


def _proc_for_incident(incident: dict[str, Any]) -> Proc | None:
    from sase.agent.strand_escalation_launch import strand_launch_proc_id

    launch_identity = incident.get("launch_identity")
    proc_id = (
        launch_identity.strip()
        if isinstance(launch_identity, str) and launch_identity.strip()
        else strand_launch_proc_id(str(incident.get("incident_id") or ""))
    )
    return get_proc(proc_id)


def _past_settlement_grace(
    incident: dict[str, Any], *moments: object, now: float
) -> bool:
    """Return whether the grace has passed since the newest known moment."""
    anchors = [float(item) for item in moments if isinstance(item, (int, float))]
    anchor = incident_anchor(incident)
    if anchor is not None:
        anchors.append(anchor)
    return bool(anchors) and now - max(anchors) >= SETTLEMENT_GRACE_SECONDS


def _reconcile_strand_outcome(
    incident: dict[str, Any], *, now: float, counts: Counts
) -> None:
    """Resolve or forward a finished strand attempt from the current bead state.

    A leaf with no verdict is closed or no longer a candidate, so the attempt
    resolved. A leaf that stranded again under this incident was forwarded.
    """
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
    if verdict is not None and verdict.state != "stranded":
        # Unknown, settling, owned, delegated, and blocked leaves are still
        # open work: only a later pass can tell how the attempt ended.
        counts.deferred += 1
        return

    if verdict is not None:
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


def _resolve_stood_down(incident_id: str, *, counts: Counts) -> None:
    """Resolve an incident whose recovery ended because nobody needed it.

    The bead can still be somebody's open work, so its state says nothing about
    this attempt. Waiting for a verdict could defer the incident for good, or
    forward a recovery that never ran.
    """
    try:
        result = apply_incident_event(
            stamp_event({"event": "resolve", "incident_id": incident_id})
        )
    except Exception as exc:  # noqa: BLE001 - the next chop pass retries transition.
        counts.deferred += 1
        counts.warnings.append(f"{incident_id}: stand-down transition failed: {exc}")
        return
    updated = result.get("incident")
    if isinstance(updated, dict) and updated.get("state") == "resolved":
        counts.reconciled += 1


def _stood_down_for(
    incident_id: str, facts: dict[str, Any], artifacts_dir: str
) -> bool:
    """Return whether this member is *incident_id*'s own unneeded recovery."""
    if facts.get("strand_stood_down") is not True:
        return False
    from sase.agent.escalation_lineage import read_escalation_lineage

    lineage = read_escalation_lineage(artifacts_dir)
    return lineage is not None and lineage.incident_id == incident_id


def _canceled_recovery(incident: dict[str, Any]) -> CanceledBead | None:
    """Return the cancel over the bead that a strand *incident* recovers."""
    payload = incident.get("payload")
    if not isinstance(payload, dict):
        return None
    return canceled_work(str(payload.get("project")), str(payload.get("bead_id")))


def _reconcile_one(incident: dict[str, Any], *, now: float, counts: Counts) -> bool:
    """Reconcile one stored incident; return whether it submitted a proc."""
    state = str(incident.get("state") or "")
    incident_id = str(incident.get("incident_id") or "")
    if not incident_id:
        return False
    if state in {"failed", "cancelled"}:
        if boundary_was_published(incident_id):
            return False
        if publish_boundary(incident, now=now):
            counts.boundaries += 1
        return False
    if state in {"resolved", "forwarded", "fail_open"}:
        return False
    trigger = str(incident.get("trigger") or "")
    proc: Proc | None = None
    if trigger == "strand":
        from sase.agent.strand_escalation_launch import (
            planned_strand_successor_name,
            strand_launch_proc_id,
        )

        try:
            proc = _proc_for_incident(incident)
        except Exception as exc:  # noqa: BLE001 - keep the incident for a later pass.
            counts.deferred += 1
            counts.warnings.append(f"{incident_id}: proc lookup failed: {exc}")
            return False
        successor_name = str(
            incident.get("successor") or planned_strand_successor_name(incident)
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
            return reconcile_reserved_non_strand(incident, now=now, counts=counts)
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
                finish_failure(
                    incident_id,
                    proc.message or proc.stop_reason or "launch proc stopped",
                    stopped=True,
                    counts=counts,
                    now=now,
                )
                return False
            if proc.status == "error":
                # A cancel makes the launch itself fail, which is no failure.
                canceled = _canceled_recovery(incident)
                finish_failure(
                    incident_id,
                    canceled.reason
                    if canceled is not None
                    else proc.message or "launch proc failed",
                    stopped=canceled is not None,
                    counts=counts,
                    now=now,
                )
                return False
            finished = epoch(proc.finished_at or proc.settled_at)
            if finished is None or now - finished < SETTLEMENT_GRACE_SECONDS:
                counts.deferred += 1
                return False
            finish_failure(
                incident_id,
                "successor disappeared after launch proc completed",
                stopped=False,
                counts=counts,
                now=now,
            )
            return False
        canceled = _canceled_recovery(incident)
        if canceled is not None:
            finish_failure(
                incident_id, canceled.reason, stopped=True, counts=counts, now=now
            )
            return False
        if not get_escalation_config().strand_chop_enabled:
            finish_failure(
                incident_id,
                "strand recovery disabled",
                stopped=False,
                counts=counts,
                now=now,
            )
            return False
        try:
            launch_reserved(incident, counts=counts)
        except Exception as exc:  # noqa: BLE001 - surface failure, then release waiters.
            finish_failure(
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
        anchor = epoch(proc.finished_at if proc is not None else None) or epoch(
            incident.get("updated_at") or incident.get("created_at")
        )
        if anchor is None or now - anchor < SETTLEMENT_GRACE_SECONDS:
            counts.deferred += 1
            return False
        finish_failure(
            incident_id,
            "successor disappeared",
            stopped=False,
            counts=counts,
            now=now,
        )
        return False
    facts = read_chain_member_facts(successor.artifacts_dir)
    if facts is not None and chain_member_is_live(facts):
        return False
    published_dir = (
        receipt_published_successor_dir(facts, incident_id)
        if facts is not None
        else None
    )
    if facts is None or not chain_member_is_live(facts):
        try:
            head = resolve_chain_head(incident, successor)
        except Exception as exc:  # noqa: BLE001 - an unknown head is not a verdict.
            counts.deferred += 1
            counts.warnings.append(f"{incident_id}: chain lookup failed: {exc}")
            return False
        if head is not successor:
            successor = head
            facts = read_chain_member_facts(successor.artifacts_dir)
        elif published_dir is not None:
            counts.deferred += 1
            return False
    if facts is None:
        counts.deferred += 1
        counts.warnings.append(
            f"{incident_id}: member facts unavailable for {successor.name}"
        )
        return False
    if chain_member_is_live(facts):
        return False
    if trigger == "strand" and _stood_down_for(
        incident_id, facts, successor.artifacts_dir
    ):
        _resolve_stood_down(incident_id, counts=counts)
        return False
    if not successor.is_done:
        if _past_settlement_grace(incident, facts.get("started_at"), now=now):
            finish_failure(
                incident_id,
                "successor lost",
                stopped=False,
                counts=counts,
                now=now,
            )
        else:
            counts.deferred += 1
        return False
    followup = chain_followup_disposition(successor.artifacts_dir, facts)
    if followup == "pending" and not _past_settlement_grace(
        incident, facts.get("ended_at"), now=now
    ):
        counts.deferred += 1
        return False
    if followup != "none":
        finish_failure(
            incident_id,
            f"{facts.get('turn_kind')} follow-up "
            + ("never launched" if followup == "pending" else "failed"),
            stopped=False,
            counts=counts,
            now=now,
        )
        return False
    outcome = str(successor.outcome or "").strip().lower()
    if outcome in {"failed", "epic_launch_failed", "timeout"}:
        finish_failure(
            incident_id,
            outcome,
            stopped=False,
            counts=counts,
            now=now,
        )
        return False
    if outcome in {"stopped", "killed", "cancelled", "canceled"}:
        finish_failure(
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


def reconcile_incidents(
    *,
    now: float,
    deadline: float,
    counts: Counts,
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
