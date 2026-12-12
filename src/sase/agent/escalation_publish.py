"""Exactly-once withheld-boundary publisher for failed escalation incidents."""

from __future__ import annotations

from collections.abc import Mapping
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, datetime
import json
import os
from pathlib import Path
from typing import Any
from collections.abc import Iterator
from uuid import NAMESPACE_URL, uuid5

from sase.agent.escalation_ledger import (
    boundary_gate_id,
    boundary_was_published,
    claim_boundary_publishing,
    fail_incident,
    mark_boundary_published,
    publishing_claim_for,
    update_publishing_claim,
)
from sase.agent.staged_handoff import StagedHandoffError
from sase.finalizers.owned_turn import SASE_FINALIZER_OWNED_TURN_ENV

_FALLBACK_FILENAME = "escalation_fallback.json"
_PLAN_TRIGGERS = frozenset({"tale_plan", "epic_plan"})
_QUESTION_TRIGGERS = frozenset({"question"})
_CREATOR_ENV_KEYS = (
    "SASE_AGENT_NAME",
    "SASE_ARTIFACTS_DIR",
    "SASE_AGENT",
    SASE_FINALIZER_OWNED_TURN_ENV,
)


@dataclass(frozen=True)
class PublishedBoundary:
    """Result of publishing one withheld escalation boundary."""

    kind: str
    gate_id: str
    gate_artifacts_dir: str | None = None
    archived_plan_path: str | None = None
    outcome: str | None = None
    created: bool = True


def read_escalation_fallback(
    artifacts_dir: str, staged_id: str
) -> dict[str, Any] | None:
    """Return a previously persisted fallback marker for *staged_id*."""
    path = Path(artifacts_dir) / _FALLBACK_FILENAME
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (FileNotFoundError, json.JSONDecodeError, OSError, UnicodeError):
        return None
    if not isinstance(raw, dict):
        return None
    if str(raw.get("staged_id") or "") != staged_id:
        return None
    return raw


def _write_escalation_fallback(
    artifacts_dir: str,
    *,
    staged_id: str,
    reason: str,
    questions: list[dict[str, Any]] | None = None,
    kind: str = "questions",
    plan_file: str | None = None,
    gate_artifacts_dir: str | None = None,
    incident_id: str | None = None,
    gate_id: str | None = None,
) -> None:
    """Record that an escalation pipe fell back to the original boundary."""
    payload: dict[str, Any] = {
        "staged_id": staged_id,
        "reason": reason,
        "kind": kind,
        "gate_artifacts_dir": gate_artifacts_dir,
    }
    if questions is not None:
        payload["questions"] = questions
    if plan_file is not None:
        payload["plan_file"] = plan_file
    if incident_id:
        payload["incident_id"] = incident_id
    if gate_id:
        payload["gate_id"] = gate_id
    path = Path(artifacts_dir) / _FALLBACK_FILENAME
    path.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")


def _archive_fallback_plan_draft(
    *,
    origin: str,
    draft_path: str,
    tier: str,
    bead_association: Mapping[str, Any],
    reason: str,
) -> Path:
    """Archive the carried draft at fallback time and return the archived path."""
    from sase.main.plan_propose_handler import (
        PlanArchiveError,
        archive_fallback_plan_draft as _archive,
    )

    association = {
        key: value
        for key, value in dict(bead_association).items()
        if isinstance(value, str)
    }
    try:
        return _archive(
            origin=origin,
            draft_path=draft_path,
            tier=tier,
            bead_association=association,
        )
    except PlanArchiveError as exc:
        raise StagedHandoffError(
            f"escalation failed: {reason}; fallback archive failed: {exc}"
        ) from exc


