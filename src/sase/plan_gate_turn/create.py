"""Build and create plan gate turns."""

from __future__ import annotations

import json
import os
from collections.abc import Mapping
from pathlib import Path
from typing import TYPE_CHECKING, Any

from sase.axe.recorded_turn_model import read_recorded_turn_model
from sase.axe.run_agent_exec_names import exec_launch_member_suffix, exec_turn_name
from sase.axe.run_agent_helpers_artifacts import update_meta_fields
from sase.gate_turn.store import list_gate_turns
from sase.gate_turn.transaction import GatePublisher, GateTurnCreation, create_gate_turn
from sase.plan_chain import (
    PLAN_CHAIN_CODER_SUFFIX,
    PLAN_CHAIN_PLAN_SUFFIX,
    agent_session_base,
    agent_session_value,
    canonical_plan_chain_suffix,
)

if TYPE_CHECKING:
    from sase.axe.run_agent_exec_types import AgentExecContext, LoopState
    from sase.plan_gate import PlanGateTier

_PLAN_ORIGINAL_PROMPT_FILENAME = "plan_gate_turn_original_prompt.md"
_PLAN_CURRENT_PROMPT_FILENAME = "plan_gate_turn_current_prompt.md"
_PLAN_QA_ROUNDS_FILENAME = "plan_gate_turn_qa_rounds.json"
# legacy sase-shell spelling: pre-rename plan gates carry ``plan_shell_*`` files.
_LEGACY_PLAN_ORIGINAL_PROMPT_FILENAME = "plan_shell_original_prompt.md"
_LEGACY_PLAN_CURRENT_PROMPT_FILENAME = "plan_shell_current_prompt.md"
_LEGACY_PLAN_QA_ROUNDS_FILENAME = "plan_shell_qa_rounds.json"


def plan_gate_turn_block(tier: PlanGateTier) -> dict[str, Any]:
    """Return the additive turn block for the trusted plan gate contract."""
    if tier == "legend":
        return {
            "pending_status": "LEGEND",
            "settled_status": "LEGEND APPROVED",
            "accent": "#FF8700",
            "workspace": "inherit",
            "next": {"fork": "session", "output": ["results"], "prompt": None},
            "branches": {
                "approve": {
                    "status": "LEGEND APPROVED",
                    "accent": "#5FD7AF",
                    "prompt": None,
                    "fork": "none",
                },
                "reject": _terminal_branch("LEGEND REJECTED", "#FF5F5F"),
                "feedback": _feedback_branch("#FF5FD7"),
                "timeout": _terminal_branch("LEGEND TIMED OUT", "#FFAF00"),
                "stopped": _terminal_branch("LEGEND CANCELLED", "#FFAF00"),
                "failed": _terminal_branch("LEGEND FAILED", "#FF5F5F"),
            },
        }
    if tier == "epic":
        return {
            "pending_status": "EPIC",
            "settled_status": "EPIC APPROVED",
            "accent": "#D787FF",
            "workspace": "inherit",
            "next": {"fork": "session", "output": ["results"], "prompt": None},
            "branches": {
                "approve": {
                    "status": "EPIC APPROVED",
                    "accent": "#5FD7AF",
                    "prompt": None,
                    "fork": "none",
                },
                "reject": _terminal_branch("EPIC REJECTED", "#FF5F5F"),
                "feedback": _feedback_branch("#FF5FD7"),
                "timeout": _terminal_branch("EPIC TIMED OUT", "#FFAF00"),
                "stopped": _terminal_branch("EPIC CANCELLED", "#FFAF00"),
                "failed": _terminal_branch("EPIC FAILED", "#FF5F5F"),
            },
        }
    return {
        "pending_status": "TALE",
        "settled_status": "TALE APPROVED",
        "accent": "#FF87AF",
        "workspace": "inherit",
        "next": {"fork": "session", "output": ["results"], "prompt": None},
        "branches": {
            "approve+commit": _coder_branch("TALE APPROVED", "#00D7D7"),
            "approve": _coder_branch("PLAN APPROVED", "#00D7AF"),
            "commit": _terminal_branch("PLAN COMMITTED", "#5FD75F"),
            "reject": _terminal_branch("PLAN REJECTED", "#D7AF5F"),
            "feedback": _feedback_branch("#FF5FD7"),
            "timeout": _terminal_branch("PLAN TIMED OUT", "#FFAF00"),
            "stopped": _terminal_branch("PLAN CANCELLED", "#FFAF00"),
            "failed": _terminal_branch("PLAN FAILED", "#FF5F5F"),
        },
    }


