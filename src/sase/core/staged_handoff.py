"""Thin adapter over the Rust staged-handoff wire contract.

The Rust core owns schema validation, kind invariants, receipt identity,
and staging-admission policy. This module mirrors the schema version and
routes every decision through ``sase_core_rs`` without a Python fallback.
"""

from __future__ import annotations

from typing import Any

from sase.core.rust import require_rust_binding

#: Mirrors Rust ``STAGED_HANDOFF_WIRE_SCHEMA_VERSION``.
STAGED_HANDOFF_WIRE_SCHEMA_VERSION = 1


class StagedHandoffContractError(ValueError):
    """Raised when a staged-handoff record, receipt, or admission fails."""


def wire_schema_version() -> int:
    """Return the Rust staged-handoff wire schema version."""
    binding = require_rust_binding("staged_handoff_wire_schema_version")
    return int(binding())


def validate_staged_handoff(record: dict[str, Any]) -> dict[str, Any]:
    """Validate a staged-handoff record dict via Rust."""
    binding = require_rust_binding("validate_staged_handoff")
    try:
        return dict(binding(record))
    except StagedHandoffContractError:
        raise
    except ValueError as exc:
        raise StagedHandoffContractError(str(exc)) from exc


def validate_staged_handoff_receipt(receipt: dict[str, Any]) -> dict[str, Any]:
    """Validate a staged-handoff adoption receipt dict via Rust."""
    binding = require_rust_binding("validate_staged_handoff_receipt")
    try:
        return dict(binding(receipt))
    except StagedHandoffContractError:
        raise
    except ValueError as exc:
        raise StagedHandoffContractError(str(exc)) from exc


def evaluate_stage_admission(request: dict[str, Any]) -> None:
    """Refuse staging when host observations violate the admission policy."""
    binding = require_rust_binding("evaluate_stage_admission")
    try:
        binding(request)
    except StagedHandoffContractError:
        raise
    except ValueError as exc:
        raise StagedHandoffContractError(str(exc)) from exc


def evaluate_host_stage_admission(request: dict[str, Any]) -> None:
    """Refuse host-owned workflow review staging on admission policy.

    Same one-handoff and finalizer-owned restrictions as CLI admission, plus
    explicit originating invocation/step identity and completed-provider
    evidence for agent steps. An accepted current submission is not a refusal:
    the host seam refreshes the declaration through the finalizer controller.
    """
    binding = require_rust_binding("evaluate_host_stage_admission")
    try:
        binding(request)
    except StagedHandoffContractError:
        raise
    except ValueError as exc:
        raise StagedHandoffContractError(str(exc)) from exc


def receipt_authorizes(receipt: dict[str, Any], staged_id: str) -> bool:
    """Return whether *receipt* authorizes adoption of *staged_id*."""
    binding = require_rust_binding("staged_handoff_receipt_authorizes")
    try:
        return bool(binding(receipt, staged_id))
    except StagedHandoffContractError:
        raise
    except ValueError as exc:
        raise StagedHandoffContractError(str(exc)) from exc


def gate_staged_payload_schema_version() -> int:
    """Return the Rust staged gate payload schema version."""
    binding = require_rust_binding("gate_staged_payload_schema_version")
    return int(binding())


def validate_gate_staged_payload(payload: dict[str, Any]) -> dict[str, Any]:
    """Validate a staged gate payload dict via Rust."""
    binding = require_rust_binding("validate_gate_staged_payload")
    try:
        return dict(binding(payload))
    except StagedHandoffContractError:
        raise
    except ValueError as exc:
        raise StagedHandoffContractError(str(exc)) from exc


def build_gate_staged_payload(payload: dict[str, Any]) -> dict[str, Any]:
    """Assemble a staged gate payload from parts, defaulting then validating."""
    binding = require_rust_binding("build_gate_staged_payload")
    try:
        return dict(binding(payload))
    except StagedHandoffContractError:
        raise
    except ValueError as exc:
        raise StagedHandoffContractError(str(exc)) from exc


#: Mirrors Rust ``STAGED_MONITOR_LAUNCH_PAYLOAD_SCHEMA_VERSION``.
STAGED_MONITOR_LAUNCH_PAYLOAD_SCHEMA_VERSION = 1


def staged_monitor_launch_payload_schema_version() -> int:
    """Return the Rust staged-monitor launch payload wire schema version."""
    binding = require_rust_binding("staged_monitor_launch_payload_schema_version")
    return int(binding())


def validate_staged_monitor_launch_payload(
    payload: dict[str, Any],
) -> dict[str, Any]:
    """Validate a staged-monitor launch payload dict via Rust."""
    binding = require_rust_binding("validate_staged_monitor_launch_payload")
    try:
        return dict(binding(payload))
    except StagedHandoffContractError:
        raise
    except ValueError as exc:
        raise StagedHandoffContractError(str(exc)) from exc