def publish_withheld_boundary(
    incident: Mapping[str, Any],
    *,
    headline: str,
    now: float,
    ctx: Any | None = None,
    state: Any | None = None,
    response: str | None = None,
    staged_id: str | None = None,
    approval_context: Mapping[str, Any] | None = None,
    origin_artifacts_dir: str | None = None,
) -> PublishedBoundary | None:
    """Publish the withheld question or plan gate exactly once.

    Returns ``None`` when a question or plan gate cannot be created yet
    (missing origin artifacts). Callers should retry without treating the
    boundary as published.
    """
    incident_id = str(incident.get("incident_id") or "").strip()
    if not incident_id:
        return None
    gate_id = boundary_gate_id(incident_id)
    existing_claim = publishing_claim_for(incident_id)
    if boundary_was_published(incident_id):
        return _result_from_claim(
            existing_claim,
            gate_id=gate_id,
            created=False,
        )
    if existing_claim is not None:
        stored_dir = existing_claim.get("gate_artifacts_dir")
        if isinstance(stored_dir, str) and stored_dir.strip():
            mark_boundary_published(incident_id)
            return _result_from_claim(existing_claim, gate_id=gate_id, created=False)

    kind = _boundary_kind(incident)
    if kind == "notification":
        return _publish_notification(
            incident,
            incident_id=incident_id,
            gate_id=gate_id,
            headline=headline,
            now=now,
        )
    origin = _resolve_origin_artifacts_dir(
        incident,
        origin_artifacts_dir=origin_artifacts_dir,
        ctx=ctx,
        state=state,
    )
    if origin is None:
        return None
    if kind == "plan":
        return _publish_plan_gate(
            incident,
            incident_id=incident_id,
            gate_id=gate_id,
            headline=headline,
            origin=origin,
            ctx=ctx,
            state=state,
            response=response,
            staged_id=staged_id,
            approval_context=approval_context,
            existing_claim=existing_claim,
        )
    return _publish_question_gate(
        incident,
        incident_id=incident_id,
        gate_id=gate_id,
        headline=headline,
        origin=origin,
        ctx=ctx,
        state=state,
        response=response,
        staged_id=staged_id,
        approval_context=approval_context,
        existing_claim=existing_claim,
    )


def _result_from_claim(
    claim: Mapping[str, Any] | None,
    *,
    gate_id: str,
    created: bool,
    outcome: str | None = None,
) -> PublishedBoundary:
    kind = "notification"
    archived: str | None = None
    gate_dir: str | None = None
    if isinstance(claim, Mapping):
        stored_kind = claim.get("kind")
        if isinstance(stored_kind, str) and stored_kind.strip():
            kind = stored_kind.strip()
        stored_gate = claim.get("gate_id")
        if isinstance(stored_gate, str) and stored_gate.strip():
            gate_id = stored_gate.strip()
        stored_archived = claim.get("archived_plan_path")
        if isinstance(stored_archived, str) and stored_archived.strip():
            archived = stored_archived.strip()
        stored_dir = claim.get("gate_artifacts_dir")
        if isinstance(stored_dir, str) and stored_dir.strip():
            gate_dir = stored_dir.strip()
    return PublishedBoundary(
        kind=kind,
        gate_id=gate_id,
        gate_artifacts_dir=gate_dir,
        archived_plan_path=archived,
        outcome=outcome,
        created=created,
    )


def _boundary_kind(incident: Mapping[str, Any]) -> str:
    trigger = str(incident.get("trigger") or "").strip()
    if trigger == "strand":
        return "notification"
    questions = _questions_from_incident(incident)
    draft = _plan_draft_from_incident(incident)
    if trigger in _PLAN_TRIGGERS or (trigger == "voluntary" and draft is not None):
        return "plan"
    if trigger in _QUESTION_TRIGGERS or (trigger == "voluntary" and questions):
        return "question"
    if trigger == "voluntary" and not questions and draft is None:
        return "notification"
    if questions:
        return "question"
    if draft is not None:
        return "plan"
    if trigger in _QUESTION_TRIGGERS:
        return "question"
    if trigger in _PLAN_TRIGGERS:
        return "plan"
    return "notification"


def _questions_from_incident(incident: Mapping[str, Any]) -> list[dict[str, Any]]:
    payload = incident.get("payload")
    if not isinstance(payload, Mapping):
        return []
    raw = payload.get("questions_json")
    if raw is None:
        raw = payload.get("questions")
    return _coerce_questions(raw)


def _coerce_questions(raw: object) -> list[dict[str, Any]]:
    if isinstance(raw, list):
        return [item for item in raw if isinstance(item, dict)]
    if isinstance(raw, str) and raw.strip():
        try:
            parsed = json.loads(raw)
        except json.JSONDecodeError:
            return []
        if isinstance(parsed, list):
            return [item for item in parsed if isinstance(item, dict)]
    return []