def create_plan_gate_turn(
    plan_file: str,
    *,
    session_id: str,
    ctx: AgentExecContext,
    state: LoopState,
    agent_runtime: str | None,
    approval_context: Mapping[str, Any] | None = None,
    asker_rank: Mapping[str, Any] | None = None,
    escalation_unavailable: str | None = None,
    forward_category: str | None = None,
    allow_auto: bool = True,
    publisher: GatePublisher | None = None,
) -> GateTurnCreation:
    """Create a shell-backed plan gate and persist settlement context.

    ``allow_auto=False`` always asks the human, whatever the creator's own
    autonomy record says.
    """
    if approval_context is not None:
        plan_context = approval_context.get("plan")
        creator_context = approval_context.get("creator")
        if not isinstance(plan_context, Mapping) or not isinstance(
            creator_context, Mapping
        ):
            raise ValueError("staged plan approval context is malformed")
        auto_action = plan_context.get("auto_action")
        auto_action = auto_action if isinstance(auto_action, str) else None
        auto_argument = plan_context.get("auto_argument")
        auto_argument = auto_argument if isinstance(auto_argument, str) else None
        auto_policy_snapshot = plan_context.get("auto_policy")
        request_timestamp = approval_context.get("request_timestamp")
        request_timestamp = (
            float(request_timestamp)
            if isinstance(request_timestamp, (int, float))
            else None
        )
    elif not allow_auto:
        auto_action = None
        auto_argument = None
        auto_policy_snapshot = None
        request_timestamp = None
        creator_context = None
    else:
        from sase.main.plan_approve_handler import (
            get_auto_plan_approval_action,
            get_auto_plan_approval_argument,
        )

        auto_action = get_auto_plan_approval_action()
        auto_argument = get_auto_plan_approval_argument()
        auto_policy_snapshot = None
        request_timestamp = None
        creator_context = None
    if not allow_auto:
        auto_action = auto_argument = auto_policy_snapshot = None
    auto_enabled = auto_action is not None
    if auto_argument is None and auto_action in {"tale", "epic"}:
        auto_argument = auto_action

    from sase.plan_gate import build_plan_approval_gate_spec

    if creator_context is not None:
        # A later process can publish a staged plan, so name its creator.
        turn_model = read_recorded_turn_model(
            creator_context.get("artifacts_dir"),
            fallback_model=creator_context.get("agent_model"),
            fallback_llm_provider=creator_context.get("agent_llm_provider"),
        )
    else:
        turn_model = read_recorded_turn_model(
            state.current_artifacts_dir,
            fallback_model=ctx.agent_model,
            fallback_llm_provider=ctx.agent_llm_provider,
        )
    spec_kwargs: dict[str, Any] = {
        "auto_enabled": auto_enabled,
        "auto_argument": auto_argument,
        "agent_name": ctx.agent_name,
        "agent_model": turn_model.model,
        "agent_llm_provider": turn_model.llm_provider,
        "agent_reasoning_effort": turn_model.reasoning_effort,
        "agent_runtime": agent_runtime,
        "agent_vcs_tag": ctx.vcs_tag,
        "asker_rank": asker_rank,
        "escalation_unavailable": escalation_unavailable,
        "forward_category": forward_category,
    }
    if publisher is not None and creator_context is not None:
        spec_kwargs["agent_name"] = creator_context["agent_name"]
    if approval_context is not None:
        spec_kwargs.update(
            auto_policy_snapshot=auto_policy_snapshot,
            creator_context=creator_context,
            request_timestamp=request_timestamp,
        )
    elif not allow_auto:
        spec_kwargs["auto_policy_snapshot"] = None
    from sase._plan_gate_shared import authored_tier_from_payload

    spec = build_plan_approval_gate_spec(
        plan_file,
        session_id,
        **spec_kwargs,
    )
    raw_payload = spec.get("payload")
    tier: PlanGateTier = authored_tier_from_payload(
        raw_payload if isinstance(raw_payload, Mapping) else None,
        str(spec.get("kind") or "plan"),
    )
    spec["turn"] = plan_gate_turn_block(tier)

    # Pending readers render from this sibling, never from their own
    # environment. Write before create_gate_turn so an auto-settled stamp
    # finds the sibling already present and byte-identical.
    try:
        decisions = spec.get("payload", {}).get("decisions")
        if isinstance(decisions, list) and decisions:
            from sase.sdd.plan_decision_freeze import write_gate_frozen_definitions

            write_gate_frozen_definitions(plan_file, decisions)
    except Exception:
        pass

    def _record_context(record: Any, _gate: Any) -> None:
        _write_shell_context(record.artifacts_dir, **context)

    context = _shell_context_inputs(
        plan_file, tier=tier, session_id=session_id, ctx=ctx, state=state
    )
    if publisher is not None:
        creation = publisher(
            spec, lambda member: _write_shell_context(member, **context)
        )
    else:
        creation = create_gate_turn(spec, before_auto_settle=_record_context)
        _write_shell_context(creation.record.artifacts_dir, **context)

    # The creation's effective auto state decides both: a cross-tier
    # argument parks as manual in the gate service (core ``evaluate()``
    # asks), so a parked gate must neither dismiss its own EpicApproval
    # notification nor skip the review notification.
    auto_resolution = getattr(creation.gate, "auto_resolution", None) or {}
    effective_auto = auto_resolution.get("state") == "resolved"
    if effective_auto:
        from sase.llm_provider._plan_utils import mark_auto_approved_plan_handled

        mark_auto_approved_plan_handled(
            plan_file,
            ctx.agent_name,
            action=auto_action,
        )

    if not effective_auto and creation.gate.notification_id is not None:
        from sase.main.plan_approve_handler import (
            get_tmux_prefix,
            send_desktop_notification,
        )

        prefix = get_tmux_prefix()
        send_desktop_notification(
            f"{prefix} Plan Complete", "Plan ready for review in sase tui"
        )

    return creation


