"""Post-lock successor delivery for staged-handoff host recovery."""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path
from typing import Any

from sase.agent.staged_handoff import (
    StagedHandoffError,
    acquire_adoption_lock,
    read_adoption_receipt,
    read_staged_handoff,
    read_staged_successor,
)
from sase.axe._run_agent_exec_staged_recovery_shared import (
    UNATTENDED_RECOVERY_MODES,
    StagedRecoveryResult,
    adopted_destination_refs,
    classify_receipt,
    read_run_metadata,
    write_adopted_locked,
)
from sase.axe._run_agent_exec_staged_shared import ESCALATION_FALLBACK_REFS
from sase.axe.run_agent_exec_staged_custody import (
    mark_custody_transferred,
    persist_origin_custody,
)
from sase.axe.run_agent_successor import (
    SuccessorDeliveryResult,
    deliver_staged_successor_detached,
)


def _persist_escalation_delivery(origin: str, staged_id: str) -> None:
    """Repair escalation lineage from the durable detached-successor record."""
    staged = read_staged_handoff(origin)
    if not isinstance(staged, Mapping) or staged.get("staged_id") != staged_id:
        return
    payload = staged.get("payload")
    if not isinstance(payload, Mapping) or not isinstance(
        payload.get("escalation"), Mapping
    ):
        return
    successor_record = read_staged_successor(origin, staged_id=staged_id)
    if successor_record is None:
        return
    child = successor_record.get("successor")
    if not isinstance(child, Mapping):
        return
    from sase.agent.escalation_adopt import persist_pipe_escalation_launch

    persist_pipe_escalation_launch(
        payload,
        successor_dir=str(child["artifacts_dir"]),
        successor_name=str(child["agent_name"]),
        launch_identity=str(child["launch_identity"]),
        staged_id=staged_id,
    )


def _withdrawn_escalation_refs(origin: str, staged_id: str) -> dict[str, Any] | None:
    """Return fallback receipt refs when this stage must not launch any more.

    Only a successor that never started can be withdrawn. One that already ran
    keeps its own custody and receipt, however its incident ended.
    """
    staged = read_staged_handoff(origin)
    if not isinstance(staged, Mapping) or staged.get("staged_id") != staged_id:
        return None
    payload = staged.get("payload")
    if staged.get("kind") != "pipe" or not isinstance(payload, Mapping):
        return None
    successor = read_staged_successor(origin, staged_id=staged_id)
    if successor is not None and successor["delivery_state"] not in {
        "prepared",
        "created",
    }:
        return None
    from sase.agent.escalation_adopt import (
        escalation_withdrawn,
        read_escalation_fallback,
    )

    if not escalation_withdrawn(payload, origin=origin, staged_id=staged_id):
        return None
    refs: dict[str, Any] = dict(ESCALATION_FALLBACK_REFS)
    marker = read_escalation_fallback(origin, staged_id) or {}
    gate_dir = marker.get("gate_artifacts_dir")
    if isinstance(gate_dir, str) and gate_dir:
        refs["gate_artifacts_dir"] = gate_dir
    return refs


def _settle_withdrawn_escalation(
    origin: str,
    staged_id: str,
    refs: dict[str, Any],
    *,
    kind: str | None,
    origin_agent: str | None,
    receipt: Mapping[str, Any] | None,
    mode: str,
) -> StagedRecoveryResult:
    """Record the human boundary as this stage's adopter and launch nothing.

    The escalation chop publishes the boundary if it is still unpublished.
    """
    already_adopted = receipt is not None
    refs = {**(adopted_destination_refs(receipt) or {}), **refs}

    def _result(action: str, reason: str, *, adopted: bool) -> StagedRecoveryResult:
        return StagedRecoveryResult(
            adopted=adopted,
            already_adopted=already_adopted,
            action=action,
            reason=reason,
            kind=kind,
            origin_agent=origin_agent,
            destination=dict(refs) if adopted else None,
        )

    with acquire_adoption_lock(
        Path(origin), blocking=mode not in UNATTENDED_RECOVERY_MODES
    ) as acquired:
        if not acquired:
            return _result("hold", "staged adoption lock is busy", adopted=False)
        current = read_staged_handoff(origin)
        if current is None or str(current.get("staged_id")) != staged_id:
            return _result(
                "refuse", "the staged handoff changed during recovery", adopted=False
            )
        try:
            persist_origin_custody(
                current, artifacts_dir=origin, run_metadata=read_run_metadata(origin)
            )
        except StagedHandoffError:
            pass
        mark_custody_transferred(
            current,
            artifacts_dir=origin,
            carried_to=str(refs.get("gate_artifacts_dir") or origin),
        )
        try:
            write_adopted_locked(staged_id=staged_id, refs=refs, artifacts_dir=origin)
        except StagedHandoffError as exc:
            return _result("hold", f"fallback receipt held: {exc}", adopted=False)
    return _result(
        "adopt", "the escalation fell back to its human boundary", adopted=True
    )


