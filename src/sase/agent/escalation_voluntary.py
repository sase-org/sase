"""Voluntary escalation to the top rung through the shared floor policy."""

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
    incident_for_episode,
    session_incident_count,
    stamp_event,
)
from sase.agent.escalation_prompt import build_escalation_successor_prompt
from sase.agent.escalation_stage import ESCALATION_NAME_TOKEN, asker_rank_fields
from sase.agent.staged_handoff import build_pipe_staged_record
from sase.core.escalation_facade import (
    EscalationDecisionRequest,
    escalation_decision,
)
from sase.plan_chain import agent_session_value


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


_VOLUNTARY_ESCALATION_STAGED_MESSAGE = (
    "Staged escalation to {to_rung} (voluntary). Finish with /sase_final."
)


@dataclass(frozen=True, slots=True)
class VoluntaryStagedDecision:
    """A voluntary escalation pipe, a top-rung refusal, or a fail-open error."""

    record: dict[str, Any] | None
    message: str
    outcome: str
    reason: str | None = None


def _voluntary_pipe_record(
    *,
    prompt: str,
    model: str,
    reason: str,
    pipe_depth: int,
    escalation: Mapping[str, Any],
    staged_id: str,
) -> dict[str, Any]:
    return build_pipe_staged_record(
        payload={
            "prompt": prompt,
            "reason": reason,
            "model": model,
            "name_token": ESCALATION_NAME_TOKEN,
            "fresh": False,
            "pipe_depth": pipe_depth,
            "escalation": dict(escalation),
        },
        staged_id=staged_id,
    )


def _voluntary_prompt(
    *,
    reason: str,
    to_rung: str,
    from_rung: str | None,
    questions: Sequence[Mapping[str, Any]] | None = None,
    plan: Mapping[str, Any] | None = None,
) -> str:
    if plan is not None:
        base = build_escalation_successor_prompt(
            trigger="voluntary",
            to_rung=to_rung,
            from_rung=from_rung,
            plan=plan,
        )
    elif questions:
        base = build_escalation_successor_prompt(
            trigger="voluntary",
            to_rung=to_rung,
            from_rung=from_rung,
            questions=questions,
        )
    else:
        base = build_escalation_successor_prompt(
            trigger="voluntary",
            to_rung=to_rung,
            from_rung=from_rung,
            extra_payload={"reason": reason},
        )
    return f"Voluntary escalation reason: {reason}\n\n{base}"


def _voluntary_payload(
    *,
    reason: str,
    questions: Sequence[Mapping[str, Any]] | None,
    plan_draft: Mapping[str, Any] | None,
    artifacts_dir: str,
    asker_rank: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "reason": reason,
        "asker_rank": dict(asker_rank)
        if asker_rank is not None
        else asker_rank_fields(artifacts_dir, "voluntary"),
    }
    if questions:
        payload["questions"] = list(questions)
    if plan_draft is not None:
        payload["plan_draft"] = dict(plan_draft)
    return payload


def _reuse_reserved_voluntary_pipe(
    incident: Mapping[str, Any],
    *,
    artifacts_dir: str,
    reason: str,
) -> VoluntaryStagedDecision | None:
    if incident.get("state") != "reserved":
        return None
    staged_id = _optional_text(incident.get("staged_identity"))
    concrete = _optional_text(incident.get("concrete"))
    to_rung = _optional_text(incident.get("to_rung"))
    if staged_id is None or concrete is None or to_rung is None:
        return None
    stored_reason = reason
    stored_questions: list[Mapping[str, Any]] | None = None
    stored_plan: dict[str, Any] | None = None
    stored_rank: Mapping[str, Any] | None = None
    stored_pipe_depth = 0
    payload = incident.get("payload")
    if isinstance(payload, Mapping):
        raw_reason = payload.get("reason")
        if isinstance(raw_reason, str) and raw_reason.strip():
            stored_reason = raw_reason
        raw_questions = payload.get("questions")
        if isinstance(raw_questions, list) and raw_questions:
            stored_questions = [
                item for item in raw_questions if isinstance(item, dict)
            ]
        raw_plan = payload.get("plan_draft")
        if isinstance(raw_plan, Mapping) and raw_plan:
            stored_plan = dict(raw_plan)
        raw_rank = payload.get("asker_rank")
        if isinstance(raw_rank, Mapping):
            stored_rank = raw_rank
        raw_pipe_depth = payload.get("pipe_depth")
        if type(raw_pipe_depth) is int and raw_pipe_depth >= 0:
            stored_pipe_depth = raw_pipe_depth
    prompt = _voluntary_prompt(
        reason=stored_reason,
        to_rung=to_rung,
        from_rung=_optional_text(incident.get("from_rung")),
        questions=stored_questions,
        plan=stored_plan,
    )
    record = _voluntary_pipe_record(
        prompt=prompt,
        model=concrete,
        reason=stored_reason,
        pipe_depth=stored_pipe_depth,
        escalation={
            "incident_id": incident.get("incident_id"),
            "trigger": "voluntary",
            "from_rung": incident.get("from_rung"),
            "to_rung": to_rung,
            "provider_switched": bool(incident.get("provider_switched")),
            "predecessor": incident.get("predecessor"),
            "payload": _voluntary_payload(
                reason=stored_reason,
                questions=stored_questions,
                plan_draft=stored_plan,
                artifacts_dir=artifacts_dir,
                asker_rank=stored_rank,
            ),
        },
        staged_id=staged_id,
    )
    return VoluntaryStagedDecision(
        record=record,
        message=_VOLUNTARY_ESCALATION_STAGED_MESSAGE.format(to_rung=to_rung),
        outcome="escalate",
    )