def _plan_draft_from_incident(incident: Mapping[str, Any]) -> dict[str, Any] | None:
    payload = incident.get("payload")
    if not isinstance(payload, Mapping):
        return None
    draft = payload.get("plan_draft")
    if isinstance(draft, Mapping):
        draft_path = draft.get("draft_path")
        tier = draft.get("tier")
        if (
            isinstance(draft_path, str)
            and draft_path.strip()
            and tier in {"tale", "epic"}
        ):
            association = draft.get("bead_association")
            rank = draft.get("asker_rank")
            if not isinstance(rank, dict):
                rank = payload.get("asker_rank")
            return {
                "draft_path": draft_path.strip(),
                "tier": tier,
                "bead_association": dict(association)
                if isinstance(association, Mapping)
                else {},
                "asker_rank": rank if isinstance(rank, dict) else None,
            }
    path = payload.get("plan_path")
    tier = payload.get("plan_tier")
    if (
        isinstance(path, str)
        and path.strip()
        and isinstance(tier, str)
        and tier.strip()
    ):
        mapped = "epic" if tier.strip() in {"epic", "epic_plan"} else "tale"
        rank = payload.get("asker_rank")
        return {
            "draft_path": path.strip(),
            "tier": mapped,
            "bead_association": {},
            "asker_rank": rank if isinstance(rank, dict) else None,
        }
    return None


def _asker_rank(incident: Mapping[str, Any]) -> dict[str, Any] | None:
    payload = incident.get("payload")
    if not isinstance(payload, Mapping):
        return None
    rank = payload.get("asker_rank")
    if isinstance(rank, dict):
        return rank
    draft = payload.get("plan_draft")
    if isinstance(draft, Mapping):
        nested = draft.get("asker_rank")
        if isinstance(nested, dict):
            return nested
    return None


def _resolve_origin_artifacts_dir(
    incident: Mapping[str, Any],
    *,
    origin_artifacts_dir: str | None,
    ctx: Any | None,
    state: Any | None,
) -> str | None:
    candidates: list[object] = []
    if origin_artifacts_dir:
        candidates.append(origin_artifacts_dir)
    if state is not None:
        candidates.append(getattr(state, "current_artifacts_dir", None))
    if ctx is not None:
        candidates.append(getattr(ctx, "artifacts_dir", None))
    payload = incident.get("payload")
    if isinstance(payload, Mapping):
        candidates.append(payload.get("predecessor_artifacts_dir"))
        candidates.append(payload.get("last_turn_artifact_dir"))
    for candidate in candidates:
        if (
            isinstance(candidate, str)
            and candidate.strip()
            and Path(candidate).is_dir()
        ):
            return candidate.strip()
    predecessor = incident.get("predecessor")
    if isinstance(predecessor, str) and predecessor.strip():
        try:
            from sase.agent.names import find_named_agent

            found = find_named_agent(predecessor.strip(), include_dead=True)
        except Exception:  # noqa: BLE001 - lookup is best-effort for origin.
            found = None
        path = getattr(found, "artifacts_dir", None) if found is not None else None
        if isinstance(path, str) and path.strip() and Path(path).is_dir():
            return path.strip()
    return None


def _publish_notification(
    incident: Mapping[str, Any],
    *,
    incident_id: str,
    gate_id: str,
    headline: str,
    now: float,
) -> PublishedBoundary:
    trigger = str(incident.get("trigger") or "").strip()
    if trigger == "voluntary":
        fail_incident(incident_id, headline)
    claim = claim_boundary_publishing(incident_id, kind="notification")
    _write_boundary_notification(
        incident,
        incident_id=incident_id,
        headline=headline,
        now=now,
    )
    mark_boundary_published(incident_id)
    stored_id = gate_id
    if isinstance(claim, Mapping):
        stored = claim.get("gate_id")
        if isinstance(stored, str) and stored.strip():
            stored_id = stored.strip()
    return PublishedBoundary(
        kind="notification",
        gate_id=stored_id,
        created=True,
    )


