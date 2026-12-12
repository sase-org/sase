"""Shared policy inputs and records for escalation staging."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
import json
from pathlib import Path
from typing import Any

from sase.agent.escalation_facts import EscalationFacts, gather_escalation_facts
from sase.core.escalation_facade import (
    CapabilityRankRequest,
    capability_rank,
    capability_rung_wire_schema_version,
    escalation_decision,
)
from sase.plan_chain import agent_session_value

FORWARD_CATEGORIES = (
    "authority",
    "destructive",
    "other",
    "physical",
    "preference",
    "scope",
    "secret",
    "spending",
)

FORWARD_CATEGORY_DEFAULT = "unspecified"

ESCALATION_NAME_TOKEN = "esc"


@dataclass(frozen=True, slots=True)
class StagedBoundary:
    """A staged handoff record plus the stage-time user message."""

    record: dict[str, Any]
    message: str
    forward_incident_id: str | None = None
    forward_category: str | None = None


def read_agent_meta(artifacts_dir: str) -> dict[str, Any]:
    try:
        raw = json.loads(
            (Path(artifacts_dir) / "agent_meta.json").read_text(encoding="utf-8")
        )
    except (FileNotFoundError, json.JSONDecodeError, OSError, UnicodeError):
        return {}
    return dict(raw) if isinstance(raw, dict) else {}


def resolve_session_id(artifacts_dir: str, meta: Mapping[str, Any]) -> str | None:
    session = agent_session_value(meta)
    if isinstance(session, str) and session.strip():
        return session.strip()
    name = meta.get("name")
    if isinstance(name, str) and name.strip():
        return name.strip()
    return None


def predecessor_name(meta: Mapping[str, Any]) -> str:
    name = meta.get("name")
    if isinstance(name, str) and name.strip():
        return name.strip()
    return "unknown"


def optional_text(value: object) -> str | None:
    if isinstance(value, str) and value.strip():
        return value.strip()
    return None


def asker_rank_fields(
    artifacts_dir: str,
    trigger: str = "question",
    *,
    facts: EscalationFacts | None = None,
    decision: Mapping[str, Any] | None = None,
    incidents_used: int | None = None,
) -> dict[str, Any]:
    """Return the exact policy inputs and decision recorded for a human gate."""
    fallback: dict[str, Any] = {
        "rung": None,
        "resolved_concrete": None,
        "requested_alias": None,
        "alias_trail": [],
        "policy_digest": None,
        "pinned_exempt": False,
        "trigger": trigger,
        "budget_used": max(0, incidents_used or 0),
        "pipe_depth": 0,
    }
    try:
        facts = facts or gather_escalation_facts(
            artifacts_dir, incidents_used=incidents_used or 0
        )
    except Exception:  # noqa: BLE001 - rank is additive; staging still proceeds.
        return fallback
    policy_budget = facts.policy.get("incidents_used", 0)
    policy_depth = facts.policy.get("pipe_depth", 0)
    fallback["budget_used"] = policy_budget if type(policy_budget) is int else 0
    fallback["pipe_depth"] = policy_depth if type(policy_depth) is int else 0
    try:
        decision = (
            dict(decision)
            if decision is not None
            else escalation_decision(
                facts.decision_request(trigger)  # type: ignore[arg-type]
            )
        )
    except Exception:  # noqa: BLE001 - caller still stages the human boundary.
        decision = {}
    try:
        request: CapabilityRankRequest = {
            "schema_version": capability_rung_wire_schema_version(),
            "ladder": list(facts.policy.get("ladder") or []),
            "model_facts": dict(facts.model_facts),
            "alias_candidates": {
                rung: list(candidates)
                for rung, candidates in facts.alias_candidates.items()
            },
            "top_models": list(facts.policy.get("top_models") or []),
        }
        rank = capability_rank(request)
    except Exception:  # noqa: BLE001 - rank is additive; staging still proceeds.
        rank = {}
    budget_used = facts.policy.get("incidents_used", 0)
    pipe_depth = facts.policy.get("pipe_depth", 0)
    return {
        "rung": rank.get("rung"),
        "resolved_concrete": rank.get("resolved_concrete")
        or decision.get("resolved_concrete"),
        "requested_alias": decision.get("requested_alias"),
        "alias_trail": list(decision.get("alias_trail") or []),
        "policy_digest": decision.get("policy_digest"),
        "pinned_exempt": bool(decision.get("pinned_exempt")),
        "trigger": trigger,
        "budget_used": budget_used if type(budget_used) is int else 0,
        "pipe_depth": pipe_depth if type(pipe_depth) is int else 0,
        "decision": decision.get("verdict"),
        "decision_reason": decision.get("reason"),
        "decision_from_rung": decision.get("from_rung"),
        "decision_to_rung": decision.get("to_rung"),
        "provider_switched": bool(decision.get("provider_switched")),
    }