def evaluate_staged_monitor_membership(
    request: dict[str, Any],
) -> dict[str, Any]:
    """Decide staged-monitor membership facts from durable monitor state."""
    binding = require_rust_binding("evaluate_staged_monitor_membership")
    try:
        return dict(binding(request))
    except StagedHandoffContractError:
        raise
    except ValueError as exc:
        raise StagedHandoffContractError(str(exc)) from exc


def project_monitor_turn_state(
    monitor_state: str | None,
    stage_held: bool = False,
) -> str | None:
    """Project a monitor turn state from durable monitor facts.

    A ``staged`` state with a truthy held flag projects as ``held``; every
    other state passes through unchanged. Filesystem fallback loaders call
    this so both load paths agree with the Rust scanner.
    """
    binding = require_rust_binding("project_monitor_turn_state")
    projected = binding(monitor_state, stage_held)
    if projected is None:
        return None
    if not isinstance(projected, str):
        raise TypeError(
            "project_monitor_turn_state binding returned a non-string state"
        )
    return projected


def evaluate_staged_owner_liveness(request: dict[str, Any]) -> dict[str, Any]:
    """Decide whether a staged monitor remains a pending owner."""
    binding = require_rust_binding("evaluate_staged_owner_liveness")
    try:
        return dict(binding(request))
    except StagedHandoffContractError:
        raise
    except ValueError as exc:
        raise StagedHandoffContractError(str(exc)) from exc


def evaluate_inactive_staged_handoff(request: dict[str, Any]) -> dict[str, Any]:
    """Decide whether a staged handoff is inactive and settlement-eligible.

    The request carries typed host observations (stage/receipt identity and
    validity, origin terminal outcome, observed execution, finalization, and
    recovery). Unknown or malformed observations preserve the pending owner.
    """
    binding = require_rust_binding("evaluate_inactive_staged_handoff")
    try:
        return dict(binding(request))
    except StagedHandoffContractError:
        raise
    except ValueError as exc:
        raise StagedHandoffContractError(str(exc)) from exc


def evaluate_staged_self_wait(request: dict[str, Any]) -> dict[str, Any]:
    """Decide whether a wait is a self-wait on the caller's staged run."""
    binding = require_rust_binding("evaluate_staged_self_wait")
    try:
        return dict(binding(request))
    except StagedHandoffContractError:
        raise
    except ValueError as exc:
        raise StagedHandoffContractError(str(exc)) from exc


def evaluate_readopted_monitor_supersession(
    request: dict[str, Any],
) -> dict[str, Any]:
    """Decide whether a readopted monitor supersedes its failed starter."""
    binding = require_rust_binding("evaluate_readopted_monitor_supersession")
    try:
        return dict(binding(request))
    except StagedHandoffContractError:
        raise
    except ValueError as exc:
        raise StagedHandoffContractError(str(exc)) from exc


#: Mirrors Rust ``RECOVERY_CONTEXT_WIRE_SCHEMA_VERSION``.
RECOVERY_CONTEXT_WIRE_SCHEMA_VERSION = 1


def recovery_context_wire_schema_version() -> int:
    """Return the Rust recovery-context wire schema version."""
    binding = require_rust_binding("recovery_context_wire_schema_version")
    return int(binding())


def recovery_adoption_lock_filename() -> str:
    """Return the shared adoption-lock filename."""
    binding = require_rust_binding("recovery_adoption_lock_filename")
    return str(binding())


def validate_recovery_context(context: dict[str, Any]) -> dict[str, Any]:
    """Validate a recovery-context companion dict via Rust."""
    binding = require_rust_binding("validate_recovery_context")
    try:
        return dict(binding(context))
    except StagedHandoffContractError:
        raise
    except ValueError as exc:
        raise StagedHandoffContractError(str(exc)) from exc


def evaluate_recovery_decision(request: dict[str, Any]) -> dict[str, Any]:
    """Decide the replay action for observed recovery evidence via Rust."""
    binding = require_rust_binding("evaluate_recovery_decision")
    try:
        return dict(binding(request))
    except StagedHandoffContractError:
        raise
    except ValueError as exc:
        raise StagedHandoffContractError(str(exc)) from exc


def receipt_transition_allowed(
    current: dict[str, Any] | None,
    next_receipt: dict[str, Any],
    staged_id: str,
) -> bool:
    """Return whether *next_receipt* may replace *current* for *staged_id*.

    ``None`` stands for an absent receipt. Malformed input raises
    ``StagedHandoffContractError``; a racing hold over an adopted receipt
    returns ``False``.
    """
    binding = require_rust_binding("staged_handoff_receipt_transition_allowed")
    try:
        return bool(binding(current, next_receipt, staged_id))
    except StagedHandoffContractError:
        raise
    except ValueError as exc:
        raise StagedHandoffContractError(str(exc)) from exc


def staged_reconcile_page(
    index_path: str, projects_root: str, cursor: dict[str, Any], limit: int
) -> dict[str, Any]:
    """Read a bounded Rust-selected page, including historical staged origins."""
    binding = require_rust_binding("staged_reconcile_page")
    return dict(binding(index_path, projects_root, cursor, limit))