def _voluntary_request(facts: EscalationFacts) -> EscalationDecisionRequest:
    """Build a voluntary decision request that bypasses the pinned exemption."""
    request = facts.decision_request("voluntary")
    policy = dict(request.get("policy") or {})
    policy["pinned"] = False
    request["policy"] = policy
    return request


def _stage_voluntary_with_session(
    *,
    artifacts_dir: str,
    reason: str,
    questions: Sequence[Mapping[str, Any]] | None,
    plan_draft: Mapping[str, Any] | None,
    meta: Mapping[str, Any],
    session_id: str,
) -> VoluntaryStagedDecision:
    episode_key = episode_key_for(trigger="voluntary", session_id=session_id)
    existing = incident_for_episode(episode_key)
    if existing is not None:
        reused = _reuse_reserved_voluntary_pipe(
            existing, artifacts_dir=artifacts_dir, reason=reason
        )
        if reused is not None:
            return reused

    facts: EscalationFacts = gather_escalation_facts(
        artifacts_dir, incidents_used=session_incident_count(session_id)
    )
    decision = escalation_decision(_voluntary_request(facts))
    asker_rank = asker_rank_fields(
        artifacts_dir,
        "voluntary",
        facts=facts,
        decision=decision,
    )
    verdict = decision.get("verdict")
    if verdict == "escalate":
        to_rung = _optional_text(decision.get("to_rung"))
        concrete = _optional_text(decision.get("concrete"))
        ladder = facts.policy.get("ladder")
        top = (
            ladder[-1] if isinstance(ladder, list) and ladder else to_rung or "@xlarge"
        )
        if to_rung is None:
            to_rung = top
        if concrete is None:
            fail_reason = "no floor candidate"
            if existing is None:
                apply_incident_event(
                    stamp_event(
                        {
                            "event": "fail_open",
                            "incident_id": str(uuid.uuid4()),
                            "trigger": "voluntary",
                            "episode_key": episode_key,
                            "from_rung": decision.get("from_rung"),
                            "to_rung": to_rung,
                            "concrete": None,
                            "provider_switched": bool(
                                decision.get("provider_switched")
                            ),
                            "policy_digest": decision.get("policy_digest"),
                            "predecessor": _predecessor(meta),
                            "payload": {
                                "reason": reason,
                                "asker_rank": asker_rank,
                                "pipe_depth": facts.policy.get("pipe_depth", 0),
                                **({"questions": list(questions)} if questions else {}),
                                **(
                                    {"plan_draft": dict(plan_draft)}
                                    if plan_draft is not None
                                    else {}
                                ),
                            },
                            "reason": f"escalation unavailable: {fail_reason}",
                        }
                    )
                )
            return VoluntaryStagedDecision(
                record=None,
                message=f"escalation unavailable: {fail_reason}",
                outcome="fail_open",
                reason=fail_reason,
            )
        staged_id = str(uuid.uuid4())
        incident_id = str(uuid.uuid4())
        predecessor = _predecessor(meta)
        stored_payload: dict[str, Any] = {
            "reason": reason,
            "asker_rank": asker_rank,
            "pipe_depth": facts.policy.get("pipe_depth", 0),
        }
        if questions:
            stored_payload["questions"] = list(questions)
        if plan_draft is not None:
            stored_payload["plan_draft"] = dict(plan_draft)
        try:
            apply_incident_event(
                stamp_event(
                    {
                        "event": "reserve",
                        "incident_id": incident_id,
                        "trigger": "voluntary",
                        "episode_key": episode_key,
                        "from_rung": decision.get("from_rung"),
                        "to_rung": to_rung,
                        "concrete": concrete,
                        "provider_switched": bool(decision.get("provider_switched")),
                        "policy_digest": decision.get("policy_digest"),
                        "predecessor": predecessor,
                        "payload": stored_payload,
                        "staged_identity": staged_id,
                    }
                )
            )
        except EpisodeAlreadyReserved as exc:
            reused = _reuse_reserved_voluntary_pipe(
                exc.incident, artifacts_dir=artifacts_dir, reason=reason
            )
            if reused is not None:
                return reused
            return VoluntaryStagedDecision(
                record=None,
                message="escalation episode is already in progress",
                outcome="refuse",
                reason="already reserved",
            )
        prompt = _voluntary_prompt(
            reason=reason,
            to_rung=to_rung,
            from_rung=_optional_text(decision.get("from_rung")),
            questions=questions,
            plan=plan_draft,
        )
        pipe_depth = facts.policy.get("pipe_depth")
        record = _voluntary_pipe_record(
            prompt=prompt,
            model=concrete,
            reason=reason,
            pipe_depth=pipe_depth if type(pipe_depth) is int and pipe_depth >= 0 else 0,
            escalation={
                "incident_id": incident_id,
                "trigger": "voluntary",
                "from_rung": decision.get("from_rung"),
                "to_rung": to_rung,
                "provider_switched": bool(decision.get("provider_switched")),
                "predecessor": predecessor,
                "payload": _voluntary_payload(
                    reason=reason,
                    questions=questions,
                    plan_draft=plan_draft,
                    artifacts_dir=artifacts_dir,
                    asker_rank=asker_rank,
                ),
            },
            staged_id=staged_id,
        )
        return VoluntaryStagedDecision(
            record=record,
            message=_VOLUNTARY_ESCALATION_STAGED_MESSAGE.format(to_rung=to_rung),
            outcome="escalate",
        )
    if verdict == "proceed":
        from_rung = _optional_text(decision.get("from_rung")) or "unknown"
        return VoluntaryStagedDecision(
            record=None,
            message=(
                f"Already at or above the top rung ({from_rung}); ask with "
                "`/sase_questions` instead of escalating."
            ),
            outcome="refuse",
            reason=_optional_text(decision.get("reason")),
        )
    fail_reason = _optional_text(decision.get("reason")) or "escalation unavailable"
    if existing is None:
        apply_incident_event(
            stamp_event(
                {
                    "event": "fail_open",
                    "incident_id": str(uuid.uuid4()),
                    "trigger": "voluntary",
                    "episode_key": episode_key,
                    "from_rung": decision.get("from_rung"),
                    "to_rung": decision.get("to_rung"),
                    "concrete": decision.get("concrete"),
                    "provider_switched": bool(decision.get("provider_switched")),
                    "policy_digest": decision.get("policy_digest"),
                    "predecessor": _predecessor(meta),
                    "payload": {
                        "reason": reason,
                        "asker_rank": asker_rank,
                        "pipe_depth": facts.policy.get("pipe_depth", 0),
                        **({"questions": list(questions)} if questions else {}),
                        **(
                            {"plan_draft": dict(plan_draft)}
                            if plan_draft is not None
                            else {}
                        ),
                    },
                    "reason": fail_reason
                    if fail_reason.startswith("escalation unavailable:")
                    else f"escalation unavailable: {fail_reason}",
                }
            )
        )
    return VoluntaryStagedDecision(
        record=None,
        message=fail_reason
        if fail_reason.startswith("escalation unavailable:")
        else f"escalation unavailable: {fail_reason}",
        outcome="fail_open",
        reason=fail_reason,
    )


