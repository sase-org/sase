"""Stage-time conversion of below-floor human boundaries into escalations."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
import json
from pathlib import Path
from typing import Any
import uuid

from sase.agent.escalation_facts import EscalationFacts, gather_escalation_facts
from sase.agent.escalation_ledger import (
    EpisodeAlreadyReserved,
    apply_incident_event,
    episode_key_for,
    incident_by_id,
    incident_for_episode,
    session_incident_count,
    stamp_event,
)
from sase.agent.escalation_lineage import EscalationLineage, read_escalation_lineage
from sase.agent.escalation_prompt import build_escalation_successor_prompt
from sase.agent.staged_handoff import (
    build_pipe_staged_record,
    build_questions_staged_record,
    read_staged_handoff,
)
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
_ESCALATION_STAGED_MESSAGE = (
    "Staged escalation to {to_rung} (below question floor). Finish with /sase_final."
)
_QUESTIONS_STAGED_MESSAGE = (
    "Staged questions handoff. Nothing starts until this turn ends; "
    "finish with `/sase_final`."
)


@dataclass(frozen=True, slots=True)
class StagedBoundary:
    """A staged handoff record plus the stage-time user message."""

    record: dict[str, Any]
    message: str
    forward_incident_id: str | None = None
    forward_category: str | None = None


def _read_meta(artifacts_dir: str) -> dict[str, Any]:
    try:
        raw = json.loads(
            (Path(artifacts_dir) / "agent_meta.json").read_text(encoding="utf-8")
        )
    except (FileNotFoundError, json.JSONDecodeError, OSError, UnicodeError):
        return {}
    return dict(raw) if isinstance(raw, dict) else {}


def _session_id(artifacts_dir: str, meta: Mapping[str, Any]) -> str | None:
    session = agent_session_value(meta)
    if isinstance(session, str) and session.strip():
        return session.strip()
    name = meta.get("name")
    if isinstance(name, str) and name.strip():
        return name.strip()
    return None


def _predecessor(meta: Mapping[str, Any]) -> str:
    name = meta.get("name")
    if isinstance(name, str) and name.strip():
        return name.strip()
    return "unknown"


def _optional_text(value: object) -> str | None:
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


def _questions_extra_payload(
    *,
    artifacts_dir: str,
    asker_rank: Mapping[str, Any] | None = None,
    escalation_unavailable: str | None = None,
    forward_category: str | None = None,
) -> dict[str, Any]:
    extra: dict[str, Any] = {
        "asker_rank": dict(asker_rank)
        if asker_rank is not None
        else asker_rank_fields(artifacts_dir)
    }
    if escalation_unavailable:
        extra["escalation_unavailable"] = escalation_unavailable
    if forward_category:
        extra["forward_category"] = forward_category
    return extra


def _questions_record(
    questions: Sequence[Mapping[str, Any]],
    *,
    artifacts_dir: str,
    asker_rank: Mapping[str, Any] | None = None,
    staged_id: str | None = None,
    escalation_unavailable: str | None = None,
    forward_category: str | None = None,
) -> dict[str, Any]:
    return build_questions_staged_record(
        questions=list(questions),
        extra_payload=_questions_extra_payload(
            artifacts_dir=artifacts_dir,
            asker_rank=asker_rank,
            escalation_unavailable=escalation_unavailable,
            forward_category=forward_category,
        ),
        staged_id=staged_id,
    )


def _pipe_record(
    *,
    prompt: str,
    model: str,
    pipe_depth: int,
    escalation: Mapping[str, Any],
    staged_id: str,
) -> dict[str, Any]:
    return build_pipe_staged_record(
        payload={
            "prompt": prompt,
            "reason": "question floor escalation",
            "model": model,
            "name_token": ESCALATION_NAME_TOKEN,
            "fresh": False,
            "pipe_depth": pipe_depth,
            "escalation": dict(escalation),
        },
        staged_id=staged_id,
    )


def _reuse_reserved_pipe(
    incident: Mapping[str, Any],
    questions: Sequence[Mapping[str, Any]],
    artifacts_dir: str,
) -> StagedBoundary | None:
    if incident.get("state") != "reserved":
        return None
    staged_id = _optional_text(incident.get("staged_identity"))
    concrete = _optional_text(incident.get("concrete"))
    to_rung = _optional_text(incident.get("to_rung"))
    if staged_id is None or concrete is None or to_rung is None:
        return None
    payload = incident.get("payload")
    stored_questions = questions
    if isinstance(payload, Mapping):
        raw = payload.get("questions_json")
        if isinstance(raw, list):
            stored_questions = [item for item in raw if isinstance(item, dict)]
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
        trigger=str(incident.get("trigger") or "question"),
        to_rung=to_rung,
        from_rung=_optional_text(incident.get("from_rung")),
        questions=stored_questions,
    )
    record = _pipe_record(
        prompt=prompt,
        model=concrete,
        pipe_depth=pipe_depth,
        escalation={
            "incident_id": incident.get("incident_id"),
            "trigger": incident.get("trigger") or "question",
            "from_rung": incident.get("from_rung"),
            "to_rung": to_rung,
            "provider_switched": bool(incident.get("provider_switched")),
            "predecessor": incident.get("predecessor"),
            "payload": {
                "questions": list(stored_questions),
                "asker_rank": dict(stored_rank)
                if stored_rank is not None
                else asker_rank_fields(artifacts_dir),
            },
        },
        staged_id=staged_id,
    )
    return StagedBoundary(
        record=record,
        message=_ESCALATION_STAGED_MESSAGE.format(to_rung=to_rung),
    )


def _forward_lineage_questions(
    *,
    artifacts_dir: str,
    questions: Sequence[Mapping[str, Any]],
    lineage: EscalationLineage,
    asker_rank: Mapping[str, Any],
    forward_category: str | None,
) -> StagedBoundary:
    category = forward_category or FORWARD_CATEGORY_DEFAULT
    return StagedBoundary(
        record=_questions_record(
            questions,
            artifacts_dir=artifacts_dir,
            asker_rank=asker_rank,
            forward_category=category,
        ),
        message=_QUESTIONS_STAGED_MESSAGE,
        forward_incident_id=lineage.incident_id,
        forward_category=category,
    )


def _fail_open_questions(
    questions: Sequence[Mapping[str, Any]],
    *,
    artifacts_dir: str,
    reason: str,
    asker_rank: Mapping[str, Any] | None = None,
    forward_category: str | None = None,
) -> StagedBoundary:
    unavailable = (
        reason
        if reason.startswith("escalation unavailable:")
        else f"escalation unavailable: {reason}"
    )
    return StagedBoundary(
        record=_questions_record(
            questions,
            artifacts_dir=artifacts_dir,
            asker_rank=asker_rank,
            escalation_unavailable=unavailable,
            forward_category=forward_category,
        ),
        message=_QUESTIONS_STAGED_MESSAGE,
    )


def _stage_question_with_session(
    *,
    artifacts_dir: str,
    questions: Sequence[Mapping[str, Any]],
    meta: Mapping[str, Any],
    session_id: str,
    facts: EscalationFacts,
    decision: Mapping[str, Any],
    asker_rank: Mapping[str, Any],
    forward_category: str | None,
) -> StagedBoundary:
    episode_key = episode_key_for(trigger="question", session_id=session_id)
    existing = incident_for_episode(episode_key)
    reused = (
        _reuse_reserved_pipe(existing, questions, artifacts_dir)
        if existing and decision.get("verdict") != "proceed"
        else None
    )
    if reused is not None:
        return reused

    verdict = decision.get("verdict")
    if verdict == "proceed":
        forward_incident_id = None
        if existing is not None and existing.get("state") == "reserved":
            forward_incident_id = _optional_text(existing.get("incident_id"))
        return StagedBoundary(
            record=_questions_record(
                questions,
                artifacts_dir=artifacts_dir,
                asker_rank=asker_rank,
                forward_category=forward_category,
            ),
            message=_QUESTIONS_STAGED_MESSAGE,
            forward_incident_id=forward_incident_id,
            forward_category=forward_category or FORWARD_CATEGORY_DEFAULT,
        )
    if verdict != "escalate":
        reason = _optional_text(decision.get("reason")) or "escalation unavailable"
        if existing is None:
            apply_incident_event(
                stamp_event(
                    {
                        "event": "fail_open",
                        "incident_id": str(uuid.uuid4()),
                        "trigger": "question",
                        "episode_key": episode_key,
                        "from_rung": decision.get("from_rung"),
                        "to_rung": decision.get("to_rung"),
                        "concrete": decision.get("concrete"),
                        "provider_switched": bool(decision.get("provider_switched")),
                        "policy_digest": decision.get("policy_digest"),
                        "predecessor": _predecessor(meta),
                        "payload": {
                            "questions_json": list(questions),
                            "asker_rank": dict(asker_rank),
                            "pipe_depth": facts.policy.get("pipe_depth", 0),
                        },
                        "reason": reason
                        if reason.startswith("escalation unavailable:")
                        else f"escalation unavailable: {reason}",
                    }
                )
            )
        return _fail_open_questions(
            questions,
            artifacts_dir=artifacts_dir,
            reason=reason,
            asker_rank=asker_rank,
            forward_category=forward_category,
        )

    to_rung = _optional_text(decision.get("to_rung")) or "@xlarge"
    concrete = _optional_text(decision.get("concrete"))
    if concrete is None:
        return _fail_open_questions(
            questions,
            artifacts_dir=artifacts_dir,
            reason="no floor candidate",
            asker_rank=asker_rank,
            forward_category=forward_category,
        )

    staged_id = str(uuid.uuid4())
    incident_id = str(uuid.uuid4())
    predecessor = _predecessor(meta)
    try:
        apply_incident_event(
            stamp_event(
                {
                    "event": "reserve",
                    "incident_id": incident_id,
                    "trigger": "question",
                    "episode_key": episode_key,
                    "from_rung": decision.get("from_rung"),
                    "to_rung": to_rung,
                    "concrete": concrete,
                    "provider_switched": bool(decision.get("provider_switched")),
                    "policy_digest": decision.get("policy_digest"),
                    "predecessor": predecessor,
                    "payload": {
                        "questions_json": list(questions),
                        "predecessor_artifacts_dir": artifacts_dir,
                        "asker_rank": dict(asker_rank),
                        "pipe_depth": facts.policy.get("pipe_depth", 0),
                    },
                    "staged_identity": staged_id,
                }
            )
        )
    except EpisodeAlreadyReserved as exc:
        reused = _reuse_reserved_pipe(exc.incident, questions, artifacts_dir)
        if reused is not None:
            return reused
        return _fail_open_questions(
            questions,
            artifacts_dir=artifacts_dir,
            reason="an escalation is already reserved for this session",
            forward_category=forward_category,
        )
    prompt = build_escalation_successor_prompt(
        trigger="question",
        to_rung=to_rung,
        from_rung=_optional_text(decision.get("from_rung")),
        questions=questions,
    )
    pipe_depth = facts.policy.get("pipe_depth")
    record = _pipe_record(
        prompt=prompt,
        model=concrete,
        pipe_depth=pipe_depth if type(pipe_depth) is int and pipe_depth >= 0 else 0,
        escalation={
            "incident_id": incident_id,
            "trigger": "question",
            "from_rung": decision.get("from_rung"),
            "to_rung": to_rung,
            "provider_switched": bool(decision.get("provider_switched")),
            "predecessor": predecessor,
            "payload": {
                "questions": list(questions),
                "asker_rank": dict(asker_rank),
            },
        },
        staged_id=staged_id,
    )
    return StagedBoundary(
        record=record,
        message=_ESCALATION_STAGED_MESSAGE.format(to_rung=to_rung),
    )


PLAN_TRIGGERS = ("tale_plan", "epic_plan")

_PLAN_ESCALATION_STAGED_MESSAGE = (
    "Staged escalation to {to_rung} (below {floor} floor). Finish with /sase_final."
)

_PLAN_TRIGGER_FLOOR_LABEL = {
    "tale_plan": "tale plan",
    "epic_plan": "epic plan",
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
    staged_id = _optional_text(incident.get("staged_identity"))
    concrete = _optional_text(incident.get("concrete"))
    to_rung = _optional_text(incident.get("to_rung"))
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
        from_rung=_optional_text(incident.get("from_rung")),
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
                forward_incident_id=_optional_text(existing.get("incident_id")),
                forward_category=forward_category or FORWARD_CATEGORY_DEFAULT,
            )
        return result
    if verdict != "escalate":
        reason = _optional_text(decision.get("reason")) or "escalation unavailable"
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
                        "predecessor": _predecessor(meta),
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

    to_rung = _optional_text(decision.get("to_rung")) or "@large"
    concrete = _optional_text(decision.get("concrete"))
    if concrete is None:
        return _fail_open_plan(
            artifacts_dir=artifacts_dir,
            reason="no floor candidate",
            asker_rank=asker_rank,
            forward_category=forward_category,
        )

    staged_id = str(uuid.uuid4())
    incident_id = str(uuid.uuid4())
    predecessor = _predecessor(meta)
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
            forward_category=forward_category,
        )
    prompt = build_escalation_successor_prompt(
        trigger=trigger,
        to_rung=to_rung,
        from_rung=_optional_text(decision.get("from_rung")),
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
    meta = _read_meta(artifacts_dir)
    lineage = read_escalation_lineage(artifacts_dir)
    session_id = _session_id(artifacts_dir, meta)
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


def stage_question_handoff(
    *,
    artifacts_dir: str,
    questions: Sequence[Mapping[str, Any]],
    forward_category: str | None = None,
) -> StagedBoundary:
    """Stage a questions or pipe record; reserve before writing an escalation pipe."""
    meta = _read_meta(artifacts_dir)
    lineage = read_escalation_lineage(artifacts_dir)
    session_id = _session_id(artifacts_dir, meta)
    used = session_incident_count(session_id) if session_id is not None else 0
    try:
        facts = gather_escalation_facts(artifacts_dir, incidents_used=used)
        decision = escalation_decision(facts.decision_request("question"))
        asker_rank = asker_rank_fields(
            artifacts_dir, "question", facts=facts, decision=decision
        )
    except Exception as exc:  # noqa: BLE001 - questions remain fail-open.
        asker_rank = asker_rank_fields(artifacts_dir, "question", incidents_used=used)
        return _fail_open_questions(
            questions,
            artifacts_dir=artifacts_dir,
            reason=str(exc),
            asker_rank=asker_rank,
            forward_category=forward_category,
        )
    if lineage is not None:
        return _forward_lineage_questions(
            artifacts_dir=artifacts_dir,
            questions=questions,
            lineage=lineage,
            asker_rank=asker_rank,
            forward_category=forward_category,
        )

    if session_id is None:
        return _fail_open_questions(
            questions,
            artifacts_dir=artifacts_dir,
            reason="no session identity",
            asker_rank=asker_rank,
        )

    try:
        return _stage_question_with_session(
            artifacts_dir=artifacts_dir,
            questions=questions,
            meta=meta,
            session_id=session_id,
            facts=facts,
            decision=decision,
            asker_rank=asker_rank,
            forward_category=forward_category,
        )
    except Exception as exc:  # noqa: BLE001 - fail-open rather than block the gate.
        return _fail_open_questions(
            questions,
            artifacts_dir=artifacts_dir,
            reason=str(exc),
            asker_rank=asker_rank,
            forward_category=forward_category,
        )


def forward_escalation_incident(
    incident_id: str | None,
    *,
    category: str | None = None,
) -> None:
    """Record forwarding after the corresponding human-facing handoff is durable."""
    if not incident_id:
        return
    incident = incident_by_id(incident_id)
    if incident is None or incident.get("state") not in {"reserved", "launched"}:
        return
    apply_incident_event(
        stamp_event(
            {
                "event": "forward",
                "incident_id": incident_id,
                "category": category or FORWARD_CATEGORY_DEFAULT,
            }
        ),
        current=incident,
    )


def maybe_resolve_escalation_incident(artifacts_dir: str) -> None:
    """Mark a launched incident resolved when the successor chain finishes."""
    staged = read_staged_handoff(artifacts_dir)
    if isinstance(staged, Mapping) and staged.get("kind") in {
        "questions",
        "plan",
        "pipe",
        "gate",
        "monitor",
    }:
        return
    lineage = read_escalation_lineage(artifacts_dir)
    if lineage is None:
        return
    incident = incident_by_id(lineage.incident_id)
    if (
        incident is None
        or incident.get("state") != "launched"
        or incident.get("trigger") == "strand"
    ):
        return
    apply_incident_event(
        stamp_event(
            {
                "event": "resolve",
                "incident_id": str(incident.get("incident_id") or ""),
            }
        ),
        current=incident,
    )


__all__ = [
    "ESCALATION_NAME_TOKEN",
    "FORWARD_CATEGORIES",
    "FORWARD_CATEGORY_DEFAULT",
    "PLAN_TRIGGERS",
    "PlanStagedDecision",
    "StagedBoundary",
    "maybe_resolve_escalation_incident",
    "forward_escalation_incident",
    "stage_plan_handoff",
    "stage_question_handoff",
]
