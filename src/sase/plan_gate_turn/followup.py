"""Settle-time rebuild of plan gate-turn follow-up prompts."""

from __future__ import annotations

import json
import os
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from sase.main.qa_markdown import QARound

_MAX_CHAIN_LINKS = 200


def plan_next_action(
    *,
    artifacts_dir: str,
    meta: dict[str, Any],
    envelope: dict[str, Any],
    response: dict[str, Any],
    declared: str | None,
) -> str | None:
    """Return the plan branch's exact follow-up prompt from durable state."""
    del envelope
    result = _plan_result_from_artifacts(
        artifacts_dir,
        response=response,
    )
    if result is None:
        selected = response.get("selected_option_ids")
        if isinstance(selected, list) and "approve" in selected:
            raise RuntimeError(
                "could not reconstruct the approved plan result from gate artifacts"
            )
        return declared
    if result.action == "feedback":
        return _feedback_next_action(artifacts_dir, response, declared)
    if result.action == "approve" and result.run_coder:
        return _accepted_tale_next_action(artifacts_dir, meta, result)
    return None


def plan_result_from_gate_creation(creation: Any) -> Any | None:
    """Return the runner plan result for a shell gate creation."""
    response = _read_json_object(str(creation.gate.response_path))
    if response is None:
        return None
    from sase.llm_provider._plan_utils import plan_approval_result_from_gate_response

    return plan_approval_result_from_gate_response(
        creation.gate.bundle_path,
        response,
        auto_resolved=creation.gate.auto_resolution.get("state") == "resolved",
    )


def _plan_result_from_artifacts(
    artifacts_dir: str,
    *,
    response: dict[str, Any] | None = None,
) -> Any | None:
    """Project one plan-turn bundle response into ``PlanApprovalResult``."""
    meta = _read_meta(artifacts_dir)
    bundle_path = meta.get("gate_bundle_path")
    if not isinstance(bundle_path, str) or not bundle_path:
        return None
    bundle = Path(bundle_path)
    if response is None:
        response = _read_json_object(str(bundle / "response.json"))
    if response is None:
        return None
    from sase.llm_provider._plan_utils import plan_approval_result_from_gate_response

    return plan_approval_result_from_gate_response(bundle, response)


def _plan_feedback_bullets(
    head_artifacts_dir: str,
    *,
    head_response: dict[str, Any] | None = None,
) -> list[str]:
    """Return feedback bullets from this plan-turn chain, oldest first."""
    chain = _plan_gate_turn_chain(head_artifacts_dir)
    bullets: list[str] = []
    for artifacts_dir in chain:
        is_head = artifacts_dir == chain[-1]
        result = _plan_result_from_artifacts(
            artifacts_dir,
            response=head_response if is_head else None,
        )
        feedback = getattr(result, "feedback", None)
        if getattr(result, "action", None) == "feedback" and isinstance(feedback, str):
            bullets.append(feedback)
    return bullets


def _meta_get(meta: Mapping[str, Any], new_key: str, legacy_key: str) -> Any:
    """Read *new_key*, falling back to *legacy_key* (pre-rename plan gates)."""
    # legacy sase-shell spelling: pre-rename gates carry ``plan_gate_turn_*`` keys.
    value = meta.get(new_key)
    if value is None:
        value = meta.get(legacy_key)
    return value


def _plan_original_prompt(head_artifacts_dir: str) -> str:
    """Return the chain's original planner prompt, or ``""``."""
    chain = _plan_gate_turn_chain(head_artifacts_dir)
    root = chain[0] if chain else head_artifacts_dir
    meta = _read_meta(root)
    path = _meta_get(
        meta,
        "plan_gate_turn_original_prompt_path",
        "plan_gate_turn_original_prompt_path",
    )
    text = _read_text(path)
    if text:
        return text
    # legacy sase-shell spelling: pre-rename gates carry old filenames.
    legacy_path = _legacy_prompt_path(root, "original")
    return _read_text(legacy_path) if legacy_path else ""


