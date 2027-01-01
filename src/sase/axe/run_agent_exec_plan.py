"""Plan marker handling for the agent execution loop."""

from __future__ import annotations

import json
import uuid
from collections.abc import Mapping
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any

from sase.axe.run_agent_runtime import format_agent_session_runtime
from sase.axe.run_agent_exec_plan_artifacts import (
    store_followup_prompt_artifact,
    write_plan_path_artifact,
)
from sase.axe.agent_meta import (
    live_plan_successor_meta,
    plan_successor_auto_relationships,
)
from sase.axe.run_agent_helpers import (
    assemble_feedback_replan_prompt,
    create_followup_artifacts,
    promote_to_workflow,
    update_meta_field,
    update_meta_suffix,
    update_step_marker_chat_path,
)
from sase.axe.run_agent_exec_names import exec_turn_name
from sase.axe.run_agent_successor import SuccessorRequest, continue_as_successor
from sase.axe.runner_lifecycle_phase import mark_lifecycle_phase
from sase.plan_chain import PLAN_CHAIN_PLAN_SUFFIX

if TYPE_CHECKING:
    from sase.gate_turn.transaction import GatePublisher
    from sase.axe.run_agent_exec import AgentExecContext, LoopState

_store_followup_prompt_artifact = store_followup_prompt_artifact
_write_plan_path_artifact = write_plan_path_artifact


def _state_reserved_suffixes(state: LoopState, *extra: str | None) -> tuple[str, ...]:
    suffixes = [suffix for suffix, _path in state.saved_chat_paths if suffix]
    if state.current_role_suffix:
        suffixes.append(state.current_role_suffix)
    suffixes.extend(suffix for suffix in extra if suffix)
    return tuple(suffixes)


def record_workflow_metadata(
    artifacts_dir: str,
    relationships: dict[str, Any],
) -> None:
    retained_fields = {
        "plan_submitted_at",
        "plan_path",
        "patch_name",
        "changespec_name",
        "feedback_submitted_at",
        "sdd_prompt_path",
        "sdd_plan_path",
        "plan_archive_ref",
        "epic_plan_ref",
        "plan_committed",
        "questions_submitted_at",
        "question_request_path",
        "question_response_path",
        "question_gate_artifacts_dir",
        "question_session_id",
        "followup_agent_name",
    }
    for key, value in relationships.items():
        if key in retained_fields and value is not None and value != "":
            update_meta_field(artifacts_dir, key, value)


def handle_staged_plan_marker(
    plan_data: dict[str, Any],
    ctx: AgentExecContext,
    state: LoopState,
    *,
    planner_response: str,
    staged_id: str | None = None,
    approval_context: Mapping[str, Any] | None = None,
    session_id: str | None = None,
    republish: bool = False,
    publisher: GatePublisher | None = None,
) -> str | None:
    """Adopt a settled staged plan.

    ``republish`` publishes the gate for an origin whose turn already ended:
    no live runner can continue it, so its own records stay untouched.
    """
    return _handle_plan_handoff(
        plan_data,
        ctx,
        state,
        planner_response=planner_response,
        staged_id=staged_id,
        approval_context=approval_context,
        session_id=session_id,
        republish=republish,
        publisher=publisher,
    )


