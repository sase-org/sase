"""Plan handoff escalation staging."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any
import uuid

from sase.agent.escalation_facts import EscalationFacts, gather_escalation_facts
from sase.agent.escalation_ledger import (
    EpisodeAlreadyReserved,
    apply_incident_event,
    episode_key_for,
    incident_for_episode,
    session_incident_count,
    stamp_event,
)
from sase.agent.escalation_lineage import EscalationLineage, read_escalation_lineage
from sase.agent.escalation_prompt import build_escalation_successor_prompt
from sase.agent.staged_handoff import build_pipe_staged_record
from sase.core.escalation_facade import escalation_decision
from sase.agent._escalation_stage_shared import (
    ESCALATION_NAME_TOKEN,
    FORWARD_CATEGORY_DEFAULT,
    asker_rank_fields,
    optional_text,
    predecessor_name,
    read_agent_meta,
    resolve_session_id,
)

PLAN_TRIGGERS = ("tale_plan", "epic_plan", "legend_plan")

_PLAN_ESCALATION_STAGED_MESSAGE = (
    "Staged escalation to {to_rung} (below {floor} floor). Finish with /sase_final."
)

_PLAN_TRIGGER_FLOOR_LABEL = {
    "tale_plan": "tale plan",
    "epic_plan": "epic plan",
    "legend_plan": "legend plan",
}


@dataclass(frozen=True, slots=True)
class PlanStagedDecision:
    """The plan floor check: either an escalation pipe or ordinary-flow extras."""

    record: dict[str, Any] | None
    message: str | None
    extras: dict[str, Any]
    forward_incident_id: str | None = None
    forward_category: str | None = None


def _plan_extra_payload(
    *,
    artifacts_dir: str,
    asker_rank: Mapping[str, Any] | None = None,
    escalation_unavailable: str | None = None,
    forward_category: str | None = None,
) -> dict[str, Any]:
    extra: dict[str, Any] = {
        "asker_rank": dict(asker_rank)
        if asker_rank is not None
        else asker_rank_fields(artifacts_dir, "tale_plan")
    }
    if escalation_unavailable:
        extra["escalation_unavailable"] = escalation_unavailable
    if forward_category:
        extra["forward_category"] = forward_category
    return extra


def _plan_draft_payload(
    *,
    draft_path: str,
    tier: str,
    bead_association: Mapping[str, Any],
) -> dict[str, Any]:
    association = {
        key: value
        for key, value in dict(bead_association).items()
        if isinstance(value, str) and value
    }
    return {
        "draft_path": draft_path,
        "tier": tier,
        "bead_association": association,
    }


def _plan_pipe_record(
    *,
    prompt: str,
    model: str,
    pipe_depth: int,
    escalation: Mapping[str, Any],
    staged_id: str,
    trigger: str,
) -> dict[str, Any]:
    label = _PLAN_TRIGGER_FLOOR_LABEL.get(trigger, "plan")
    return build_pipe_staged_record(
        payload={
            "prompt": prompt,
            "reason": f"{label} floor escalation",
            "model": model,
            "name_token": ESCALATION_NAME_TOKEN,
            "fresh": False,
            "pipe_depth": pipe_depth,
            "escalation": dict(escalation),
        },
        staged_id=staged_id,
    )


def _reuse_reserved_plan_pipe(
    incident: Mapping[str, Any],
    *,
    artifacts_dir: str,
    tier: str,
    trigger: str,
) -> PlanStagedDecision | None:
    if incident.get("state") != "reserved":
        return None
    staged_id = optional_text(incident.get("staged_identity"))
    concrete = optional_text(incident.get("concrete"))
    to_rung = optional_text(incident.get("to_rung"))
    if staged_id is None or concrete is None or to_rung is None:
        return None
    draft: Mapping[str, Any] | None = None
    payload = incident.get("payload")
    if isinstance(payload, Mapping):
        raw = payload.get("plan_draft")
        if isinstance(raw, Mapping):
            draft = raw
    if draft is None:
        return None
    stored_rank = (
        payload.get("asker_rank")
        if isinstance(payload, Mapping)
        and isinstance(payload.get("asker_rank"), Mapping)
        else None
    )
    raw_pipe_depth = payload.get("pipe_depth") if isinstance(payload, Mapping) else None
    pipe_depth = (
        raw_pipe_depth if type(raw_pipe_depth) is int and raw_pipe_depth >= 0 else 0
    )
    prompt = build_escalation_successor_prompt(
        trigger=str(incident.get("trigger") or trigger),
        to_rung=to_rung,
        from_rung=optional_text(incident.get("from_rung")),
        plan=dict(draft),
    )
    label = _PLAN_TRIGGER_FLOOR_LABEL.get(trigger, "plan")
    record = _plan_pipe_record(
        prompt=prompt,
        model=concrete,
        pipe_depth=pipe_depth,
        escalation={
            "incident_id": incident.get("incident_id"),
            "trigger": incident.get("trigger") or trigger,
            "from_rung": incident.get("from_rung"),
            "to_rung": to_rung,
            "provider_switched": bool(incident.get("provider_switched")),
            "predecessor": incident.get("predecessor"),
            "payload": {
                "plan_draft": dict(draft),
                "asker_rank": dict(stored_rank)
                if stored_rank is not None
                else asker_rank_fields(artifacts_dir, trigger),
            },
        },
        staged_id=staged_id,
        trigger=trigger,
    )
    return PlanStagedDecision(
        record=record,
        message=_PLAN_ESCALATION_STAGED_MESSAGE.format(to_rung=to_rung, floor=label),
        extras={},
    )


def _forward_lineage_plan(
    *,
    artifacts_dir: str,
    lineage: EscalationLineage,
    asker_rank: Mapping[str, Any],
    forward_category: str | None,
) -> PlanStagedDecision:
    category = forward_category or FORWARD_CATEGORY_DEFAULT
    return PlanStagedDecision(
        record=None,
        message=None,
        extras=_plan_extra_payload(
            artifacts_dir=artifacts_dir,
            asker_rank=asker_rank,
            forward_category=category,
        ),
        forward_incident_id=lineage.incident_id,
        forward_category=category,
    )


def _fail_open_plan(
    *,
    artifacts_dir: str,
    reason: str,
    asker_rank: Mapping[str, Any] | None = None,
    forward_category: str | None = None,
) -> PlanStagedDecision:
    unavailable = (
        reason
        if reason.startswith("escalation unavailable:")
        else f"escalation unavailable: {reason}"
    )
    return PlanStagedDecision(
        record=None,
        message=None,
        extras=_plan_extra_payload(
            artifacts_dir=artifacts_dir,
            asker_rank=asker_rank,
            escalation_unavailable=unavailable,
            forward_category=forward_category,
        ),
    )


def _proceed_plan(
    *,
    artifacts_dir: str,
    asker_rank: Mapping[str, Any] | None = None,
    forward_category: str | None = None,
) -> PlanStagedDecision:
    return PlanStagedDecision(
        record=None,
        message=None,
        extras=_plan_extra_payload(
            artifacts_dir=artifacts_dir,
            asker_rank=asker_rank,
            forward_category=forward_category,
        ),
    )


def _stage_plan_with_session(
    *,
    artifacts_dir: str,
    trigger: str,
    draft_path: str,
    tier: str,
    bead_association: Mapping[str, Any],
    meta: Mapping[str, Any],
    session_id: str,
    facts: EscalationFacts,
    decision: Mapping[str, Any],
    asker_rank: Mapping[str, Any],
    forward_category: str | None,
) -> PlanStagedDecision:
    episode_key = episode_key_for(trigger=trigger, session_id=session_id)
    existing = incident_for_episode(episode_key)
    reused = (
        _reuse_reserved_plan_pipe(
            existing,
            artifacts_dir=artifacts_dir,
            tier=tier,
            trigger=trigger,
        )
        if existing and decision.get("verdict") != "proceed"
        else None
    )
    if reused is not None:
        return reused

    verdict = decision.get("verdict")
    if verdict == "proceed":
        result = _proceed_plan(
            artifacts_dir=artifacts_dir,
            asker_rank=asker_rank,
            forward_category=forward_category,
        )
        if existing is not None and existing.get("state") == "reserved":
            return PlanStagedDecision(
                record=result.record,
                message=result.message,
                extras=result.extras,
                forward_incident_id=optional_text(existing.get("incident_id")),
                forward_category=forward_category or FORWARD_CATEGORY_DEFAULT,
            )
        return result
    if verdict != "escalate":
        reason = optional_text(decision.get("reason")) or "escalation unavailable"
        if existing is None:
            apply_incident_event(
                stamp_event(
                    {
                        "event": "fail_open",
                        "incident_id": str(uuid.uuid4()),
                        "trigger": trigger,
                        "episode_key": episode_key,
                        "from_rung": decision.get("from_rung"),
                        "to_rung": decision.get("to_rung"),
                        "concrete": decision.get("concrete"),
                        "provider_switched": bool(decision.get("provider_switched")),
                        "policy_digest": decision.get("policy_digest"),
                        "predecessor": predecessor_name(meta),
                        "payload": {
                            "plan_draft": _plan_draft_payload(
                                draft_path=draft_path,
                                tier=tier,
                                bead_association=bead_association,
                            ),
                            "asker_rank": dict(asker_rank),
                            "pipe_depth": facts.policy.get("pipe_depth", 0),
                        },
                        "reason": reason
                        if reason.startswith("escalation unavailable:")
                        else f"escalation unavailable: {reason}",
                    }
                )
            )
        return _fail_open_plan(
            artifacts_dir=artifacts_dir,
            reason=reason,
            asker_rank=asker_rank,
            forward_category=forward_category,
        )

    to_rung = optional_text(decision.get("to_rung")) or "@large"
    concrete = optional_text(decision.get("concrete"))
    if concrete is None:
        return _fail_open_plan(
            artifacts_dir=artifacts_dir,
            reason="no floor candidate",
            asker_rank=asker_rank,
            forward_category=forward_category,
        )

    staged_id = str(uuid.uuid4())
    incident_id = str(uuid.uuid4())
    predecessor = predecessor_name(meta)
    draft = _plan_draft_payload(
        draft_path=draft_path,
        tier=tier,
        bead_association=bead_association,
    )
    try:
        apply_incident_event(
            stamp_event(
                {
                    "event": "reserve",
                    "incident_id": incident_id,
                    "trigger": trigger,
                    "episode_key": episode_key,
                    "from_rung": decision.get("from_rung"),
                    "to_rung": to_rung,
                    "concrete": concrete,
                    "provider_switched": bool(decision.get("provider_switched")),
                    "policy_digest": decision.get("policy_digest"),
                    "predecessor": predecessor,
                    "payload": {
                        "plan_draft": draft,
                        "predecessor_artifacts_dir": artifacts_dir,
                        "asker_rank": dict(asker_rank),
                        "pipe_depth": facts.policy.get("pipe_depth", 0),
                    },
                    "staged_identity": staged_id,
                }
            )
        )
    except EpisodeAlreadyReserved as exc:
        reused = _reuse_reserved_plan_pipe(
            exc.incident,
            artifacts_dir=artifacts_dir,
            tier=tier,
            trigger=trigger,
        )
        if reused is not None:
            return reused
        return _fail_open_plan(
            artifacts_dir=artifacts_dir,
            reason="an escalation is already reserved for this session",
            asker_rank=asker_rank,
            forward_category=forward_category,
        )
    prompt = build_escalation_successor_prompt(
        trigger=trigger,
        to_rung=to_rung,
        from_rung=optional_text(decision.get("from_rung")),
        plan=draft,
    )
    pipe_depth = facts.policy.get("pipe_depth")
    record = _plan_pipe_record(
        prompt=prompt,
        model=concrete,
        pipe_depth=pipe_depth if type(pipe_depth) is int and pipe_depth >= 0 else 0,
        escalation={
            "incident_id": incident_id,
            "trigger": trigger,
            "from_rung": decision.get("from_rung"),
            "to_rung": to_rung,
            "provider_switched": bool(decision.get("provider_switched")),
            "predecessor": predecessor,
            "payload": {
                "plan_draft": draft,
                "asker_rank": dict(asker_rank),
            },
        },
        staged_id=staged_id,
        trigger=trigger,
    )
    label = _PLAN_TRIGGER_FLOOR_LABEL.get(trigger, "plan")
    return PlanStagedDecision(
        record=record,
        message=_PLAN_ESCALATION_STAGED_MESSAGE.format(to_rung=to_rung, floor=label),
        extras={},
    )


def stage_plan_handoff(
    *,
    artifacts_dir: str,
    trigger: str,
    draft_path: str,
    tier: str,
    bead_association: Mapping[str, Any] | None = None,
    forward_category: str | None = None,
) -> PlanStagedDecision:
    """Check the plan floor; escalate to a pipe or return ordinary-flow extras."""
    if trigger not in PLAN_TRIGGERS:
        return _fail_open_plan(
            artifacts_dir=artifacts_dir,
            reason=f"unknown plan trigger: {trigger}",
            asker_rank=asker_rank_fields(artifacts_dir, trigger),
            forward_category=forward_category,
        )
    meta = read_agent_meta(artifacts_dir)
    lineage = read_escalation_lineage(artifacts_dir)
    session_id = resolve_session_id(artifacts_dir, meta)
    used = session_incident_count(session_id) if session_id is not None else 0
    try:
        facts = gather_escalation_facts(artifacts_dir, incidents_used=used)
        decision = escalation_decision(facts.decision_request(trigger))  # type: ignore[arg-type]
        asker_rank = asker_rank_fields(
            artifacts_dir, trigger, facts=facts, decision=decision
        )
    except Exception as exc:  # noqa: BLE001 - plan proposals fail open.
        asker_rank = asker_rank_fields(artifacts_dir, trigger, incidents_used=used)
        return _fail_open_plan(
            artifacts_dir=artifacts_dir,
            reason=str(exc),
            asker_rank=asker_rank,
            forward_category=forward_category,
        )
    if lineage is not None:
        return _forward_lineage_plan(
            artifacts_dir=artifacts_dir,
            lineage=lineage,
            asker_rank=asker_rank,
            forward_category=forward_category,
        )

    if session_id is None:
        return _fail_open_plan(
            artifacts_dir=artifacts_dir,
            reason="no session identity",
            asker_rank=asker_rank,
        )

    try:
        return _stage_plan_with_session(
            artifacts_dir=artifacts_dir,
            trigger=trigger,
            draft_path=draft_path,
            tier=tier,
            bead_association=bead_association or {},
            meta=meta,
            session_id=session_id,
            facts=facts,
            decision=decision,
            asker_rank=asker_rank,
            forward_category=forward_category,
        )
    except Exception as exc:  # noqa: BLE001 - fail-open rather than block the gate.
        return _fail_open_plan(
            artifacts_dir=artifacts_dir,
            reason=str(exc),
            asker_rank=asker_rank,
            forward_category=forward_category,
        )