def _plan_current_prompt(head_artifacts_dir: str) -> str:
    """Return the prompt used by this plan-turn's interrupted planner."""
    meta = _read_meta(head_artifacts_dir)
    path = _meta_get(
        meta, "plan_gate_turn_current_prompt_path", "plan_gate_turn_current_prompt_path"
    )
    text = _read_text(path)
    if text:
        return text
    legacy_path = _legacy_prompt_path(head_artifacts_dir, "current")
    return _read_text(legacy_path) if legacy_path else ""


def _plan_qa_rounds(head_artifacts_dir: str) -> list[QARound]:
    """Return the Q&A rounds recorded for this plan-turn chain."""
    for artifacts_dir in reversed(_plan_gate_turn_chain(head_artifacts_dir)):
        meta = _read_meta(artifacts_dir)
        path = _meta_get(
            meta, "plan_gate_turn_qa_rounds_path", "plan_gate_turn_qa_rounds_path"
        )
        data = _read_json_array(path)
        if data is None:
            legacy_path = _legacy_prompt_path(artifacts_dir, "qa_rounds")
            data = _read_json_array(legacy_path) if legacy_path else None
        if data is None:
            continue
        rounds = [_qa_round_from_json(item) for item in data]
        return [round_ for round_ in rounds if round_ is not None]
    return []


def _legacy_prompt_path(artifacts_dir: str, which: str) -> str | None:
    """Return the legacy plan-shell prompt path for *artifacts_dir*, if present."""
    # legacy sase-shell spelling
    names = {
        "original": "plan_gate_turn_original_prompt.md",
        "current": "plan_gate_turn_current_prompt.md",
        "qa_rounds": "plan_gate_turn_qa_rounds.json",
    }
    name = names.get(which)
    if name is None:
        return None
    candidate = str(Path(artifacts_dir) / name)
    return candidate if os.path.exists(candidate) else None


def _feedback_next_action(
    artifacts_dir: str,
    response: dict[str, Any],
    declared: str | None,
) -> str | None:
    original_prompt = _plan_original_prompt(artifacts_dir)
    feedback = _plan_feedback_bullets(artifacts_dir, head_response=response)
    if not original_prompt or not feedback:
        return declared
    from sase.axe.run_agent_helpers import assemble_feedback_replan_prompt

    try:
        from sase.plan_gate_decisions import feedback_rows_for_artifacts

        _rows = feedback_rows_for_artifacts(artifacts_dir, response)
    except Exception:
        _rows = []
    return assemble_feedback_replan_prompt(
        original_prompt,
        feedback,
        _plan_qa_rounds(artifacts_dir),
        _rows,
    )


def _accepted_tale_next_action(
    artifacts_dir: str,
    meta: dict[str, Any],
    plan_result: Any,
) -> str | None:
    ctx, state = _rebuild_exec_inputs(artifacts_dir, meta)
    from sase.axe.run_agent_exec_plan import record_workflow_metadata
    from sase.axe.run_agent_exec_plan_accept import prepare_accepted_plan_successor

    prepared = prepare_accepted_plan_successor(plan_result, ctx, state)
    if prepared.successor is None:
        raise RuntimeError(
            "approved tale successor preparation produced no coder prompt"
        )
    record_workflow_metadata(artifacts_dir, prepared.successor.relationships)
    _record_commit_expectation_request(artifacts_dir, prepared.successor.relationships)
    return prepared.successor.prompt


def _record_commit_expectation_request(
    artifacts_dir: str, relationships: Mapping[str, Any]
) -> None:
    """Keep an opted-out tale's launch request for the gate's coder launch."""
    from sase.axe.commit_expectation_stamp import COMMIT_EXPECTATION_REQUEST_FIELD

    request = relationships.get(COMMIT_EXPECTATION_REQUEST_FIELD)
    if not request:
        return
    from sase.axe.run_agent_helpers_artifacts import update_meta_field

    update_meta_field(artifacts_dir, COMMIT_EXPECTATION_REQUEST_FIELD, request)


