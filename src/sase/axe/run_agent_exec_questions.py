"""Questions marker handling for the agent execution loop."""

from __future__ import annotations

import json
import os
import uuid
from collections.abc import Mapping
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any

from sase.axe.run_agent_exec_names import exec_turn_name
from sase.axe.run_agent_exec_plan import record_workflow_metadata
from sase.axe.run_agent_exec_plan_artifacts import store_followup_prompt_artifact
from sase.axe.run_agent_helpers import (
    assemble_question_followup_prompt,
    create_followup_artifacts,
    finalize_handoff_artifacts_as_completed,
    merge_qa_for_prompt,
    promote_to_workflow,
    update_meta_field,
    update_meta_suffix,
    update_step_marker_chat_path,
)
from sase.axe.run_agent_successor import SuccessorRequest, continue_as_successor
from sase.axe.runner_lifecycle_phase import mark_lifecycle_phase
from sase.plan_chain import (
    AGENT_SESSION_SEPARATOR,
    agent_session_base,
    agent_session_role_for_suffix,
    agent_session_suffix_token,
    agent_session_role_value,
    agent_session_value,
    canonical_plan_chain_suffix,
)

if TYPE_CHECKING:
    from sase.gate_turn.transaction import GatePublisher
    from sase.axe.run_agent_exec import AgentExecContext, LoopState

_store_followup_prompt_artifact = store_followup_prompt_artifact


def _interrupted_phase_meta(
    artifacts_dir: str,
    fallback_meta: dict[str, Any],
) -> dict[str, Any]:
    """Return the interrupted phase's ``agent_meta.json`` as follow-up base meta.

    A code-phase question continuation must inherit the concrete worker
    provider/model ``handle_accepted_plan`` recorded for the interrupted phase,
    not the planner metadata carried in ``ctx.agent_meta``. Falls back to
    *fallback_meta* when the file is missing or unreadable.
    """
    meta_path = Path(artifacts_dir) / "agent_meta.json"
    try:
        with meta_path.open(encoding="utf-8") as f:
            loaded = json.load(f)
    except (FileNotFoundError, json.JSONDecodeError, OSError):
        return fallback_meta
    return loaded if isinstance(loaded, dict) and loaded else fallback_meta


def _meta_agent_session_role(meta: dict[str, Any]) -> str | None:
    role = agent_session_role_value(meta)
    return role if isinstance(role, str) and role else None


def _question_interrupted_suffix_and_role(
    state: LoopState,
    base_meta: dict[str, Any],
) -> tuple[str, str | None]:
    """Return the interrupted shell suffix and role for a question handoff."""
    interrupted_suffix = canonical_plan_chain_suffix(state.current_role_suffix)
    if interrupted_suffix is None:
        interrupted_suffix = canonical_plan_chain_suffix(base_meta.get("role_suffix"))
    if interrupted_suffix is None:
        interrupted_suffix = f"{AGENT_SESSION_SEPARATOR}0"
    if state.agent_step == 1:
        update_meta_suffix(state.current_artifacts_dir, interrupted_suffix)

    interrupted_role = _meta_agent_session_role(base_meta)
    if interrupted_role is None:
        interrupted_role = agent_session_role_for_suffix(interrupted_suffix)
    if interrupted_role is None:
        token = agent_session_suffix_token(interrupted_suffix)
        interrupted_role = (
            token
            if token is not None and token != "q" and not token.isdigit()
            else "agent"
        )
    return interrupted_suffix, interrupted_role


def _attach_asker_rank_action_data(
    action_data: dict[str, str],
    q_data: Mapping[str, Any],
) -> None:
    """Copy asker rank facts onto the question gate's action_data."""
    rank = q_data.get("asker_rank")
    if isinstance(rank, Mapping):
        digest = rank.get("policy_digest")
        if isinstance(digest, str) and digest:
            action_data["asker_policy_digest"] = digest
        rung = rank.get("rung")
        if isinstance(rung, str) and rung:
            action_data["asker_rung"] = rung
        action_data["asker_rank"] = json.dumps(dict(rank), sort_keys=True)
    unavailable = q_data.get("escalation_unavailable")
    if isinstance(unavailable, str) and unavailable:
        action_data["escalation_unavailable"] = unavailable
    category = q_data.get("forward_category")
    if isinstance(category, str) and category:
        action_data["forward_category"] = category


def _question_successor_fallback_token(reserved_suffixes: tuple[str, ...]) -> str:
    """Return the first numeric suffix token not already used in this handoff."""
    reserved = {f"{AGENT_SESSION_SEPARATOR}0"}
    for suffix in reserved_suffixes:
        canonical = canonical_plan_chain_suffix(suffix)
        reserved.add(canonical or suffix)
    token = 0
    while f"{AGENT_SESSION_SEPARATOR}{token}" in reserved:
        token += 1
    return str(token)