def _write_boundary_notification(
    incident: Mapping[str, Any],
    *,
    incident_id: str,
    headline: str,
    now: float,
) -> None:
    from sase.notifications.models import Notification, normalize_notification_tags
    from sase.notifications.store import reconcile_notification_rows

    payload = incident.get("payload")
    payload = payload if isinstance(payload, Mapping) else {}
    notes = [
        f"Escalation boundary for incident {incident_id}",
        headline,
    ]
    project = payload.get("project")
    bead_id = payload.get("bead_id")
    if isinstance(project, str) and isinstance(bead_id, str):
        notes.append(f"Stranded work: {project}:{bead_id}")
    if incident.get("to_rung"):
        notes.append(f"Requested floor: {incident['to_rung']}")
    reason = payload.get("reason")
    if isinstance(reason, str) and reason.strip():
        notes.append(f"Voluntary reason: {reason.strip()}")
    files: list[str] = []
    for key in ("last_turn_artifact_dir", "predecessor_artifacts_dir"):
        artifact_dir = payload.get(key)
        if isinstance(artifact_dir, str) and artifact_dir:
            files.append(artifact_dir)
            break
    state = str(incident.get("state") or "")
    key = f"escalation:boundary:{incident_id}"
    notification = Notification(
        id=str(uuid5(NAMESPACE_URL, f"sase:{key}")),
        timestamp=datetime.fromtimestamp(now, tz=UTC).isoformat(timespec="seconds"),
        sender="escalation_chop",
        icon="!",
        color="#D14343",
        notes=notes,
        files=files,
        tags=normalize_notification_tags(["escalation", "boundary", state or "failed"]),
        action_data={"incident_id": incident_id},
        dedup_key=key,
    )
    reconcile_notification_rows([notification], refresh_files=True)


def _publish_question_gate(
    incident: Mapping[str, Any],
    *,
    incident_id: str,
    gate_id: str,
    headline: str,
    origin: str,
    ctx: Any | None,
    state: Any | None,
    response: str | None,
    staged_id: str | None,
    approval_context: Mapping[str, Any] | None,
    existing_claim: Mapping[str, Any] | None,
) -> PublishedBoundary | None:
    questions = _questions_from_incident(incident)
    if not questions:
        raise RuntimeError("withheld boundary is missing from the incident")
    claim = existing_claim or claim_boundary_publishing(incident_id, kind="question")
    stored_gate = gate_id
    if isinstance(claim, Mapping):
        stored = claim.get("gate_id")
        if isinstance(stored, str) and stored.strip():
            stored_gate = stored.strip()
    _maybe_write_fallback_intent(
        origin,
        incident=incident,
        incident_id=incident_id,
        gate_id=stored_gate,
        headline=headline,
        staged_id=staged_id,
        kind="questions",
        questions=questions,
    )
    runner_ctx, runner_state = _runner_for_origin(origin, ctx=ctx, state=state)
    q_data: dict[str, Any] = {
        "questions": questions,
        "escalation_unavailable": headline,
    }
    rank = _asker_rank(incident)
    if rank is not None:
        q_data["asker_rank"] = rank
    from sase.axe.run_agent_exec_questions import handle_staged_questions_marker

    with _impersonate_creator(origin, runner_ctx.agent_name):
        outcome = handle_staged_questions_marker(
            q_data,
            runner_ctx,
            runner_state,
            provider_response=response or "",
            staged_id=staged_id,
            approval_context=approval_context,
            session_id=stored_gate,
        )
    gate_dir = getattr(runner_state, "question_gate_artifacts_dir", None)
    gate_dir = gate_dir if isinstance(gate_dir, str) and gate_dir.strip() else None
    update_publishing_claim(
        incident_id,
        gate_artifacts_dir=gate_dir,
    )
    mark_boundary_published(incident_id)
    _maybe_write_fallback_intent(
        origin,
        incident=incident,
        incident_id=incident_id,
        gate_id=stored_gate,
        headline=headline,
        staged_id=staged_id,
        kind="questions",
        questions=questions,
        gate_artifacts_dir=gate_dir,
    )
    return PublishedBoundary(
        kind="question",
        gate_id=stored_gate,
        gate_artifacts_dir=gate_dir,
        outcome=outcome if isinstance(outcome, str) else None,
        created=True,
    )


