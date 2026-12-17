"""Gather launch facts and policy input for escalation-floor decisions."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
import json
from pathlib import Path
from typing import Any

from sase.agent.escalation_lineage import escalation_lineage_from_mapping
from sase.agent.hijack.config import build_alias_candidates
from sase.config import get_escalation_config, get_max_agent_pipe_chain
from sase.core.escalation_facade import (
    EscalationDecisionRequest,
    EscalationTrigger,
    capability_rung_wire_schema_version,
)


@dataclass(frozen=True, slots=True)
class EscalationFacts:
    """Serializable model facts, alias candidates, and policy for one agent."""

    model_facts: Mapping[str, Any]
    alias_candidates: Mapping[str, tuple[str, ...]]
    policy: Mapping[str, Any]

    def decision_request(self, trigger: EscalationTrigger) -> EscalationDecisionRequest:
        """Return a core decision request for one of the supported triggers."""
        return {
            "schema_version": capability_rung_wire_schema_version(),
            "trigger": trigger,
            "model_facts": dict(self.model_facts),
            "alias_candidates": {
                rung: list(candidates)
                for rung, candidates in self.alias_candidates.items()
            },
            "policy": dict(self.policy),
        }


def _read_meta(artifacts_dir: str | Path) -> dict[str, Any]:
    try:
        raw = json.loads(
            (Path(artifacts_dir) / "agent_meta.json").read_text(encoding="utf-8")
        )
    except (FileNotFoundError, json.JSONDecodeError, OSError, UnicodeError):
        return {}
    return dict(raw) if isinstance(raw, Mapping) else {}


def _session_root_meta(
    artifacts_dir: str | Path,
    own_meta: Mapping[str, Any],
) -> Mapping[str, Any]:
    """Read the root member's metadata when this artifact is a session child."""
    session = own_meta.get("agent_session")
    if not isinstance(session, str) or not session:
        return own_meta
    if own_meta.get("agent_session_role") == "root":
        return own_meta
    try:
        from sase.agent.names import find_agent_session_by_member_artifact_dir

        found = find_agent_session_by_member_artifact_dir(artifacts_dir)
    except (ImportError, OSError, RuntimeError, ValueError):
        return own_meta
    if found is None:
        return own_meta
    agent_session, _member = found
    root = agent_session.root
    if root is None:
        return own_meta
    return _read_meta(root.artifacts_dir)


def _optional_text(meta: Mapping[str, Any], key: str) -> str | None:
    value = meta.get(key)
    return value.strip() if isinstance(value, str) and value.strip() else None


def _pipe_depth(meta: Mapping[str, Any]) -> int:
    value = meta.get("pipe_depth")
    return value if type(value) is int and value >= 0 else 0


def gather_escalation_facts(
    artifacts_dir: str | Path,
    *,
    incidents_used: int = 0,
) -> EscalationFacts:
    """Read agent and session-root metadata and assemble the core policy input.

    Model rank, floor decisions, provider routing, and decision digests are
    computed by sase-core. This function only gathers persisted facts and
    availability-filtered alias candidates.
    """
    meta = _read_meta(artifacts_dir)
    root_meta = _session_root_meta(artifacts_dir, meta)
    lineage = escalation_lineage_from_mapping(meta.get("escalation_lineage"))
    config = get_escalation_config()
    ladder = config.ladder

    alias_trail = meta.get("model_alias_trail")
    if not isinstance(alias_trail, list):
        alias_trail = []
    alias_trail = [item for item in alias_trail if isinstance(item, str) and item]

    _escalation_provider = _optional_text(meta, "llm_provider")
    _escalation_model = _optional_text(meta, "model")
    _escalation_effort = _optional_text(meta, "reasoning_effort")
    if _escalation_effort is not None:
        from sase.llm_provider.registry import honoured_reasoning_effort

        _escalation_effort = honoured_reasoning_effort(
            _escalation_provider,
            _escalation_effort,
            model=_escalation_model,
        )
    model_facts: dict[str, Any] = {
        "alias": _optional_text(meta, "model_alias"),
        "alias_trail": alias_trail,
        "provider": _escalation_provider,
        "model": _escalation_model,
        "effort": _escalation_effort,
        "lineage_to_rung": lineage.to_rung if lineage is not None else None,
    }
    pinned = (
        root_meta.get("prompt_origin") == "typed"
        and root_meta.get("explicit_concrete_model_directive") is True
    )
    used = incidents_used if type(incidents_used) is int and incidents_used >= 0 else 0
    candidates = build_alias_candidates(ladder)
    floors = config.floors
    ladder_list = list(ladder)
    voluntary_floor = ladder_list[-1] if ladder_list else None
    policy: dict[str, Any] = {
        "floors": {
            "question": floors.question,
            "tale_plan": floors.tale_plan,
            "epic_plan": floors.epic_plan,
            "strand": floors.strand,
            "voluntary": voluntary_floor,
        },
        "ladder": list(ladder_list),
        "top_models": list(config.top_models),
        "respect_pinned_models": config.respect_pinned_models,
        "pinned": pinned,
        "pipe_depth": _pipe_depth(meta),
        "pipe_chain_cap": get_max_agent_pipe_chain(),
        "incidents_used": used,
        "max_incidents_per_session": config.max_incidents_per_session,
        # The approved plan selects same-provider-first, then floor-alias
        # fallback when that provider has no candidate.
        "cross_provider": "floor_alias_fallback",
    }
    return EscalationFacts(
        model_facts=model_facts,
        alias_candidates={rung: tuple(values) for rung, values in candidates.items()},
        policy=policy,
    )


__all__ = ["EscalationFacts", "gather_escalation_facts"]