def restore_plan_gate_context(
    artifacts_dir: str,
    plan_file: str,
    *,
    session_id: str,
    ctx: AgentExecContext,
    state: LoopState,
) -> None:
    """Write the settlement context a crash kept a published plan gate from getting.

    Without it an approval could not rebuild the coder's project or prompts.
    """
    meta = _read_meta(artifacts_dir)
    if meta.get("plan_gate_turn_plan_path"):
        return
    recorded_tier = meta.get("tier")
    if recorded_tier in {"tale", "epic", "legend"}:
        tier: PlanGateTier = recorded_tier
    else:
        gate_kind = meta.get("gate_kind")
        tier = "epic" if gate_kind == "epic_plan" else "tale"
    _write_shell_context(
        artifacts_dir,
        **_shell_context_inputs(
            plan_file, tier=tier, session_id=session_id, ctx=ctx, state=state
        ),
    )


def _shell_context_inputs(
    plan_file: str,
    *,
    tier: PlanGateTier,
    session_id: str,
    ctx: AgentExecContext,
    state: LoopState,
) -> dict[str, Any]:
    """Resolve the planner identity and replan parent one plan gate records."""
    source_role_suffix = _source_role_suffix(ctx, state)
    source_plan_agent_name = exec_turn_name(ctx, state, source_role_suffix)
    source_meta = _read_meta(state.current_artifacts_dir)
    lane = _plan_lane(source_meta, source_plan_agent_name, ctx.agent_name)
    return {
        "tier": tier,
        "plan_file": plan_file,
        "session_id": session_id,
        "ctx": ctx,
        "state": state,
        "source_role_suffix": source_role_suffix,
        "source_plan_agent_name": source_plan_agent_name,
        "parent_artifacts_dir": _resolve_plan_gate_turn_parent(
            ctx.project_name,
            lane,
            source_plan_agent_name or ctx.agent_name or "",
            hint=state.plan_gate_artifacts_dir,
        ),
    }


