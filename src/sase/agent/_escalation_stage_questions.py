"""Question handoff escalation staging."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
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
from sase.agent.staged_handoff import (
    build_pipe_staged_record,
    build_questions_staged_record,
)
from sase.core.escalation_facade import escalation_decision
from sase.agent._escalation_stage_shared import (
    ESCALATION_NAME_TOKEN,
    FORWARD_CATEGORY_DEFAULT,
    StagedBoundary,
    asker_rank_fields,
    optional_text,
    predecessor_name,
    read_agent_meta,
    resolve_session_id,
)

_ESCALATION_STAGED_MESSAGE = (
    "Staged escalation to {to_rung} (below question floor). Finish with /sase_final."
)
_QUESTIONS_STAGED_MESSAGE = (
    "Staged questions handoff. Nothing starts until this turn ends; "
    "finish with `/sase_final`."
)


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
    staged_id = optional_text(incident.get("staged_identity"))
    concrete = optional_text(incident.get("concrete"))
    to_rung = optional_text(incident.get("to_rung"))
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
        from_rung=optional_text(incident.get("from_rung")),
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
            forward_incident_id = optional_text(existing.get("incident_id"))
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
        reason = optional_text(decision.get("reason")) or "escalation unavailable"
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
                        "predecessor": predecessor_name(meta),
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

    to_rung = optional_text(decision.get("to_rung")) or "@xlarge"
    concrete = optional_text(decision.get("concrete"))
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
    predecessor = predecessor_name(meta)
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
            asker_rank=asker_rank,
            forward_category=forward_category,
        )
    prompt = build_escalation_successor_prompt(
        trigger="question",
        to_rung=to_rung,
        from_rung=optional_text(decision.get("from_rung")),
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


def stage_question_handoff(
    *,
    artifacts_dir: str,
    questions: Sequence[Mapping[str, Any]],
    forward_category: str | None = None,
) -> StagedBoundary:
    """Stage a questions or pipe record; reserve before writing an escalation pipe."""
    meta = read_agent_meta(artifacts_dir)
    lineage = read_escalation_lineage(artifacts_dir)
    session_id = resolve_session_id(artifacts_dir, meta)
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