def handle_staged_questions_marker(
    q_data: dict[str, Any],
    ctx: AgentExecContext,
    state: LoopState,
    *,
    provider_response: str,
    staged_id: str | None = None,
    approval_context: Mapping[str, Any] | None = None,
    session_id: str | None = None,
    republish: bool = False,
    publisher: GatePublisher | None = None,
) -> str | None:
    """Adopt a settled staged questions handoff.

    ``republish`` publishes the gate for an origin whose turn already ended:
    no live runner can continue it, so its own records stay untouched.
    """
    return _handle_questions_handoff(
        q_data,
        ctx,
        state,
        provider_response=provider_response,
        staged_id=staged_id,
        approval_context=approval_context,
        session_id=session_id,
        republish=republish,
        publisher=publisher,
    )


def _handle_questions_handoff(
    q_data: dict[str, Any],
    ctx: AgentExecContext,
    state: LoopState,
    *,
    provider_response: str,
    staged_id: str | None = None,
    approval_context: Mapping[str, Any] | None = None,
    session_id: str | None = None,
    republish: bool = False,
    publisher: GatePublisher | None = None,
) -> str | None:
    if approval_context is not None:
        from sase.agent._staged_handoff_approval import (
            restore_staged_approval_loop_state,
        )

        restore_staged_approval_loop_state(state, approval_context)
    if not republish:
        mark_lifecycle_phase(state.current_artifacts_dir, "handoff")
        finalize_handoff_artifacts_as_completed(state.current_artifacts_dir)

    from sase.main.plan_approve_handler import is_auto_approve_active
    from sase.question_gate_turn import (
        create_question_gate_turn,
        question_base_authored_request,
        question_base_prompt,
        question_rounds,
        resolve_question_chain_parent,
    )

    base_meta = _interrupted_phase_meta(state.current_artifacts_dir, ctx.agent_meta)
    meta_name = base_meta.get("name")
    creator_agent = (
        meta_name
        if isinstance(meta_name, str) and meta_name
        else (ctx.agent_name or "")
    )
    meta_agent_session = agent_session_value(base_meta)
    lane = (
        meta_agent_session
        if isinstance(meta_agent_session, str) and meta_agent_session
        else agent_session_base(creator_agent, agent_clan=base_meta.get("agent_clan"))
        or creator_agent
    )

    staged_questions_value = (
        approval_context.get("questions")
        if isinstance(approval_context, Mapping)
        else None
    )
    staged_questions = (
        staged_questions_value if isinstance(staged_questions_value, Mapping) else None
    )
    if staged_questions is not None:
        parent = staged_questions.get("parent_artifacts_dir")
        parent_artifacts_dir = parent if isinstance(parent, str) else None
        base_value = staged_questions.get("base_prompt")
        base_prompt = base_value if isinstance(base_value, str) else ""
        authored_value = staged_questions.get("base_authored_request")
        base_authored_request = (
            authored_value
            if isinstance(authored_value, str)
            else state.question_base_authored_request
        )
        prior_rounds = _question_rounds_from_snapshot(
            staged_questions.get("prior_rounds")
        )
    else:
        parent_artifacts_dir = resolve_question_chain_parent(
            ctx.project_name,
            lane,
            creator_agent,
            hint=state.question_gate_artifacts_dir,
        )
        if parent_artifacts_dir is not None:
            base_prompt = (
                question_base_prompt(parent_artifacts_dir) or state.question_base_prompt
            )
            base_authored_request = (
                question_base_authored_request(parent_artifacts_dir)
                or state.question_base_authored_request
            )
            prior_rounds = question_rounds(parent_artifacts_dir)
        else:
            base_prompt = state.question_base_prompt
            base_authored_request = state.question_base_authored_request
            prior_rounds = []

    creator_context = (
        approval_context.get("creator")
        if isinstance(approval_context, Mapping)
        else None
    )
    resolved_session_id: str | None = None
    if isinstance(session_id, str) and session_id.strip():
        resolved_session_id = session_id.strip()
    elif isinstance(approval_context, Mapping):
        frozen_session_id = approval_context.get("session_id")
        if isinstance(frozen_session_id, str) and frozen_session_id:
            resolved_session_id = frozen_session_id
        elif staged_id:
            resolved_session_id = staged_id
    session_id = resolved_session_id or str(uuid.uuid4())
    if isinstance(creator_context, Mapping):
        action_keys = {
            "agent_cl_name": "agent_cl_name",
            "agent_project_file": "agent_project_file",
            "agent_timestamp": "agent_timestamp",
            "agent_root_timestamp": "agent_root_timestamp",
        }
        action_data = {"session_id": session_id}
        for key, source in action_keys.items():
            value = creator_context.get(source)
            if isinstance(value, str) and value:
                action_data[key] = value
        producer: dict[str, Any] = {
            "agent": creator_context.get("agent") or creator_agent,
            "artifacts_dir": creator_context.get("artifacts_dir")
            or state.current_artifacts_dir,
            **action_data,
        }
    else:
        agent_cl_name = os.environ.get("SASE_AGENT_CL_NAME")
        agent_project_file = os.environ.get("SASE_AGENT_PROJECT_FILE")
        agent_timestamp = os.environ.get("SASE_AGENT_TIMESTAMP")
        agent_root_timestamp = os.environ.get("SASE_AGENT_ROOT_TIMESTAMP")
        action_data = {
            key: value
            for key, value in {
                "session_id": session_id,
                "agent_cl_name": agent_cl_name,
                "agent_project_file": agent_project_file,
                "agent_timestamp": agent_timestamp,
                "agent_root_timestamp": agent_root_timestamp,
            }.items()
            if value
        }
        producer = {
            "agent": os.environ.get("SASE_AGENT"),
            "artifacts_dir": state.current_artifacts_dir,
            **action_data,
        }

    _attach_asker_rank_action_data(action_data, q_data)
    producer.update(action_data)

    question_options: dict[str, Any] = {}
    if staged_questions is not None:
        request_timestamp = (
            approval_context.get("request_timestamp")
            if isinstance(approval_context, Mapping)
            else None
        )
        question_options = {
            "auto": bool(staged_questions.get("auto_enabled")),
            "auto_policy_snapshot": staged_questions.get("auto_policy"),
            "request_timestamp": (
                float(request_timestamp)
                if isinstance(request_timestamp, (int, float))
                else None
            ),
        }
    elif not republish:
        question_options["auto"] = is_auto_approve_active()
    if republish:
        question_options.update(auto=False, auto_policy_snapshot=None)
    if publisher is not None:
        question_options["publisher"] = publisher

    creation = create_question_gate_turn(
        q_data.get("questions", []),
        session_id=session_id,
        producer=producer,
        action_data=action_data,
        base_prompt=base_prompt,
        authored_base_request=base_authored_request,
        prior_rounds=prior_rounds,
        parent_artifacts_dir=parent_artifacts_dir,
        sdd_spec_path=(
            staged_questions.get("sdd_spec_path")
            if staged_questions is not None
            else state.sdd_spec_path
        ),
        **question_options,
    )

    question_relationships = {
        "questions_submitted_at": datetime.now(UTC).isoformat(),
        "question_request_path": str(creation.gate.request_path),
        "question_response_path": str(creation.gate.response_path),
        "question_gate_artifacts_dir": str(creation.record.artifacts_dir),
        "question_session_id": session_id,
    }
    if not republish:
        # A finished origin already recorded its own patch identity.
        question_relationships["patch_name"] = ctx.cl_name
        question_relationships["changespec_name"] = ctx.cl_name
    record_workflow_metadata(state.current_artifacts_dir, question_relationships)
    state.question_gate_artifacts_dir = creation.record.artifacts_dir

    if not creation.should_handoff:
        if republish:
            raise ValueError("the republished gate is no longer pending")
        return _continue_after_auto_answered_question(
            ctx,
            state,
            creation,
            base_meta=base_meta,
            base_prompt=base_prompt,
            base_authored_request=base_authored_request,
            question_relationships=question_relationships,
            provider_response=provider_response,
            staged_id=staged_id,
        )

    from sase.axe.run_agent_exec_gate import handle_gate_marker, link_republished_gate

    gate_data = {
        "gate_id": creation.record.gate_id,
        "member_artifacts_dir": creation.record.artifacts_dir,
        "member_agent_name": creation.record.member_agent_name,
        "kind": "question",
    }
    if republish:
        return link_republished_gate(
            gate_data, origin_artifacts_dir=state.current_artifacts_dir
        )

    save_questions_chat(
        ctx,
        state,
        base_meta=base_meta,
        provider_response=provider_response,
    )
    return handle_gate_marker(
        gate_data,
        ctx,
        state,
        response=provider_response,
    )