def _rebuild_exec_inputs(
    artifacts_dir: str, meta: Mapping[str, Any]
) -> tuple[Any, Any]:
    from sase.axe.run_agent_exec_types import AgentExecContext, LoopState
    from sase.plan_chain import (
        AGENT_SESSION_KEY,
        AGENT_SESSION_SEPARATOR,
        PLAN_CHAIN_PLAN_SUFFIX,
        agent_session_base,
        agent_session_value,
    )

    source_agent = _str(
        _meta_get(
            meta,
            "plan_gate_turn_source_plan_agent_name",
            "plan_gate_turn_source_plan_agent_name",
        )
    )
    agent_name = _str(
        _meta_get(meta, "plan_gate_turn_agent_name", "plan_gate_turn_agent_name")
    )
    if agent_name is None and source_agent:
        agent_name = agent_session_base(source_agent) or source_agent

    source_artifacts_dir = (
        _str(
            _meta_get(
                meta,
                "plan_gate_turn_source_artifacts_dir",
                "plan_gate_turn_source_artifacts_dir",
            )
        )
        or artifacts_dir
    )
    source_role_suffix = (
        _str(
            _meta_get(
                meta,
                "plan_gate_turn_source_role_suffix",
                "plan_gate_turn_source_role_suffix",
            )
        )
        or PLAN_CHAIN_PLAN_SUFFIX
    )
    agent_meta = _meta_get(
        meta, "plan_gate_turn_agent_meta", "plan_gate_turn_agent_meta"
    )
    base_meta = dict(agent_meta) if isinstance(agent_meta, Mapping) else {}
    for key, new_key, legacy_key in (
        ("model", "plan_gate_turn_agent_model", "plan_gate_turn_agent_model"),
        (
            "llm_provider",
            "plan_gate_turn_agent_llm_provider",
            "plan_gate_turn_agent_llm_provider",
        ),
        (
            "vcs_provider",
            "plan_gate_turn_agent_vcs_provider",
            "plan_gate_turn_agent_vcs_provider",
        ),
    ):
        value = _meta_get(meta, new_key, legacy_key)
        if isinstance(value, str) and value:
            base_meta.setdefault(key, value)
    # A planner launched into an existing session (``<session>--1``) records
    # its own member name as the runner name. The session-name helpers need
    # the recorded agent session to compose on ``<session>``; fall back to the
    # gate's own lane if the snapshot predates that field.
    gate_lane = _str(agent_session_value(meta))
    if (
        agent_name
        and gate_lane
        and _str(agent_session_value(base_meta)) is None
        and agent_name.startswith(f"{gate_lane}{AGENT_SESSION_SEPARATOR}")
    ):
        base_meta[AGENT_SESSION_KEY] = gate_lane

    ctx = AgentExecContext(
        cl_name=_str(meta.get("patch_name")) or _str(meta.get("changespec_name")) or "",
        project_file=_str(
            _meta_get(
                meta, "plan_gate_turn_project_file", "plan_gate_turn_project_file"
            )
        )
        or "",
        workspace_dir=_str(
            _meta_get(
                meta, "plan_gate_turn_workspace_dir", "plan_gate_turn_workspace_dir"
            )
        )
        or os.getcwd(),
        output_path=_str(
            _meta_get(meta, "plan_gate_turn_output_path", "plan_gate_turn_output_path")
        )
        or "",
        workspace_num=_int(
            _meta_get(
                meta, "plan_gate_turn_workspace_num", "plan_gate_turn_workspace_num"
            )
        )
        or 0,
        timestamp=_str(
            _meta_get(meta, "plan_gate_turn_timestamp", "plan_gate_turn_timestamp")
        )
        or "",
        update_target="",
        project_name=_str(
            _meta_get(
                meta, "plan_gate_turn_project_name", "plan_gate_turn_project_name"
            )
        )
        or "",
        is_home_mode=bool(
            _meta_get(
                meta, "plan_gate_turn_is_home_mode", "plan_gate_turn_is_home_mode"
            )
            or False
        ),
        artifacts_dir=source_artifacts_dir,
        artifacts_timestamp=_str(
            _meta_get(
                meta,
                "plan_gate_turn_artifacts_timestamp",
                "plan_gate_turn_artifacts_timestamp",
            )
        )
        or "",
        vcs_tag=_str(
            _meta_get(meta, "plan_gate_turn_vcs_tag", "plan_gate_turn_vcs_tag")
        ),
        agent_name=agent_name,
        agent_model=_str(
            _meta_get(meta, "plan_gate_turn_agent_model", "plan_gate_turn_agent_model")
        ),
        agent_llm_provider=_str(
            _meta_get(
                meta,
                "plan_gate_turn_agent_llm_provider",
                "plan_gate_turn_agent_llm_provider",
            )
        ),
        agent_vcs_provider=_str(
            _meta_get(
                meta,
                "plan_gate_turn_agent_vcs_provider",
                "plan_gate_turn_agent_vcs_provider",
            )
        ),
        agent_hidden=False,
        agent_meta=base_meta,
        local_macros={},
        multi_agent_prompt_file=_str(
            _meta_get(
                meta,
                "plan_gate_turn_multi_agent_prompt_file",
                "plan_gate_turn_multi_agent_prompt_file",
            )
        ),
    )
    state = LoopState(
        current_prompt=_plan_current_prompt(artifacts_dir)
        or _plan_original_prompt(artifacts_dir),
        current_role_suffix=source_role_suffix,
        current_artifacts_dir=artifacts_dir,
        loop_outcome="",
        sdd_spec_path=_str(
            _meta_get(
                meta, "plan_gate_turn_sdd_spec_path", "plan_gate_turn_sdd_spec_path"
            )
        ),
        original_prompt=_plan_original_prompt(artifacts_dir),
        qa_rounds=_plan_qa_rounds(artifacts_dir),
        feedback_bullets=_plan_feedback_bullets(artifacts_dir),
        feedback_round=_int(
            _meta_get(
                meta, "plan_gate_turn_feedback_round", "plan_gate_turn_feedback_round"
            )
        )
        or 0,
    )
    return ctx, state


