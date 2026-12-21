"""Gather the host facts passed to core strand-escalation eligibility."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from sase.agent.auto_restart.forward import recovery_in_flight
from sase.agent.escalation_facts import EscalationFacts, gather_escalation_facts
from sase.agent.names._common import is_process_alive
from sase.bead.stranded_facts import has_pending_staged_handoff
from sase.config import get_escalation_config
from sase.core.escalation_facade import (
    escalation_decision,
    escalation_incident_wire_schema_version,
    strand_escalation_eligible,
)
from sase.core.stranded_work_facade import StrandedWorkVerdict


def _read_json(path: Path) -> dict[str, Any]:
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (FileNotFoundError, OSError, ValueError, UnicodeError):
        return {}
    return dict(raw) if isinstance(raw, dict) else {}


def _session_turn(meta: dict[str, Any]) -> dict[str, Any]:
    raw = meta.get("agent_session_turn")
    return dict(raw) if isinstance(raw, dict) else {}


def _strand_eligibility_request(
    project: str,
    verdict: StrandedWorkVerdict,
    facts: EscalationFacts,
    *,
    now: float,
    rollout_cutoff: float,
    ledger: dict[str, Any],
) -> dict[str, Any] | None:
    """Build the exact Rust eligibility wire for one stranded leaf.

    ``None`` means Python could not prove the last-turn artifact identity. The
    reducer remains the source for the verdict itself; Python only reads the
    lifecycle facts it owns and Rust makes the eligibility decision.
    """
    artifact_dir = verdict.last_turn_artifact_dir
    if not artifact_dir:
        return None
    root = Path(artifact_dir)
    meta = _read_json(root / "agent_meta.json")
    done = _read_json(root / "done.json")
    turn = _session_turn(meta)
    done_outcome = str(done.get("outcome") or "").strip().lower()
    turn_kind = str(meta.get("turn_kind") or turn.get("kind") or "").strip().lower()
    turn_state = str(turn.get("state") or "").strip().lower()
    config = get_escalation_config()
    in_recovery = recovery_in_flight(artifact_dir)
    last_turn_facts = {
        "model_facts": dict(facts.model_facts),
        "pinned": bool(facts.policy.get("pinned")),
        "killed": done_outcome in {"killed", "stopped", "cancelled", "canceled"},
        "hijacked": done_outcome == "hijacked",
        "recovery_in_flight": in_recovery,
        "auto_restart_claim": in_recovery or isinstance(done.get("recovery"), dict),
        "staged_handoff": has_pending_staged_handoff(artifact_dir),
        "live_monitor": turn_kind == "monitor"
        and turn_state in {"running", "pending", "settling"},
        "live_gate": turn_kind == "gate"
        and turn_state in {"running", "pending", "settling"},
        "live_owner": is_process_alive(meta, root),
    }
    return {
        "schema_version": escalation_incident_wire_schema_version(),
        "verdict": {
            "bead_id": verdict.bead_id,
            "kind": verdict.kind,
            "state": verdict.state,
            "reason": verdict.reason,
            "since": verdict.since,
        },
        "last_turn_facts": last_turn_facts,
        "policy": {
            "floors": {"strand": config.floors.strand},
            "ladder": list(config.ladder),
            "top_models": list(config.top_models),
            "respect_pinned_models": config.respect_pinned_models,
            "strand_causes": list(config.strand_causes),
            "rollout_cutoff": rollout_cutoff,
            "settle_grace_seconds": 120.0,
        },
        "ledger": ledger,
        "now": now,
        "project": project,
        "alias_candidates": {
            rung: list(candidates)
            for rung, candidates in facts.alias_candidates.items()
        },
    }


def strand_eligibility(
    project: str,
    verdict: StrandedWorkVerdict,
    *,
    now: float,
    rollout_cutoff: float,
    ledger: dict[str, Any],
) -> tuple[dict[str, Any] | None, EscalationFacts | None]:
    """Gather facts and call the Rust eligibility policy for one verdict."""
    artifact_dir = verdict.last_turn_artifact_dir
    if not artifact_dir:
        return None, None
    facts = gather_escalation_facts(artifact_dir)
    request = _strand_eligibility_request(
        project,
        verdict,
        facts,
        now=now,
        rollout_cutoff=rollout_cutoff,
        ledger=ledger,
    )
    if request is None:
        return None, facts
    return strand_escalation_eligible(request), facts


def concrete_strand_recovery_decision(
    facts: EscalationFacts,
) -> dict[str, Any] | None:
    """Return the strand-floor decision only when it names a concrete model."""
    decision = escalation_decision(facts.decision_request("strand"))
    concrete = decision.get("concrete")
    if decision.get("verdict") != "escalate" or not (
        isinstance(concrete, str) and concrete.strip()
    ):
        return None
    return decision


__all__ = ["concrete_strand_recovery_decision", "strand_eligibility"]