def _question_rounds_from_snapshot(value: Any) -> list[Any]:
    if not isinstance(value, list):
        return []
    from sase.main.qa_markdown import QARound

    rounds: list[QARound] = []
    for item in value:
        if not isinstance(item, Mapping):
            continue
        questions = item.get("questions")
        answers = item.get("answers")
        if not isinstance(questions, list) or not isinstance(answers, list):
            continue
        note = item.get("global_note")
        rounds.append(
            QARound(
                questions=questions,
                answers=answers,
                global_note=note if isinstance(note, str) else None,
            )
        )
    return rounds


def save_questions_chat(
    ctx: AgentExecContext,
    state: LoopState,
    *,
    base_meta: dict[str, Any],
    provider_response: str,
    extra_body: str | None = None,
) -> None:
    """Persist the asker's chat: the real staged response, plus optional Q&A."""
    from sase.history.chat import save_chat_history
    from sase.history.chat_extras import format_extra_sections

    interrupted_suffix, _interrupted_role = _question_interrupted_suffix_and_role(
        state,
        base_meta,
    )
    agent = exec_turn_name(ctx, state, interrupted_suffix)
    extras = format_extra_sections(state.current_artifacts_dir)
    sections = [
        section
        for section in (extras, extra_body)
        if isinstance(section, str) and section.strip()
    ]
    extra_sections = "\n\n".join(sections) or None
    chat_path = save_chat_history(
        prompt=state.current_prompt,
        response=provider_response,
        workflow="ace-run",
        agent=agent,
        timestamp=ctx.timestamp,
        extra_sections=extra_sections,
        branch_or_workspace=ctx.cl_name,
        metadata_agent=agent,
        metadata_multi_agent_prompt=ctx.multi_agent_prompt_file,
    )
    state.saved_chat_paths.append((interrupted_suffix, chat_path))
    update_meta_field(state.current_artifacts_dir, "chat_path", chat_path)
    update_step_marker_chat_path(state.current_artifacts_dir, chat_path)