def _publish_plan_gate(
    incident: Mapping[str, Any],
    *,
    incident_id: str,
    gate_id: str,
    headline: str,
    origin: str,
    ctx: Any | None,
    state: Any | None,
    response: str | None,
    staged_id: str | None,
    approval_context: Mapping[str, Any] | None,
    existing_claim: Mapping[str, Any] | None,
) -> PublishedBoundary | None:
    draft = _plan_draft_from_incident(incident)
    claim = existing_claim or claim_boundary_publishing(incident_id, kind="plan")
    archived = _archived_plan_path(claim) or _fallback_archived_plan_path(
        origin, incident=incident, staged_id=staged_id
    )
    if archived is None:
        if draft is None:
            raise RuntimeError("withheld boundary is missing from the incident")
        archived_path = _archive_fallback_plan_draft(
            origin=origin,
            draft_path=str(draft["draft_path"]),
            tier=str(draft["tier"]),
            bead_association=draft["bead_association"]
            if isinstance(draft.get("bead_association"), Mapping)
            else {},
            reason=headline,
        )
        archived = str(archived_path)
    if archived:
        updated = update_publishing_claim(incident_id, archived_plan_path=archived)
        if updated is not None:
            claim = updated
    stored_gate = gate_id
    if isinstance(claim, Mapping):
        stored = claim.get("gate_id")
        if isinstance(stored, str) and stored.strip():
            stored_gate = stored.strip()
    _maybe_write_fallback_intent(
        origin,
        incident=incident,
        incident_id=incident_id,
        gate_id=stored_gate,
        headline=headline,
        staged_id=staged_id,
        kind="plan",
        plan_file=archived,
    )
    runner_ctx, runner_state = _runner_for_origin(origin, ctx=ctx, state=state)
    plan_data: dict[str, Any] = {
        "plan_file": archived,
        "escalation_unavailable": headline,
    }
    if draft is not None:
        plan_data["original_file"] = str(draft["draft_path"])
        rank = draft.get("asker_rank")
        if isinstance(rank, dict):
            plan_data["asker_rank"] = rank
    else:
        rank = _asker_rank(incident)
        if rank is not None:
            plan_data["asker_rank"] = rank
    from sase.axe.run_agent_exec_plan import handle_staged_plan_marker

    with _impersonate_creator(origin, runner_ctx.agent_name):
        outcome = handle_staged_plan_marker(
            plan_data,
            runner_ctx,
            runner_state,
            planner_response=response or "",
            staged_id=staged_id,
            approval_context=approval_context,
            session_id=stored_gate,
        )
    gate_dir = getattr(runner_state, "plan_gate_artifacts_dir", None)
    gate_dir = gate_dir if isinstance(gate_dir, str) and gate_dir.strip() else None
    update_publishing_claim(
        incident_id,
        archived_plan_path=archived,
        gate_artifacts_dir=gate_dir,
    )
    mark_boundary_published(incident_id)
    _maybe_write_fallback_intent(
        origin,
        incident=incident,
        incident_id=incident_id,
        gate_id=stored_gate,
        headline=headline,
        staged_id=staged_id,
        kind="plan",
        plan_file=archived,
        gate_artifacts_dir=gate_dir,
    )
    return PublishedBoundary(
        kind="plan",
        gate_id=stored_gate,
        gate_artifacts_dir=gate_dir,
        archived_plan_path=archived,
        outcome=outcome if isinstance(outcome, str) else None,
        created=True,
    )


def _archived_plan_path(claim: Mapping[str, Any] | None) -> str | None:
    if not isinstance(claim, Mapping):
        return None
    archived = claim.get("archived_plan_path")
    if isinstance(archived, str) and archived.strip() and Path(archived).is_file():
        return archived.strip()
    return None


def _fallback_archived_plan_path(
    origin: str,
    *,
    incident: Mapping[str, Any],
    staged_id: str | None,
) -> str | None:
    marker_id = staged_id or str(incident.get("staged_identity") or "")
    if not marker_id:
        return None
    marker = read_escalation_fallback(origin, marker_id)
    if marker is None:
        return None
    plan_file = marker.get("plan_file")
    if isinstance(plan_file, str) and plan_file.strip() and Path(plan_file).is_file():
        return plan_file.strip()
    return None