def _resolve_plan_gate_turn_parent(
    project_name: str,
    lane: str,
    creator_agent: str,
    *,
    hint: str | None,
) -> str | None:
    """Return the previous plan gate turn in this replan chain, if any."""
    if hint:
        hint_meta = _read_meta(hint)
        if (
            hint_meta.get("gate_kind") in {"plan", "epic_plan"}
            and agent_session_value(hint_meta) == lane
        ):
            return hint

    candidates = sorted(
        (
            record
            for record in list_gate_turns(project=project_name)
            if record.lane == lane
            and record.kind in {"plan", "epic_plan"}
            and record.is_terminal
            and record.followup_agent == creator_agent
        ),
        key=lambda record: record.timestamp,
        reverse=True,
    )
    return candidates[0].artifacts_dir if candidates else None


def _coder_branch(status: str, accent: str) -> dict[str, Any]:
    return {
        "status": status,
        "accent": accent,
        "prompt": "Implement the approved plan.",
        "output": ["results"],
        "fork": "none",
        "suffix": PLAN_CHAIN_CODER_SUFFIX,
        "role": "code",
        "raw_prompt": True,
    }


def _feedback_branch(accent: str) -> dict[str, Any]:
    return {
        "status": "FEEDBACK",
        "accent": accent,
        "prompt": "Revise the plan using the reviewer feedback.",
        "output": ["results"],
        "fork": "session",
        "suffix": f"{PLAN_CHAIN_PLAN_SUFFIX}-@",
        "role": "feedback",
        "raw_prompt": True,
    }


def _terminal_branch(status: str, accent: str) -> dict[str, Any]:
    return {"status": status, "accent": accent, "prompt": None, "fork": "none"}


def _write_shell_context(
    artifacts_dir: str,
    *,
    tier: PlanGateTier,
    plan_file: str,
    session_id: str,
    ctx: AgentExecContext,
    state: LoopState,
    source_role_suffix: str,
    source_plan_agent_name: str | None,
    parent_artifacts_dir: str | None,
) -> None:
    fields: dict[str, Any] = {
        "plan_gate_turn_tier": tier,
        "plan_gate_turn_session_id": session_id,
        "plan_gate_turn_plan_path": plan_file,
        "plan_gate_turn_source_artifacts_dir": state.current_artifacts_dir,
        "plan_gate_turn_source_role_suffix": source_role_suffix,
        "plan_gate_turn_source_plan_agent_name": source_plan_agent_name,
        "plan_gate_turn_agent_name": ctx.agent_name,
        "plan_gate_turn_project_name": ctx.project_name,
        "plan_gate_turn_project_file": ctx.project_file,
        "plan_gate_turn_workspace_dir": ctx.workspace_dir,
        "plan_gate_turn_workspace_num": ctx.workspace_num,
        "plan_gate_turn_output_path": ctx.output_path,
        "plan_gate_turn_timestamp": ctx.timestamp,
        "plan_gate_turn_artifacts_timestamp": ctx.artifacts_timestamp,
        "plan_gate_turn_vcs_tag": ctx.vcs_tag,
        "plan_gate_turn_agent_model": ctx.agent_model,
        "plan_gate_turn_agent_llm_provider": ctx.agent_llm_provider,
        "plan_gate_turn_agent_vcs_provider": ctx.agent_vcs_provider,
        "plan_gate_turn_multi_agent_prompt_file": ctx.multi_agent_prompt_file,
        "plan_gate_turn_is_home_mode": ctx.is_home_mode,
        "plan_gate_turn_feedback_round": state.feedback_round,
        "plan_gate_turn_agent_meta": _json_safe_mapping(ctx.agent_meta),
        "patch_name": ctx.cl_name,
        "changespec_name": ctx.cl_name,
    }
    if state.sdd_spec_path:
        fields["plan_gate_turn_sdd_spec_path"] = state.sdd_spec_path
    if parent_artifacts_dir is not None:
        fields["plan_gate_turn_prev_artifacts_dir"] = parent_artifacts_dir

    original_prompt_path = _inherited_prompt_path(
        parent_artifacts_dir,
        "plan_gate_turn_original_prompt_path",
    )
    if original_prompt_path is None:
        original_prompt_path = str(Path(artifacts_dir) / _PLAN_ORIGINAL_PROMPT_FILENAME)
        Path(original_prompt_path).write_text(state.original_prompt, encoding="utf-8")
    fields["plan_gate_turn_original_prompt_path"] = original_prompt_path

    current_prompt_path = str(Path(artifacts_dir) / _PLAN_CURRENT_PROMPT_FILENAME)
    Path(current_prompt_path).write_text(state.current_prompt, encoding="utf-8")
    fields["plan_gate_turn_current_prompt_path"] = current_prompt_path

    qa_rounds_path = str(Path(artifacts_dir) / _PLAN_QA_ROUNDS_FILENAME)
    Path(qa_rounds_path).write_text(
        json.dumps([_qa_round_to_json(round_) for round_ in state.qa_rounds], indent=2)
        + "\n",
        encoding="utf-8",
    )
    fields["plan_gate_turn_qa_rounds_path"] = qa_rounds_path

    update_meta_fields(artifacts_dir, fields)