def stage_voluntary_handoff(
    *,
    artifacts_dir: str,
    reason: str,
    questions: Sequence[Mapping[str, Any]] | None = None,
    plan_draft: Mapping[str, Any] | None = None,
) -> VoluntaryStagedDecision:
    """Stage a voluntary escalation pipe, a top-rung refusal, or a fail-open."""
    clean = reason.strip() if isinstance(reason, str) else ""
    if not clean:
        return VoluntaryStagedDecision(
            record=None,
            message="Error: a non-empty --reason is required",
            outcome="fail_open",
            reason="missing reason",
        )
    meta = _read_meta(artifacts_dir)
    session_id = _session_id(artifacts_dir, meta)
    if session_id is None:
        return VoluntaryStagedDecision(
            record=None,
            message="escalation unavailable: no session identity",
            outcome="fail_open",
            reason="no session identity",
        )
    try:
        return _stage_voluntary_with_session(
            artifacts_dir=artifacts_dir,
            reason=clean,
            questions=questions,
            plan_draft=plan_draft,
            meta=meta,
            session_id=session_id,
        )
    except Exception as exc:  # noqa: BLE001 - voluntary escalation fails closed.
        return VoluntaryStagedDecision(
            record=None,
            message=f"escalation unavailable: {exc}",
            outcome="fail_open",
            reason=str(exc),
        )


__all__ = [
    "VoluntaryStagedDecision",
    "stage_voluntary_handoff",
]