def _handle_plan_handoff(
    plan_data: dict[str, Any],
    ctx: AgentExecContext,
    state: LoopState,
    *,
    planner_response: str,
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
        # Only set the planner suffix on the original workflow entry;
        # feedback round agents keep their numeric suffixes.
        if state.feedback_round == 0:
            update_meta_suffix(state.current_artifacts_dir, PLAN_CHAIN_PLAN_SUFFIX)

    plan_submitted_at_dt = datetime.now(UTC)
    plan_submitted_at = plan_submitted_at_dt.isoformat()
    run_started_at = ctx.agent_meta.get("run_started_at")
    if not isinstance(run_started_at, str) or not run_started_at:
        run_started_at = None
    agent_runtime = _frozen_agent_runtime(approval_context)
    if agent_runtime is None:
        # A finished turn stopped working long ago; now would add idle time.
        runtime_end = (
            _finished_turn_end(state.current_artifacts_dir, approval_context)
            if republish
            else plan_submitted_at_dt
        )
        if runtime_end is not None:
            agent_runtime = format_agent_session_runtime(
                artifacts_dir=state.current_artifacts_dir,
                launch_timestamp_suffix=ctx.artifacts_timestamp,
                run_started_at=run_started_at,
                completion_time=runtime_end,
            )
    # A finished origin already recorded its own patch identity.
    patch_identity = (
        {} if republish else {"patch_name": ctx.cl_name, "changespec_name": ctx.cl_name}
    )
    record_workflow_metadata(
        state.current_artifacts_dir,
        {
            "plan_submitted_at": plan_submitted_at,
            "plan_path": plan_data.get("plan_file"),
            **patch_identity,
        },
    )

    return _handle_plan_via_gate_turn(
        plan_data,
        ctx,
        state,
        agent_runtime=agent_runtime,
        planner_response=planner_response,
        staged_id=staged_id,
        approval_context=approval_context,
        session_id=session_id,
        republish=republish,
        publisher=publisher,
    )


def _frozen_agent_runtime(approval_context: Mapping[str, Any] | None) -> str | None:
    """Return the runtime frozen when the host first adopted the handoff."""
    if not isinstance(approval_context, Mapping):
        return None
    creator = approval_context.get("creator")
    if not isinstance(creator, Mapping):
        return None
    runtime = creator.get("agent_runtime")
    return runtime if isinstance(runtime, str) else None


def _finished_turn_end(
    artifacts_dir: str,
    approval_context: Mapping[str, Any] | None,
) -> datetime | None:
    """Return when a finished turn asked for approval, or else when it stopped."""
    if isinstance(approval_context, Mapping):
        requested = approval_context.get("request_timestamp")
        if isinstance(requested, (int, float)):
            return datetime.fromtimestamp(requested, UTC)
    try:
        meta = json.loads((Path(artifacts_dir) / "agent_meta.json").read_text("utf-8"))
        return datetime.fromisoformat(meta["stopped_at"].replace("Z", "+00:00"))
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return None


def _handle_plan_via_gate_turn(
    plan_data: dict[str, Any],
    ctx: AgentExecContext,
    state: LoopState,
    *,
    agent_runtime: str | None,
    planner_response: str,
    staged_id: str | None = None,
    approval_context: Mapping[str, Any] | None = None,
    session_id: str | None = None,
    republish: bool = False,
    publisher: GatePublisher | None = None,
) -> str | None:
    plan_file = plan_data.get("plan_file")
    if not isinstance(plan_file, str) or not plan_file:
        return "plan_rejected"

    from sase.plan_gate_turn import (
        create_plan_gate_turn,
        plan_result_from_gate_creation,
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
    asker_rank = plan_data.get("asker_rank")
    escalation_unavailable = plan_data.get("escalation_unavailable")
    forward_category = plan_data.get("forward_category")
    publish_options: dict[str, Any] = {}
    if publisher is not None:
        publish_options["publisher"] = publisher
    creation = create_plan_gate_turn(
        plan_file,
        session_id=session_id,
        ctx=ctx,
        state=state,
        agent_runtime=agent_runtime,
        approval_context=approval_context,
        asker_rank=asker_rank if isinstance(asker_rank, Mapping) else None,
        escalation_unavailable=escalation_unavailable
        if isinstance(escalation_unavailable, str)
        else None,
        forward_category=forward_category
        if isinstance(forward_category, str)
        else None,
        # An auto approval needs a live runner to continue; ask the human.
        allow_auto=not republish,
        **publish_options,
    )
    state.plan_gate_artifacts_dir = creation.record.artifacts_dir
    if not creation.should_handoff:
        if republish:
            raise ValueError("the republished gate is no longer pending")
        plan_result = plan_result_from_gate_creation(creation)
        if plan_result is None:
            return "plan_rejected"
        return _continue_after_plan_result(
            plan_result,
            ctx,
            state,
            planner_response=planner_response,
            staged_id=staged_id,
        )

    from sase.axe.run_agent_exec_gate import handle_gate_marker, link_republished_gate

    _write_plan_path_artifact(state.current_artifacts_dir, plan_file)
    gate_data = {
        "gate_id": creation.record.gate_id,
        "member_artifacts_dir": creation.record.artifacts_dir,
        "member_agent_name": creation.record.member_agent_name,
        "kind": creation.record.kind,
    }
    if republish:
        return link_republished_gate(
            gate_data, origin_artifacts_dir=state.current_artifacts_dir
        )

    record_workflow_metadata(
        state.current_artifacts_dir,
        {
            "plan_path": plan_file,
            "patch_name": ctx.cl_name,
            "changespec_name": ctx.cl_name,
        },
    )
    save_planner_chat(plan_file, ctx, state, planner_response=planner_response)
    return handle_gate_marker(
        gate_data,
        ctx,
        state,
        response=planner_response,
    )


def save_planner_chat(
    plan_file: str,
    ctx: AgentExecContext,
    state: LoopState,
    *,
    planner_response: str,
) -> None:
    """Persist the planner chat: the real staged response plus a plan preview."""
    from sase.history.chat import save_chat_history
    from sase.history.chat_extras import format_extra_sections
    from sase.history.chat_links import format_plan_as_response

    plan_response = format_plan_as_response(plan_file)
    _planner_suffix = state.current_role_suffix or PLAN_CHAIN_PLAN_SUFFIX
    planner_agent = exec_turn_name(ctx, state, _planner_suffix)
    _planner_extra = format_extra_sections(state.current_artifacts_dir)
    response_content = planner_response
    sections = [
        section
        for section in (
            _planner_extra,
            f"## Proposed Plan Preview\n\n{plan_response.strip()}",
        )
        if isinstance(section, str) and section.strip()
    ]
    planner_extra = "\n\n".join(sections) or None

    _planner_chat = save_chat_history(
        prompt=state.current_prompt,
        response=response_content,
        workflow="ace-run",
        agent=planner_agent,
        timestamp=ctx.timestamp,
        extra_sections=planner_extra,
        branch_or_workspace=ctx.cl_name,
        metadata_agent=planner_agent,
        metadata_model=ctx.agent_model,
        metadata_llm_provider=ctx.agent_llm_provider,
        metadata_multi_agent_prompt=ctx.multi_agent_prompt_file,
    )
    state.saved_chat_paths.append((_planner_suffix, _planner_chat))
    update_meta_field(state.current_artifacts_dir, "chat_path", _planner_chat)
    update_step_marker_chat_path(state.current_artifacts_dir, _planner_chat)


def _continue_after_plan_result(
    plan_result: Any,
    ctx: AgentExecContext,
    state: LoopState,
    *,
    planner_response: str,
    staged_id: str | None = None,
) -> str | None:
    # Write plan_path.json so the TUI can show the plan
    # in the file panel for the .plan agent entry.
    _write_plan_path_artifact(state.current_artifacts_dir, plan_result.plan_file)
    record_workflow_metadata(
        state.current_artifacts_dir,
        {
            "plan_path": plan_result.plan_file,
            "patch_name": ctx.cl_name,
            "changespec_name": ctx.cl_name,
        },
    )
    save_planner_chat(
        plan_result.plan_file,
        ctx,
        state,
        planner_response=planner_response,
    )

    # Feedback: spawn a new agent with the original prompt +
    # accumulated "Additional Requirements" section.
    if plan_result.action == "feedback":
        assert plan_result.feedback is not None
        state.feedback_round += 1
        state.feedback_bullets.append(plan_result.feedback)

        feedback_submitted_at = datetime.now(UTC).isoformat()
        update_meta_field(
            state.current_artifacts_dir,
            "feedback_submitted_at",
            feedback_submitted_at,
        )

        # Reconstruct prompt: original + merged Q&A + requirements.
        try:
            from sase.plan_gate_decisions import feedback_rows_for_artifacts

            _rows = feedback_rows_for_artifacts(state.current_artifacts_dir)
        except Exception:
            _rows = []
        feedback_prompt = assemble_feedback_replan_prompt(
            state.original_prompt,
            state.feedback_bullets,
            state.qa_rounds,
            _rows,
        )
        feedback_authored_request = assemble_feedback_replan_prompt(
            state.initial_authored_local_request,
            state.feedback_bullets,
            state.qa_rounds,
            _rows,
        )
        # Seed the replanner from the planner's live auto state, as the
        # accepted-plan coder is seeded: a toggle made while the planner ran
        # reaches the successor.
        feedback_seeded_meta = live_plan_successor_meta(
            state.current_artifacts_dir, ctx.agent_meta
        )
        planner_agent = exec_turn_name(ctx, state)
        successor_name = continue_as_successor(
            ctx,
            state,
            SuccessorRequest(
                base_meta=feedback_seeded_meta,
                prompt=feedback_prompt,
                authored_local_request=feedback_authored_request,
                suffix_template=f"{PLAN_CHAIN_PLAN_SUFFIX}-@",
                extra_reserved_suffixes=_state_reserved_suffixes(state),
                relationships={
                    "plan_path": plan_result.plan_file,
                    "feedback_submitted_at": feedback_submitted_at,
                    "patch_name": ctx.cl_name,
                    "changespec_name": ctx.cl_name,
                    "source_plan_agent_name": planner_agent,
                    **plan_successor_auto_relationships(feedback_seeded_meta),
                },
                prompt_artifact_label="Full feedback prompt",
                fallback_token=str(state.feedback_round - 1),
                before_create=lambda _suffix, successor_name: record_workflow_metadata(
                    state.current_artifacts_dir,
                    {
                        "feedback_submitted_at": feedback_submitted_at,
                        "followup_agent_name": successor_name
                        if ctx.agent_name
                        else None,
                        "plan_path": plan_result.plan_file,
                    },
                ),
            ),
            create_artifacts=create_followup_artifacts,
            promote=promote_to_workflow,
            store_prompt=_store_followup_prompt_artifact,
            staged_id=staged_id,
            staged_kind="plan" if staged_id else None,
        )
        if staged_id is not None and successor_name is None:
            return "completed"
        # A ``/sase_questions`` interruption from the replan phase rebuilds from
        # this feedback prompt rather than the bare planner prompt.
        state.question_base_prompt = state.current_prompt
        state.question_base_authored_request = state.authored_local_request
        return None  # continue loop

    from sase.axe.run_agent_exec_plan_accept import handle_accepted_plan

    return handle_accepted_plan(plan_result, ctx, state, staged_id=staged_id)