def _maybe_write_fallback_intent(
    origin: str,
    *,
    incident: Mapping[str, Any],
    incident_id: str,
    gate_id: str,
    headline: str,
    staged_id: str | None,
    kind: str,
    questions: list[dict[str, Any]] | None = None,
    plan_file: str | None = None,
    gate_artifacts_dir: str | None = None,
) -> None:
    marker_id = staged_id or str(incident.get("staged_identity") or "")
    if not marker_id:
        return
    _write_escalation_fallback(
        origin,
        staged_id=marker_id,
        reason=headline,
        kind=kind,
        questions=questions,
        plan_file=plan_file,
        gate_artifacts_dir=gate_artifacts_dir,
        incident_id=incident_id,
        gate_id=gate_id,
    )


def _runner_for_origin(
    origin: str,
    *,
    ctx: Any | None,
    state: Any | None,
) -> tuple[Any, Any]:
    runner_ctx = ctx if ctx is not None else _exec_ctx_for_origin(origin)
    runner_state = state if state is not None else _loop_state_for_origin(origin)
    return runner_ctx, runner_state


def _read_meta(artifacts_dir: str) -> dict[str, Any]:
    try:
        raw = json.loads(
            (Path(artifacts_dir) / "agent_meta.json").read_text(encoding="utf-8")
        )
    except (FileNotFoundError, json.JSONDecodeError, OSError, UnicodeError):
        return {}
    return dict(raw) if isinstance(raw, dict) else {}


def _exec_ctx_for_origin(artifacts_dir: str) -> Any:
    from sase.axe.run_agent_exec_types import AgentExecContext
    from sase.turns.settlement import project_name_from_artifacts_dir
    from sase.workflows.utils import get_project_file_path

    meta = _read_meta(artifacts_dir)
    project_name = project_name_from_artifacts_dir(artifacts_dir) or "unknown"
    timestamp = Path(artifacts_dir).name
    name = meta.get("name")
    agent_name = name.strip() if isinstance(name, str) and name.strip() else None
    cl_name = meta.get("cl_name")
    if not isinstance(cl_name, str) or not cl_name.strip():
        cl_name = agent_name or "unknown"
    workspace_num = meta.get("workspace_num")
    if type(workspace_num) is not int:
        workspace_num = 0
    workspace_dir = meta.get("workspace_dir")
    if not isinstance(workspace_dir, str) or not workspace_dir:
        workspace_dir = artifacts_dir
    model = meta.get("model")
    provider = meta.get("llm_provider")
    vcs_provider = meta.get("vcs_provider")
    return AgentExecContext(
        cl_name=cl_name,
        project_file=get_project_file_path(project_name),
        workspace_dir=workspace_dir,
        output_path=str(Path(artifacts_dir) / "output.log"),
        workspace_num=workspace_num,
        timestamp=timestamp,
        update_target="",
        project_name=project_name,
        is_home_mode=False,
        artifacts_dir=artifacts_dir,
        artifacts_timestamp=timestamp,
        vcs_tag=None,
        agent_name=agent_name,
        agent_model=model if isinstance(model, str) else None,
        agent_llm_provider=provider if isinstance(provider, str) else None,
        agent_vcs_provider=vcs_provider if isinstance(vcs_provider, str) else None,
        agent_hidden=bool(meta.get("hidden")),
        agent_meta=dict(meta),
        local_macros={},
    )


def _loop_state_for_origin(artifacts_dir: str) -> Any:
    from sase.axe.run_agent_exec_types import LoopState

    return LoopState(
        current_prompt="",
        current_role_suffix="",
        current_artifacts_dir=artifacts_dir,
        loop_outcome="completed",
        sdd_spec_path=None,
        original_prompt="",
    )


@contextmanager
def _impersonate_creator(artifacts_dir: str, agent_name: str | None) -> Iterator[None]:
    previous = {key: os.environ.get(key) for key in _CREATOR_ENV_KEYS}
    os.environ["SASE_ARTIFACTS_DIR"] = artifacts_dir
    if agent_name:
        os.environ["SASE_AGENT_NAME"] = agent_name
    os.environ["SASE_AGENT"] = "1"
    os.environ.pop(SASE_FINALIZER_OWNED_TURN_ENV, None)
    try:
        yield
    finally:
        for key, value in previous.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value


__all__ = [
    "PublishedBoundary",
    "publish_withheld_boundary",
    "read_escalation_fallback",
]