def _delivery_to_held(
    delivery: SuccessorDeliveryResult,
    *,
    kind: str | None,
    origin_agent: str | None,
) -> StagedRecoveryResult:
    destination: dict[str, Any] = {
        "successor_artifacts_dir": delivery.artifacts_dir,
        "successor_agent": delivery.agent_name,
    }
    if delivery.pid is not None:
        destination["pid"] = delivery.pid
    return StagedRecoveryResult(
        adopted=False,
        already_adopted=True,
        action="hold",
        reason=delivery.reason or "adopted successor delivery is pending",
        repair_action=delivery.reason,
        kind=kind,
        origin_agent=origin_agent,
        destination=destination,
    )


def complete_already_adopted_delivery(
    origin: str,
    deferred_already: tuple[dict[str, Any], dict[str, Any] | None],
    *,
    origin_agent: str | None,
    mode: str = "explicit",
) -> StagedRecoveryResult:
    """Finish delivery for a stage whose success receipt already exists."""
    staged_snapshot, receipt_snapshot = deferred_already
    snapshot_id = str(staged_snapshot.get("staged_id") or "")
    snapshot_kind_value = staged_snapshot.get("kind")
    snapshot_kind = (
        str(snapshot_kind_value) if isinstance(snapshot_kind_value, str) else None
    )
    with acquire_adoption_lock(
        Path(origin), blocking=mode not in UNATTENDED_RECOVERY_MODES
    ) as acquired:
        if not acquired:
            return StagedRecoveryResult(
                adopted=False,
                already_adopted=True,
                action="hold",
                reason="staged adoption lock is busy",
                kind=snapshot_kind,
                origin_agent=origin_agent,
            )
        check_agent_value = read_run_metadata(origin).get("name")
        check_agent = (
            str(check_agent_value)
            if isinstance(check_agent_value, str)
            else origin_agent
        )
    withdrawn = _withdrawn_escalation_refs(origin, snapshot_id)
    if withdrawn is not None:
        return _settle_withdrawn_escalation(
            origin,
            snapshot_id,
            withdrawn,
            kind=snapshot_kind,
            origin_agent=check_agent,
            receipt=receipt_snapshot or {},
            mode=mode,
        )
    delivery = deliver_staged_successor_detached(
        origin, snapshot_id, recovery_mode=mode
    )
    if delivery.state in {"submitted", "owned", "terminal"}:
        _persist_escalation_delivery(origin, snapshot_id)
        already_destination = adopted_destination_refs(receipt_snapshot) or {}
        already_destination.setdefault(
            "successor_artifacts_dir", delivery.artifacts_dir
        )
        return StagedRecoveryResult(
            adopted=True,
            already_adopted=True,
            action="deliver_only" if delivery.state == "submitted" else "adopt",
            reason="matching success receipt already owns this adoption",
            kind=snapshot_kind,
            origin_agent=check_agent,
            destination=already_destination,
        )
    return _delivery_to_held(delivery, kind=snapshot_kind, origin_agent=check_agent)