def _continue_after_auto_answered_question(
    ctx: AgentExecContext,
    state: LoopState,
    creation: Any,
    *,
    base_meta: dict[str, Any],
    base_prompt: str,
    base_authored_request: str,
    question_relationships: dict[str, Any],
    provider_response: str,
    staged_id: str | None = None,
) -> str | None:
    """Continue in-process after the ``%auto`` short-circuit answered a question.

    The merged Q&A comes from the agent session's settled question gate turns,
    rebuilt here to include the round the gate turn just settled, rather than
    from ``LoopState.qa_rounds``.
    """
    from sase.question_gate_turn import question_rounds

    rounds = question_rounds(creation.record.artifacts_dir)
    merged_qa_text = merge_qa_for_prompt(rounds)

    interrupted_suffix, interrupted_role = _question_interrupted_suffix_and_role(
        state,
        base_meta,
    )

    from sase.history.chat import save_chat_history
    from sase.history.chat_extras import format_extra_sections

    _q_suffix = interrupted_suffix
    _q_agent = exec_turn_name(ctx, state, _q_suffix)
    _q_extra = format_extra_sections(state.current_artifacts_dir)
    response_content = provider_response
    sections = [
        section
        for section in (
            _q_extra,
            f"## Question Answers\n\n{merged_qa_text.strip()}",
        )
        if isinstance(section, str) and section.strip()
    ]
    extra_sections = "\n\n".join(sections) or None

    _q_chat = save_chat_history(
        prompt=state.current_prompt,
        response=response_content,
        workflow="ace-run",
        agent=_q_agent,
        timestamp=ctx.timestamp,
        extra_sections=extra_sections,
        branch_or_workspace=ctx.cl_name,
        metadata_agent=_q_agent,
        metadata_multi_agent_prompt=ctx.multi_agent_prompt_file,
    )
    state.saved_chat_paths.append((_q_suffix, _q_chat))
    update_meta_field(state.current_artifacts_dir, "chat_path", _q_chat)
    update_step_marker_chat_path(state.current_artifacts_dir, _q_chat)

    reserved_suffixes = (
        *(suffix for suffix, _path in state.saved_chat_paths if suffix),
        interrupted_suffix,
    )
    suffix_template = f"{AGENT_SESSION_SEPARATOR}@"
    followup_role = interrupted_role
    fallback_token = _question_successor_fallback_token(reserved_suffixes)
    followup_prompt = assemble_question_followup_prompt(base_prompt, rounds)
    followup_authored_request = assemble_question_followup_prompt(
        base_authored_request, rounds
    )
    successor_name = continue_as_successor(
        ctx,
        state,
        SuccessorRequest(
            base_meta=base_meta,
            prompt=followup_prompt,
            authored_local_request=followup_authored_request,
            suffix_template=suffix_template,
            extra_reserved_suffixes=reserved_suffixes,
            agent_session_role=followup_role,
            relationships={
                **question_relationships,
                "source_plan_agent_name": _q_agent,
            },
            prompt_artifact_label="Full question prompt",
            promote_role_suffix=interrupted_suffix,
            fallback_token=fallback_token,
        ),
        create_artifacts=create_followup_artifacts,
        promote=promote_to_workflow,
        store_prompt=_store_followup_prompt_artifact,
        staged_id=staged_id,
        staged_kind="questions" if staged_id else None,
    )
    if staged_id is not None and successor_name is None:
        return "completed"
    return None  # continue loop


__all__ = [
    "handle_staged_questions_marker",
]