def _inherited_prompt_path(
    parent_artifacts_dir: str | None,
    key: str,
) -> str | None:
    if parent_artifacts_dir is None:
        return None
    meta = _read_meta(parent_artifacts_dir)
    value = meta.get(key)
    if isinstance(value, str) and value:
        return value
    # legacy sase-shell spelling: pre-rename gates carry ``plan_gate_turn_*`` keys.
    legacy_key = key.replace("plan_gate_turn_", "plan_gate_turn_", 1)
    if legacy_key != key:
        legacy_value = meta.get(legacy_key)
        if isinstance(legacy_value, str) and legacy_value:
            return legacy_value
    return None


def _qa_round_to_json(round_: Any) -> dict[str, Any]:
    return {
        "questions": list(getattr(round_, "questions", []) or []),
        "answers": list(getattr(round_, "answers", []) or []),
        "global_note": getattr(round_, "global_note", None),
    }


def _json_safe_mapping(value: Mapping[str, Any]) -> dict[str, Any]:
    safe: dict[str, Any] = {}
    for key, item in value.items():
        if not isinstance(key, str):
            continue
        try:
            json.dumps(item)
        except TypeError:
            continue
        safe[key] = item
    return safe


def _plan_lane(
    source_meta: Mapping[str, Any],
    source_plan_agent_name: str | None,
    agent_name: str | None,
) -> str:
    raw_agent_session = agent_session_value(source_meta)
    if isinstance(raw_agent_session, str) and raw_agent_session:
        return raw_agent_session
    agent_clan = source_meta.get("agent_clan")
    for candidate in (source_plan_agent_name, agent_name):
        lane = (
            agent_session_base(candidate, agent_clan=agent_clan) if candidate else None
        )
        if lane:
            return lane
        if candidate:
            return candidate
    return ""


def _source_role_suffix(ctx: AgentExecContext, state: LoopState) -> str:
    """Return the planner turn's role suffix.

    A planner launched as its own process into an existing session (such as
    ``<session>--plan1``) is still on its launch turn, so its suffix is the one
    in its launched name. Recording it lets the approval follow-up rebuild the
    same planner name instead of ``<session>--plan``.
    """
    if state.current_role_suffix:
        return state.current_role_suffix
    member_suffix = canonical_plan_chain_suffix(exec_launch_member_suffix(ctx))
    return member_suffix or PLAN_CHAIN_PLAN_SUFFIX


def _read_meta(artifacts_dir: str) -> dict[str, Any]:
    try:
        with open(
            os.path.join(artifacts_dir, "agent_meta.json"), encoding="utf-8"
        ) as f:
            data = json.load(f)
    except (FileNotFoundError, json.JSONDecodeError, OSError):
        return {}
    return data if isinstance(data, dict) else {}


__all__ = [
    "create_plan_gate_turn",
    "plan_gate_turn_block",
    "restore_plan_gate_context",
]
