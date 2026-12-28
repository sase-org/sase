"""Thin Python wrappers around the Rust-owned Agent Hijack policy.

The Rust core owns the ledger/eligibility state machine, the never-downgrade
rung walk, the successor prompt text, keep-work preview assembly, and
abandoned-resolution decisions; Python owns config, evidence, launches, and
I/O. These wrappers pass plain JSON-shaped dicts straight through
:mod:`sase.core.rust` with no Python fallback: a missing binding means the
wheel predates the hijack feature.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import asdict, is_dataclass
from typing import Any

from sase.core.agent_auto_restart_wire import AgentRecoveryWire
from sase.core.rust import require_rust_binding

ESCALATION_WIRE_SCHEMA_VERSION = 1
CONTINUATION_WIRE_SCHEMA_VERSION = 1
PREVIEW_WIRE_SCHEMA_VERSION = 1
RECONCILE_WIRE_SCHEMA_VERSION = 1
LATCH_WIRE_SCHEMA_VERSION = 1


def agent_hijack_wire_schema_version() -> int:
    """Return the Agent Hijack wire schema version from ``sase_core_rs``."""
    binding = require_rust_binding("agent_hijack_wire_schema_version")
    return int(binding())


def advance_agent_hijack_record(
    record: Mapping[str, Any], event: Mapping[str, Any]
) -> dict[str, Any]:
    """Advance one hijack record through the core state machine."""
    binding = require_rust_binding("advance_agent_hijack_record")
    return dict(binding(dict(record), dict(event)))


def agent_hijack_provenance(source: Mapping[str, Any]) -> dict[str, Any]:
    """Decide whose hold a ledger record, ``recovery`` object or list row describes.

    ``held_by`` is ``person``, ``reboot`` or ``uncertain``. Only ``reboot``
    names a ``restart_id``, and only ``uncertain`` names a ``problem``.
    """
    binding = require_rust_binding("agent_hijack_provenance")
    origin, restart_id = (
        None if value is None else str(value)
        for value in (source.get("origin"), source.get("restart_id"))
    )
    return dict(binding(origin, restart_id))


def agent_hijack_reboot_pause(request: Mapping[str, Any]) -> dict[str, Any]:
    """Decide a processless reboot stop, separately from interactive hijack.

    Pass the saved ``turn`` and freshly read ``observed`` Turn mappings, the
    restart ID, current and ended boot IDs, restart agent facts and explicit
    ``finalizer_alive`` and ``has_staged_handoff`` observations. Only an
    eligible processless decision permits taking custody without a signal.
    """
    return dict(require_rust_binding("agent_hijack_reboot_pause")(dict(request)))


def agent_hijack_reboot_expiry(request: Mapping[str, Any]) -> dict[str, Any]:
    """Decide when to warn about a held workspace and when to verify expiry.

    Supply the ledger record, parsed ``hijacked_at``, ``ttl_days``, ``now`` and
    any successful ``warned_key`` and ``warned_at`` receipt. Times are Unix
    seconds. A ``verify`` decision still requires fresh readback and ledger CAS.
    """
    return dict(require_rust_binding("agent_hijack_reboot_expiry")(dict(request)))


def agent_hijack_latch_wire_schema_version() -> int:
    """Return the latch observation and reconciliation schema version."""
    binding = require_rust_binding("agent_hijack_latch_wire_schema_version")
    return int(binding())


def agent_hijack_latch_observe(
    record: Mapping[str, Any], facts: Mapping[str, Any]
) -> dict[str, Any]:
    """Observe a latch after Rust validates target and owner identity."""
    binding = require_rust_binding("agent_hijack_latch_observe")
    return dict(binding(dict(record), dict(facts)))


def hijack_latch_reconcile(
    record: Mapping[str, Any], facts: Mapping[str, Any]
) -> dict[str, Any]:
    """Reconcile pending latch ownership from process and successor evidence."""
    binding = require_rust_binding("hijack_latch_reconcile")
    return dict(binding(dict(record), dict(facts)))


def hijack_latch_force_eligibility(
    record: Mapping[str, Any], now_unix: float
) -> dict[str, Any]:
    """Evaluate the 120-second explicit force rule at injected time."""
    binding = require_rust_binding("hijack_latch_force_eligibility")
    return dict(binding(dict(record), float(now_unix)))


def agent_hijack_eligibility(facts: Mapping[str, Any]) -> dict[str, Any]:
    """Evaluate a local agent row against the v1 hijack rules."""
    binding = require_rust_binding("agent_hijack_eligibility")
    return dict(binding(dict(facts)))


def agent_hijack_eligibility_wire_schema_version() -> int:
    """Return the hijack eligibility facts/decision wire schema version."""
    binding = require_rust_binding("agent_hijack_eligibility_wire_schema_version")
    return int(binding())


def agent_hijack_decide(facts: Mapping[str, Any]) -> dict[str, Any]:
    """Decide a hijack request against the v2 facts wire.

    *facts* mirrors ``AgentHijackEligibilityFactsV2Wire``. Returns the
    ``AgentHijackEligibilityDecisionV2Wire`` dict with ``mode``
    (``immediate``/``latched``/``redirect``/``refused``), ``code``,
    ``message``, ``next_action``, ``redirect_op``, and ``adapter``.
    """
    binding = require_rust_binding("agent_hijack_decide")
    return dict(binding(dict(facts)))


def agent_hijack_select_occupant(request: Mapping[str, Any]) -> dict[str, Any]:
    """Select the session's occupying member from its roster.

    *request* mirrors ``AgentHijackOccupantSelectionRequestWire``
    (``schema_version`` plus a ``members`` list). Returns the
    ``AgentHijackOccupantSelectionWire`` dict with ``selected_index`` and
    the ``reason`` string ``--explain`` prints.
    """
    binding = require_rust_binding("agent_hijack_select_occupant")
    return dict(binding(dict(request)))


def agent_hijack_status_for_done_marker(
    outcome: str | None, recovery: Mapping[str, Any] | AgentRecoveryWire | None
) -> str | None:
    """Derive the user-facing status from hijack done-marker facts."""
    if recovery is None:
        recovery_data = None
    elif isinstance(recovery, Mapping):
        recovery_data = dict(recovery)
    elif is_dataclass(recovery):
        recovery_data = asdict(recovery)
    else:
        raise TypeError("recovery must be a mapping, dataclass, or None")
    binding = require_rust_binding("agent_hijack_status_for_done_marker")
    status = binding(outcome, recovery_data)
    return None if status is None else str(status)


def escalation_wire_schema_version() -> int:
    """Return the hijack escalation wire schema version."""
    binding = require_rust_binding("agent_hijack_escalation_wire_schema_version")
    return int(binding())


def continuation_wire_schema_version() -> int:
    """Return the hijack continuation wire schema version."""
    binding = require_rust_binding("agent_hijack_continuation_wire_schema_version")
    return int(binding())


def normalize_hijack_rung(value: str) -> str:
    """Normalize a ladder rung to ``@``-prefixed canonical form."""
    binding = require_rust_binding("normalize_hijack_rung")
    return str(binding(value))


def hijack_escalation_target(request: dict[str, Any]) -> dict[str, Any]:
    """Compute the never-downgrade escalation target for a hijacked run.

    *request* mirrors ``AgentHijackEscalationRequestWire``: ``model_facts``,
    ``ladder``, ``alias_candidates``, ``top_models``, ``lineage_to_rung``, and
    ``stalled_concrete``. Returns the result wire dict with ``available``,
    ``kind`` (``escalate``/``switch``), ``from_rung``, ``to_rung``,
    ``concrete``, and ``reason``.
    """
    binding = require_rust_binding("agent_hijack_escalation_target")
    return dict(binding(request))


def hijack_continuation_prompt(request: dict[str, Any]) -> str:
    """Build the continuation prompt for a hijack successor."""
    binding = require_rust_binding("agent_hijack_continuation_prompt")
    return str(binding(request))


def strip_hijack_launch_directives(prompt: str) -> str:
    """Strip launch-only directives, preserving fenced code blocks."""
    binding = require_rust_binding("strip_hijack_launch_directives")
    return str(binding(prompt))


def hijack_recovery_preview_wire_schema_version() -> int:
    """Return the hijack recovery preview wire schema version."""
    binding = require_rust_binding("hijack_recovery_preview_wire_schema_version")
    return int(binding())


def assemble_hijack_recovery_preview(request: Mapping[str, Any]) -> dict[str, Any]:
    """Assemble a side-effect-free keep-work recovery preview.

    *request* mirrors ``AgentHijackRecoveryPreviewRequestWire``: ledger
    identity, header facts, a precomputed escalation result, and the stalled
    concrete continue target. Optional ``scope`` selects the monitor row
    set. LLM Restart, Edit, and Dismiss stay unavailable until Python
    patches release rows.
    """
    binding = require_rust_binding("hijack_recovery_preview")
    return dict(binding(dict(request)))


def hijack_recovery_reconcile_wire_schema_version() -> int:
    """Return the hijack recovery reconcile wire schema version."""
    binding = require_rust_binding("hijack_recovery_reconcile_wire_schema_version")
    return int(binding())


def hijack_recovery_reconcile(
    record: Mapping[str, Any], facts: Mapping[str, Any]
) -> dict[str, Any]:
    """Decide how to repair an abandoned resolving hijack record.

    *record* is an ``AgentHijackRecordWire`` dict. *facts* mirrors
    ``AgentHijackReconcileFactsWire``: resolver liveness (pid plus process
    identity token), successor observation kind, and launch/admission
    identity matches. Names alone are not proof of a successor.
    """
    binding = require_rust_binding("hijack_recovery_reconcile")
    return dict(binding(dict(record), dict(facts)))


def hijack_recovery_execution_wire_schema_version() -> int:
    """Return the recovery execution policy wire schema version."""
    binding = require_rust_binding("hijack_recovery_execution_wire_schema_version")
    return int(binding())


def hijack_recovery_effective_target(request: Mapping[str, Any]) -> dict[str, Any]:
    """Resolve a pinned target using Rust-owned model precedence."""
    binding = require_rust_binding("hijack_recovery_effective_target")
    return dict(binding(dict(request)))


def hijack_recovery_validate_execution(
    record: Mapping[str, Any],
    pinned_target: str,
    facts: Mapping[str, Any],
) -> dict[str, Any]:
    """Validate held preparation or the owner of a resolving dispatch."""
    binding = require_rust_binding("hijack_recovery_validate_execution")
    return dict(binding(dict(record), str(pinned_target), dict(facts)))


def hijack_recovery_confirm(
    record: Mapping[str, Any], facts: Mapping[str, Any]
) -> dict[str, Any]:
    """Decide whether observed successor evidence proves settlement."""
    binding = require_rust_binding("hijack_recovery_confirm")
    return dict(binding(dict(record), dict(facts)))


def hijack_recovery_rollback(
    record: Mapping[str, Any], facts: Mapping[str, Any]
) -> dict[str, Any]:
    """Decide whether proven termination and restored custody permit retry."""
    binding = require_rust_binding("hijack_recovery_rollback")
    return dict(binding(dict(record), dict(facts)))


__all__ = [
    "CONTINUATION_WIRE_SCHEMA_VERSION",
    "ESCALATION_WIRE_SCHEMA_VERSION",
    "PREVIEW_WIRE_SCHEMA_VERSION",
    "RECONCILE_WIRE_SCHEMA_VERSION",
    "LATCH_WIRE_SCHEMA_VERSION",
    "advance_agent_hijack_record",
    "agent_hijack_decide",
    "agent_hijack_eligibility",
    "agent_hijack_eligibility_wire_schema_version",
    "agent_hijack_provenance",
    "agent_hijack_reboot_expiry",
    "agent_hijack_reboot_pause",
    "agent_hijack_select_occupant",
    "agent_hijack_status_for_done_marker",
    "agent_hijack_wire_schema_version",
    "agent_hijack_latch_wire_schema_version",
    "agent_hijack_latch_observe",
    "continuation_wire_schema_version",
    "escalation_wire_schema_version",
    "hijack_continuation_prompt",
    "hijack_escalation_target",
    "assemble_hijack_recovery_preview",
    "hijack_recovery_preview_wire_schema_version",
    "hijack_recovery_reconcile",
    "hijack_recovery_reconcile_wire_schema_version",
    "hijack_recovery_execution_wire_schema_version",
    "hijack_recovery_effective_target",
    "hijack_recovery_validate_execution",
    "hijack_recovery_confirm",
    "hijack_recovery_rollback",
    "hijack_latch_force_eligibility",
    "hijack_latch_reconcile",
    "normalize_hijack_rung",
    "strip_hijack_launch_directives",
]
