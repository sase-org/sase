"""Automatic-gate evaluation for the notification-gate creation service."""

from __future__ import annotations

import dataclasses
import logging
from collections.abc import Mapping
from typing import Any

from sase.notification_gates.models import GateError, GateSpec
from sase.notification_gates.registry import GateAdapter

log = logging.getLogger(__name__)


def _effective_gate_kind(spec: GateSpec, adapter: GateAdapter) -> str:
    """Return the autonomy gate kind for one gate creation.

    Legend gates share the EpicApproval (``epic_plan``) transport, but
    autonomy evaluates and logs them under the privileged ``legend_plan``
    kind, which always asks for a human.
    """
    if adapter.kind != "epic_plan":
        return adapter.kind
    try:
        payload = spec.payload
    except Exception:
        return adapter.kind
    if isinstance(payload, Mapping) and payload.get("authored_tier") == "legend":
        return "legend_plan"
    return adapter.kind


def _expansion_hold_note(spec: GateSpec, adapter: GateAdapter) -> str | None:
    """Return the legend-expansion hold note when auto-execution is declined.

    A non-``xlarge`` legend phase proposing ``tier: epic`` stays allowed
    but parks for a human; the note records why.
    """
    if adapter.kind not in {"plan", "epic_plan"}:
        return None
    try:
        from sase.notification_gates.adapter_plan import (
            legend_child_epic_expansion_hold,
        )

        return legend_child_epic_expansion_hold(spec)
    except Exception:  # noqa: BLE001 - holds fail open.
        return None


def _evaluate_gate_request(
    spec: GateSpec, adapter: GateAdapter, *, request_id: str | None = None
) -> tuple[dict[str, Any] | None, dict[str, Any], dict[str, Any]]:
    """Evaluate one gate creation through core ``evaluate()`` exactly once.

    Returns ``(record, decision, policy_block)`` from the record snapshot
    the spec carries (or the legacy ``enabled``/``argument`` translation
    for hand-built specs). The owning adapter's ``auto_capabilities``
    decide ``not_capable``: an empty set asks even for an automatic
    profile. A cross-tier argument evaluates to ``ask`` through the
    record's policy, so the gate parks as manual; an unknown spelling
    stays an ``invalid_auto_argument`` error.
    """
    from sase.autonomy.gates import (
        capabilities_for_kind,
        evaluate_gate,
        policy_block_for_decision,
        record_for_auto_block,
    )

    try:
        record = record_for_auto_block(
            {
                "enabled": spec.auto.enabled,
                "argument": spec.auto.argument,
                "policy": spec.auto.policy,
            }
        )
    except ValueError as exc:
        raise GateError("invalid_auto_argument", "auto.argument", str(exc)) from exc
    gate_kind = _effective_gate_kind(spec, adapter)
    try:
        if gate_kind == "legend_plan":
            # Legends are privileged: no auto capabilities, so core asks.
            capabilities = sorted(capabilities_for_kind(gate_kind))
        else:
            capabilities = sorted(adapter.auto_capabilities)
    except Exception:
        capabilities = None
    decision = evaluate_gate(
        record,
        gate_kind=gate_kind,
        option_ids=[option.id for option in spec.options],
        capabilities=capabilities,
    )
    if decision.get("profile") != "manual":
        _append_gate_decision_log(
            spec, adapter, record, decision, request_id=request_id, gate_kind=gate_kind
        )
    return record, decision, policy_block_for_decision(decision)


def _append_gate_decision_log(
    spec: GateSpec,
    adapter: GateAdapter,
    record: dict[str, Any] | None,
    decision: dict[str, Any],
    *,
    request_id: str | None = None,
    gate_kind: str | None = None,
) -> None:
    """Append the host decision-log row for one non-manual evaluation."""
    from sase.autonomy.gates import append_decision_log, creator_meta_for_producer

    try:
        producer = spec.producer if isinstance(spec.producer, dict) else {}
    except Exception:
        producer = {}
    # A generated request id lives on the bundle path, not the spec: log it
    # so the row joins to request/result/response.
    gate_id = request_id or spec.request_id or ""
    append_decision_log(
        decision=decision,
        gate_kind=gate_kind or adapter.kind,
        gate_id=gate_id,
        creator_meta=creator_meta_for_producer(producer),
    )


def should_auto_execute(
    spec: GateSpec, adapter: GateAdapter, decision: Mapping[str, Any]
) -> bool:
    """Return True when a gate creation may auto-execute *decision*.

    Both the live evaluation path (:func:`effective_auto_state`) and the
    journal-recovery path consult this, so a declined gate parks for a
    human on first creation and on every resume. An adapter decline (for
    example the question adapter refusing first-option resolution for an
    option-less round) parks the gate exactly like an ``ask`` outcome:
    no answer is fabricated and creation never fails on the decline.
    """
    if not isinstance(decision, Mapping):
        return False
    if not bool(spec.auto.enabled):
        return False
    if decision.get("outcome") != "auto":
        return False
    return not adapter.decline_auto_execution(spec, decision)


def effective_auto_state(
    spec: GateSpec, adapter: GateAdapter, *, request_id: str | None = None
) -> tuple[GateSpec, dict[str, Any], dict[str, Any], bool]:
    """Evaluate one creation and normalize the spec to its outcome.

    Returns ``(effective_spec, decision, policy_block, auto_execute)``.
    The effective spec keeps the requested auto block only when the gate
    actually auto-executes; an ``ask`` decision normalizes it to manual
    before fingerprinting, so the notification and pending row are
    published as today. The policy block rides along either way, so every
    plan, epic, and question gate carries one.
    """
    _record, decision, block = _evaluate_gate_request(
        spec, adapter, request_id=request_id
    )
    auto_execute = should_auto_execute(spec, adapter, decision)
    if auto_execute:
        return spec, decision, block, True
    hold_note = _expansion_hold_note(spec, adapter)
    if hold_note is not None:
        log.warning("legend expansion parks for human review: %s", hold_note)
        if isinstance(decision, dict):
            decision = {**decision, "decline_note": hold_note}
    return (
        dataclasses.replace(
            spec,
            auto=dataclasses.replace(
                spec.auto, enabled=False, argument=None, policy=spec.auto.policy
            ),
        ),
        decision,
        block,
        False,
    )


def apply_frozen_auto_state(
    spec: GateSpec,
    frozen_auto: Mapping[str, Any],
) -> tuple[GateSpec, dict[str, Any], dict[str, Any], bool]:
    """Consume a previously evaluated auto snapshot without re-evaluating.

    Publication must not log a second autonomy decision or change policy
    when the ambient flag or autonomy environment has changed. The frozen
    ``auto_execute`` bit is authoritative.
    """
    policy_raw = frozen_auto.get("policy_block")
    if not isinstance(policy_raw, Mapping):
        raise GateError(
            "invalid_frozen_auto",
            "auto.policy_block",
            "frozen gate auto snapshot has no policy_block object",
        )
    policy_block = dict(policy_raw)
    decision_raw = frozen_auto.get("decision")
    decision = (
        dict(decision_raw) if isinstance(decision_raw, Mapping) else dict(policy_block)
    )
    if frozen_auto.get("auto_execute") is True:
        return spec, decision, policy_block, True
    return (
        dataclasses.replace(
            spec,
            auto=dataclasses.replace(
                spec.auto, enabled=False, argument=None, policy=spec.auto.policy
            ),
        ),
        decision,
        policy_block,
        False,
    )


__all__ = ["apply_frozen_auto_state", "effective_auto_state", "should_auto_execute"]
