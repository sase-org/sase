"""Typed Python calls into sase-core's capability-rung policy."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any, Literal, TypedDict

from sase.core.rust import require_rust_binding

EscalationTrigger = Literal[
    "question", "tale_plan", "epic_plan", "legend_plan", "strand", "voluntary"
]


class EscalationDecisionRequest(TypedDict):
    """Input mapping accepted by the core escalation decision binding."""

    schema_version: int
    trigger: EscalationTrigger
    model_facts: dict[str, Any]
    alias_candidates: dict[str, list[str]]
    policy: dict[str, Any]


class CapabilityRankRequest(TypedDict):
    """Input mapping accepted by the core capability-rank binding."""

    schema_version: int
    ladder: list[str]
    model_facts: dict[str, Any]
    alias_candidates: dict[str, list[str]]
    top_models: list[str]


def _mapping_result(binding_name: str, request: Mapping[str, Any]) -> dict[str, Any]:
    raw = require_rust_binding(binding_name)(dict(request))
    if not isinstance(raw, Mapping):
        raise RuntimeError(f"sase_core_rs {binding_name} returned a non-mapping result")
    return dict(raw)


def capability_rung_wire_schema_version() -> int:
    """Return the capability-rung binding schema version."""
    return int(require_rust_binding("capability_rung_wire_schema_version")())


def capability_rank(request: CapabilityRankRequest) -> dict[str, Any]:
    """Rank model facts on the configured capability ladder in sase-core."""
    return _mapping_result("capability_rank", request)


def escalation_decision(request: EscalationDecisionRequest) -> dict[str, Any]:
    """Evaluate one trigger's escalation floor in sase-core."""
    return _mapping_result("escalation_decision", request)


def strand_escalation_eligible(request: Mapping[str, Any]) -> dict[str, Any]:
    """Evaluate whether one stranded episode may receive its bounded recovery."""
    return _mapping_result("strand_escalation_eligible", request)


def escalation_incident_wire_schema_version() -> int:
    """Return the escalation-incident binding schema version."""
    return int(require_rust_binding("escalation_incident_wire_schema_version")())


def escalation_episode_key(request: Mapping[str, Any]) -> dict[str, Any]:
    """Build the episode key for one trigger in sase-core."""
    return _mapping_result("escalation_episode_key", request)


def escalation_episode_budget(request: Mapping[str, Any]) -> dict[str, Any]:
    """Whether an episode key already has an incident in sase-core."""
    return _mapping_result("escalation_episode_budget", request)


def apply_escalation_incident_transition(
    request: Mapping[str, Any],
) -> dict[str, Any]:
    """Apply one pure incident transition in sase-core."""
    return _mapping_result("apply_escalation_incident_transition", request)


__all__ = [
    "CapabilityRankRequest",
    "EscalationDecisionRequest",
    "EscalationTrigger",
    "apply_escalation_incident_transition",
    "capability_rank",
    "capability_rung_wire_schema_version",
    "escalation_decision",
    "escalation_episode_budget",
    "escalation_episode_key",
    "escalation_incident_wire_schema_version",
    "strand_escalation_eligible",
]