def complete_pending_delivery(
    pending_delivery: tuple[str, str, str | None, str | None],
    *,
    mode: str = "explicit",
) -> StagedRecoveryResult:
    """Deliver a recorded successor and write the adoption receipt."""
    pending_origin, pending_staged_id, pending_kind, pending_agent = pending_delivery
    withdrawn = _withdrawn_escalation_refs(pending_origin, pending_staged_id)
    if withdrawn is not None:
        return _settle_withdrawn_escalation(
            pending_origin,
            pending_staged_id,
            withdrawn,
            kind=pending_kind,
            origin_agent=pending_agent,
            receipt=None,
            mode=mode,
        )
    delivery = deliver_staged_successor_detached(
        pending_origin, pending_staged_id, recovery_mode=mode
    )
    if delivery.state not in {"submitted", "owned", "terminal"}:
        hold_destination: dict[str, Any] = {
            "successor_artifacts_dir": delivery.artifacts_dir,
            "successor_agent": delivery.agent_name,
        }
        if delivery.pid is not None:
            hold_destination["pid"] = delivery.pid
        from sase.agent.hijack.runner_boundaries import (
            is_hijack_suppressed_reason as _is_hij_suppressed,
        )

        _hijacked_hold = _is_hij_suppressed(delivery.reason)
        return StagedRecoveryResult(
            adopted=False,
            already_adopted=_hijacked_hold,
            action="hold",
            reason=delivery.reason or "successor delivery is still pending",
            repair_action=delivery.reason,
            kind=pending_kind,
            origin_agent=pending_agent,
            destination=hold_destination,
        )
    _persist_escalation_delivery(pending_origin, pending_staged_id)
    with acquire_adoption_lock(
        Path(pending_origin), blocking=mode not in UNATTENDED_RECOVERY_MODES
    ) as acquired:
        if not acquired:
            return StagedRecoveryResult(
                adopted=False,
                already_adopted=False,
                action="hold",
                reason="successor delivered; adoption lock is busy before receipt",
                kind=pending_kind,
                origin_agent=pending_agent,
            )
        current = read_staged_handoff(pending_origin)
        if current is None or str(current.get("staged_id")) != pending_staged_id:
            return StagedRecoveryResult(
                adopted=False,
                already_adopted=False,
                action="refuse",
                reason="the staged handoff changed during detached delivery",
                kind=pending_kind,
                origin_agent=pending_agent,
            )
        existing_state, _existing = classify_receipt(pending_origin, pending_staged_id)
        if existing_state == "adopted":
            existing = read_adoption_receipt(pending_origin)
            return StagedRecoveryResult(
                adopted=True,
                already_adopted=True,
                action="adopt",
                reason="matching success receipt already owns this adoption",
                kind=pending_kind,
                origin_agent=pending_agent,
                destination=adopted_destination_refs(existing),
            )
        refs: dict[str, Any] = {
            "successor_artifacts_dir": delivery.artifacts_dir,
        }
        try:
            successor_record = read_staged_successor(
                pending_origin, staged_id=pending_staged_id
            )
        except StagedHandoffError:
            successor_record = None
        except Exception:  # noqa: BLE001 - keep the delivered identity.
            successor_record = None
        if successor_record is not None:
            child = successor_record.get("successor", {})
            if isinstance(child, Mapping):
                launch_identity = child.get("launch_identity")
                prompt_ref = child.get("prompt_ref")
                if launch_identity is not None:
                    refs["successor_launch_identity"] = launch_identity
                if prompt_ref is not None:
                    refs["successor_prompt_ref"] = prompt_ref
        try:
            persist_origin_custody(
                current,
                artifacts_dir=pending_origin,
                run_metadata=read_run_metadata(pending_origin),
            )
        except StagedHandoffError:
            pass
        mark_custody_transferred(
            current,
            artifacts_dir=pending_origin,
            carried_to=delivery.artifacts_dir,
        )
        try:
            write_adopted_locked(
                staged_id=pending_staged_id,
                refs=refs,
                artifacts_dir=pending_origin,
            )
        except StagedHandoffError as exc:
            return StagedRecoveryResult(
                adopted=False,
                already_adopted=False,
                action="hold",
                reason=f"detached delivery succeeded but the receipt held: {exc}",
                repair_action="re-run recovery to reconcile the receipt",
                kind=pending_kind,
                origin_agent=pending_agent,
                destination=dict(refs),
            )
        return StagedRecoveryResult(
            adopted=True,
            already_adopted=False,
            action="adopt",
            kind=pending_kind,
            origin_agent=pending_agent,
            destination=dict(refs),
        )


__all__ = [
    "complete_already_adopted_delivery",
    "complete_pending_delivery",
]