def _plan_gate_turn_chain(head_artifacts_dir: str) -> tuple[str, ...]:
    chain: list[str] = []
    seen: set[str] = set()
    current: str | None = head_artifacts_dir
    while current is not None and current not in seen and len(chain) < _MAX_CHAIN_LINKS:
        chain.append(current)
        seen.add(current)
        meta = _read_meta(current)
        prev = _meta_get(
            meta,
            "plan_gate_turn_prev_artifacts_dir",
            "plan_gate_turn_prev_artifacts_dir",
        )
        current = prev if isinstance(prev, str) and prev else None
    chain.reverse()
    return tuple(chain)


def _qa_round_from_json(value: object) -> QARound | None:
    if not isinstance(value, Mapping):
        return None
    questions = value.get("questions")
    answers = value.get("answers")
    global_note = value.get("global_note")
    if not isinstance(questions, list) or not isinstance(answers, list):
        return None
    return QARound(
        questions=[item for item in questions if isinstance(item, dict)],
        answers=[item for item in answers if isinstance(item, dict)],
        global_note=global_note if isinstance(global_note, str) else None,
    )


def _read_meta(artifacts_dir: str) -> dict[str, Any]:
    return _read_json_object(os.path.join(artifacts_dir, "agent_meta.json")) or {}


def _read_json_object(path: str | Path) -> dict[str, Any] | None:
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
    except (FileNotFoundError, json.JSONDecodeError, OSError):
        return None
    return data if isinstance(data, dict) else None


def _read_json_array(path: object) -> list[Any] | None:
    if not isinstance(path, str) or not path:
        return None
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
    except (FileNotFoundError, json.JSONDecodeError, OSError):
        return None
    return data if isinstance(data, list) else None


def _read_text(path: object) -> str:
    if not isinstance(path, str) or not path:
        return ""
    try:
        return Path(path).read_text(encoding="utf-8")
    except OSError:
        return ""


def _str(value: object) -> str | None:
    return value if isinstance(value, str) and value else None


def _int(value: object) -> int | None:
    if isinstance(value, int) and not isinstance(value, bool):
        return value
    if isinstance(value, str) and value:
        try:
            return int(value)
        except ValueError:
            return None
    return None


__all__ = [
    "plan_next_action",
    "plan_result_from_gate_creation",
]
