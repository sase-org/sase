"""Tiered command-backed plan approval gates.

This module is the public entry point for plan gate specs; command
execution, tier metadata, and response translation live in the sibling
``_plan_gate_*`` modules and are re-exported here.
"""

from __future__ import annotations

import json
import os
import time
from collections.abc import Mapping
from pathlib import Path
from typing import TYPE_CHECKING, Any, cast, get_args

from sase._plan_approval_protocol import EpicLaunchMode
from sase.env_contracts import provider_project_dir_from_env
from sase.sdd.plan_tiers import is_multi_phase_tier
from sase.notification_gates.models import GateError

from ._plan_gate_command import execute_plan_gate_command, plan_gate_command_script
from ._plan_gate_envelope import (
    original_plan_file_for_resource,
    original_plan_file_from_bundle,
    plan_context_from_envelope,
    translate_plan_gate_response,
)
from ._plan_gate_metadata import (
    effective_plan_auto_argument,
    plan_auto_covers_tier,
    recorded_auto_covers_plan,
    plan_gate_edit_operation,
    plan_gate_option_icon,
    plan_gate_option_ids,
    plan_gate_option_label,
    plan_gate_query,
    validate_plan_auto_argument,
)
from ._plan_gate_shared import (
    PLAN_APPROVE_OPTION_ID,
    PLAN_COMMIT_OPTION_ID,
    PLAN_CONTINUATION_MODE,
    PLAN_EDIT_OPERATION_ID,
    PLAN_FEEDBACK_OPTION_ID,
    PLAN_GATE_CAPACITY_SCHEMA,
    PLAN_GATE_URGENCY_SCHEMA,
    PLAN_REJECT_OPTION_ID,
    PLAN_RESOURCE_PATH,
    PlanGateTier,
    TALE_PLAN_SUBMIT_GROUP,
    authored_tier_from_payload,
)

_LIVE_AUTO_POLICY = object()
_WEIGHT_SCHEMA = {"type": "number", "minimum": 0}
_TALE_CAPACITY_SCHEMA = {**PLAN_GATE_CAPACITY_SCHEMA, "minimum": 1}

if TYPE_CHECKING:
    from sase.sdd.plan_validate import PlanValidationResult


def build_plan_approval_gate_spec(
    plan_file: str | Path,
    session_id: str,
    *,
    auto_enabled: bool = False,
    auto_argument: str | None = None,
    agent_name: str | None = None,
    agent_model: str | None = None,
    agent_llm_provider: str | None = None,
    agent_reasoning_effort: str | None = None,
    agent_runtime: str | None = None,
    agent_vcs_tag: str | None = None,
    auto_policy_snapshot: Mapping[str, Any] | None | object = _LIVE_AUTO_POLICY,
    creator_context: Mapping[str, Any] | None = None,
    request_timestamp: float | None = None,
    asker_rank: Mapping[str, Any] | None = None,
    escalation_unavailable: str | None = None,
    forward_category: str | None = None,
) -> dict[str, Any]:
    """Return the validated neutral plan gate request before creation."""
    plan_path = Path(plan_file).expanduser()
    from sase.sdd.plan_tiers import read_plan_tier

    tier = read_plan_tier(plan_path)
    if tier not in {"tale", "epic", "legend"}:
        raise GateError(
            "invalid_plan_tier",
            str(plan_path),
            "plan frontmatter must declare tier: tale, tier: epic, or tier: legend",
        )

    typed_tier = cast(PlanGateTier, tier)
    # Cross-tier and invalid arguments are decided by core ``evaluate()``
    # at gate creation, never parked here: a cross-tier argument asks,
    # and an unknown spelling stays an ``invalid_auto_argument`` error.
    from sase.plan_approval_actions import require_plan_approval_validation

    validation = require_plan_approval_validation(plan_path, typed_tier)
    return _build_plan_gate_spec(
        plan_path,
        session_id,
        tier=typed_tier,
        validation=validation,
        auto_enabled=auto_enabled,
        auto_argument=auto_argument,
        agent_name=agent_name,
        agent_model=agent_model,
        agent_llm_provider=agent_llm_provider,
        agent_reasoning_effort=agent_reasoning_effort,
        agent_runtime=agent_runtime,
        agent_vcs_tag=agent_vcs_tag,
        auto_policy_snapshot=auto_policy_snapshot,
        creator_context=creator_context,
        request_timestamp=request_timestamp,
        asker_rank=asker_rank,
        escalation_unavailable=escalation_unavailable,
        forward_category=forward_category,
    )


def _build_plan_gate_spec(
    plan_file: Path,
    session_id: str,
    *,
    tier: PlanGateTier,
    validation: PlanValidationResult,
    auto_enabled: bool,
    auto_argument: str | None,
    agent_name: str | None,
    agent_model: str | None,
    agent_llm_provider: str | None,
    agent_reasoning_effort: str | None = None,
    agent_runtime: str | None,
    agent_vcs_tag: str | None,
    auto_policy_snapshot: Mapping[str, Any] | None | object = _LIVE_AUTO_POLICY,
    creator_context: Mapping[str, Any] | None = None,
    request_timestamp: float | None = None,
    asker_rank: Mapping[str, Any] | None = None,
    escalation_unavailable: str | None = None,
    forward_category: str | None = None,
) -> dict[str, Any]:
    """Build the only request shape accepted by the plan adapters."""
    action_data = _plan_action_data(
        original_plan_file=str(plan_file),
        session_id=session_id,
        agent_name=agent_name,
        agent_model=agent_model,
        agent_llm_provider=agent_llm_provider,
        agent_reasoning_effort=agent_reasoning_effort,
        agent_runtime=agent_runtime,
        agent_vcs_tag=agent_vcs_tag,
        creator_context=creator_context,
        asker_rank=asker_rank,
        escalation_unavailable=escalation_unavailable,
        forward_category=forward_category,
    )
    from sase.sdd.plan_summary import encode_plan_counts, plan_counts_summary

    counts_summary = plan_counts_summary(validation, tier=tier)
    if counts_summary is not None:
        action_data.update(encode_plan_counts(counts_summary))
    option_ids = plan_gate_option_ids(tier)
    plan_name = plan_file.name
    from sase.sdd.plan_decisions import (
        build_definitions,
        compile_input_properties,
        count_memory,
    )

    has_decisions = bool(getattr(getattr(validation, "plan", None), "decisions", ()))
    definitions: list[dict[str, Any]] = []
    decision_properties: dict[str, dict[str, Any]] = {}
    if has_decisions:
        raw_artifacts_dir = (
            creator_context.get("artifacts_dir")
            if creator_context is not None
            else os.environ.get("SASE_ARTIFACTS_DIR")
        )
        artifacts_dir = (
            str(raw_artifacts_dir) if isinstance(raw_artifacts_dir, str) else ""
        )
        try:
            definitions = build_definitions(validation, artifacts_dir)
        except GateError:
            raise
        except Exception as exc:
            raise GateError(
                "decision-payload-failed",
                str(plan_file),
                f"plan decisions failed to resolve: {exc}",
            ) from exc
        decision_properties = compile_input_properties(definitions)
    if tier == "legend":
        ready_note = "Legend ready for review: "
    elif tier == "epic":
        ready_note = "Epic ready for review: "
    else:
        ready_note = "Tale ready for review: "
    notes = [ready_note + plan_name]
    if definitions:
        total = len(definitions)
        memos = count_memory(definitions)
        noun = "decision" if total == 1 else "decisions"
        notes.append(f"{total} {noun} · 🧠 {memos}")
    payload: dict[str, Any] = {
        "authored_tier": tier,
        "original_plan_file": str(plan_file),
        "plan_resource": PLAN_RESOURCE_PATH,
        "session_id": session_id,
        "timestamp": request_timestamp
        if request_timestamp is not None
        else time.time(),
    }
    if definitions:
        payload["decisions"] = definitions
    return {
        "schema_version": 3,
        "kind": "plan" if tier == "tale" else "epic_plan",
        "request_id": session_id,
        "producer": {
            key: value
            for key, value in {
                "agent_name": agent_name,
                "agent_model": agent_model,
                "agent_llm_provider": agent_llm_provider,
                "agent_runtime": agent_runtime,
                "agent_vcs_tag": agent_vcs_tag,
                "artifacts_dir": (
                    creator_context.get("artifacts_dir")
                    if creator_context is not None
                    else os.environ.get("SASE_ARTIFACTS_DIR")
                ),
            }.items()
            if value
        },
        "continuation_mode": PLAN_CONTINUATION_MODE,
        "payload": payload,
        "presentation": {
            "notes": notes,
            "tags": [
                "legend" if tier == "legend" else ("epic" if tier == "epic" else "plan")
            ],
            "files": [PLAN_RESOURCE_PATH],
            "action_data": action_data,
        },
        "query": plan_gate_query(tier),
        "primary_branch": (
            [PLAN_APPROVE_OPTION_ID]
            if is_multi_phase_tier(tier)
            else [PLAN_APPROVE_OPTION_ID, PLAN_COMMIT_OPTION_ID]
        ),
        "options": [
            _plan_gate_option(
                option_id, tier=tier, decision_properties=decision_properties or None
            )
            for option_id in option_ids
        ],
        "groups": ([TALE_PLAN_SUBMIT_GROUP.to_dict()] if tier == "tale" else []),
        "operations": [plan_gate_edit_operation(tier)],
        "resources": [
            {
                "path": PLAN_RESOURCE_PATH,
                "role": "editable",
                "source": str(plan_file),
            },
            *[
                {
                    "path": f"commands/{option_id}",
                    "role": "command",
                    "content": plan_gate_command_script(option_id),
                }
                for option_id in option_ids
            ],
        ],
        "auto": _plan_gate_auto_block(
            auto_enabled=auto_enabled,
            auto_argument=auto_argument,
            auto_policy_snapshot=auto_policy_snapshot,
        ),
    }


def _plan_gate_auto_block(
    *,
    auto_enabled: bool,
    auto_argument: str | None,
    auto_policy_snapshot: Mapping[str, Any] | None | object = _LIVE_AUTO_POLICY,
) -> dict[str, Any]:
    """Return the plan gate ``auto`` block with the creator's record.

    The live record snapshot is what the gate service evaluates; a
    hand-built spec without one falls back to the legacy
    ``enabled``/``argument`` translation there. ``enabled`` means a
    non-manual profile: a manual live record normalizes the block to
    manual here so the parked gate reads exactly as today.
    """
    block: dict[str, Any] = {"enabled": auto_enabled, "argument": auto_argument}
    if auto_policy_snapshot is _LIVE_AUTO_POLICY:
        from sase.autonomy.record import live_record

        try:
            record = live_record(os.environ.get("SASE_ARTIFACTS_DIR") or "")
        except Exception:
            record = None
    else:
        record = (
            dict(auto_policy_snapshot)
            if isinstance(auto_policy_snapshot, Mapping)
            else None
        )
    if record is not None:
        block["policy"] = record
        if record.get("profile") == "manual":
            block["enabled"] = False
            block["argument"] = None
    return block


def _plan_action_data(
    *,
    original_plan_file: str,
    session_id: str,
    agent_name: str | None,
    agent_model: str | None,
    agent_llm_provider: str | None,
    agent_reasoning_effort: str | None = None,
    agent_runtime: str | None,
    agent_vcs_tag: str | None,
    creator_context: Mapping[str, Any] | None = None,
    asker_rank: Mapping[str, Any] | None = None,
    escalation_unavailable: str | None = None,
    forward_category: str | None = None,
) -> dict[str, str]:
    values: dict[str, Any] = {
        "original_plan_file": original_plan_file,
        "session_id": session_id,
        "project_dir": (
            creator_context.get("project_dir")
            if creator_context is not None
            else provider_project_dir_from_env()
        ),
        "artifacts_dir": os.environ.get("SASE_ARTIFACTS_DIR"),
        "agent_cl_name": os.environ.get("SASE_AGENT_CL_NAME"),
        "agent_project_file": os.environ.get("SASE_AGENT_PROJECT_FILE"),
        "agent_timestamp": os.environ.get("SASE_AGENT_TIMESTAMP"),
        "agent_root_timestamp": os.environ.get("SASE_AGENT_ROOT_TIMESTAMP"),
        "agent_name": agent_name,
        "model": agent_model,
        "llm_provider": agent_llm_provider,
        "reasoning_effort": agent_reasoning_effort,
        "runtime": agent_runtime,
        "agent_vcs_tag": agent_vcs_tag,
    }
    if creator_context is not None:
        for key in (
            "artifacts_dir",
            "agent_cl_name",
            "agent_project_file",
            "agent_timestamp",
            "agent_root_timestamp",
        ):
            values[key] = creator_context.get(key)
    if isinstance(asker_rank, Mapping):
        digest = asker_rank.get("policy_digest")
        if isinstance(digest, str) and digest:
            values["asker_policy_digest"] = digest
        rung = asker_rank.get("rung")
        if isinstance(rung, str) and rung:
            values["asker_rung"] = rung
        try:
            values["asker_rank"] = json.dumps(dict(asker_rank), sort_keys=True)
        except TypeError:
            pass
    if isinstance(escalation_unavailable, str) and escalation_unavailable:
        values["escalation_unavailable"] = escalation_unavailable
    if isinstance(forward_category, str) and forward_category:
        values["forward_category"] = forward_category
    return {
        key: value for key, value in values.items() if isinstance(value, str) and value
    }


def _plan_gate_option(
    option_id: str,
    *,
    tier: PlanGateTier,
    decision_properties: dict[str, dict[str, Any]] | None = None,
) -> dict[str, Any]:
    return {
        "id": option_id,
        "label": plan_gate_option_label(option_id, tier=tier),
        "icon": plan_gate_option_icon(option_id, tier=tier),
        "default_selected": True,
        "command": {"argv": [f"commands/{option_id}"]},
        "input_schema": _plan_input_schema(
            option_id, tier=tier, decision_properties=decision_properties
        ),
        "result_schema": _plan_result_schema(
            option_id, tier=tier, decision_properties=decision_properties
        ),
        "feedback": (
            "required" if option_id == PLAN_FEEDBACK_OPTION_ID else "disabled"
        ),
    }


def _decision_options_for_input(option_id: str, *, tier: PlanGateTier) -> bool:
    """Return whether *option_id* carries ``decision_*`` raw properties."""
    if tier == "tale":
        return option_id in {
            PLAN_APPROVE_OPTION_ID,
            PLAN_COMMIT_OPTION_ID,
            PLAN_FEEDBACK_OPTION_ID,
        }
    return option_id in {PLAN_APPROVE_OPTION_ID, PLAN_FEEDBACK_OPTION_ID}


def _plan_input_schema(
    option_id: str,
    *,
    tier: PlanGateTier,
    decision_properties: dict[str, dict[str, Any]] | None = None,
) -> dict[str, Any]:
    if option_id == PLAN_FEEDBACK_OPTION_ID:
        properties: dict[str, Any] = {"feedback": {"type": "string", "minLength": 1}}
        if decision_properties and _decision_options_for_input(option_id, tier=tier):
            properties.update(decision_properties)
        return {
            "type": "object",
            "required": ["feedback"],
            "properties": properties,
            "additionalProperties": False,
        }
    properties = {}
    if tier == "tale" and option_id in {
        PLAN_APPROVE_OPTION_ID,
        PLAN_COMMIT_OPTION_ID,
    }:
        # Every selected option receives the same input. Both AND-group members
        # therefore admit the coder fields even though only approve consumes them.
        properties.update(
            {
                "coder_prompt": {"type": "string"},
                "coder_model": {"type": "string"},
                "capacity": dict(_TALE_CAPACITY_SCHEMA),
                "weight": dict(_WEIGHT_SCHEMA),
                "urgency": dict(PLAN_GATE_URGENCY_SCHEMA),
                "wait": {"type": "string"},
            }
        )
    if is_multi_phase_tier(tier) and option_id == PLAN_APPROVE_OPTION_ID:
        # Mirror EpicLaunchMode exactly; a schema narrower than the domain type
        # rejects submissions the responder and prepare_epic_launch both accept.
        # Legends ride the shared EpicApproval transport, so they offer the
        # same launch controls as epics.
        properties["epic_launch_mode"] = {"enum": list(get_args(EpicLaunchMode))}
        properties["wait"] = {"type": "string"}
        properties["capacity"] = dict(PLAN_GATE_CAPACITY_SCHEMA)
        properties["weight"] = dict(_WEIGHT_SCHEMA)
        properties["urgency"] = dict(PLAN_GATE_URGENCY_SCHEMA)
    if decision_properties and _decision_options_for_input(option_id, tier=tier):
        properties.update(decision_properties)
    return {
        "type": "object",
        "properties": properties,
        "additionalProperties": False,
    }


def _plan_result_schema(
    option_id: str,
    *,
    tier: PlanGateTier,
    decision_properties: dict[str, dict[str, Any]] | None = None,
) -> dict[str, Any]:
    if option_id in {PLAN_REJECT_OPTION_ID, PLAN_FEEDBACK_OPTION_ID}:
        properties: dict[str, Any] = {"action": {"const": "reject"}}
        required = ["action"]
        if option_id == PLAN_FEEDBACK_OPTION_ID:
            properties["feedback"] = {"type": "string", "minLength": 1}
            required.append("feedback")
        else:
            properties["feedback"] = {"type": "string"}
        return {
            "type": "object",
            "required": required,
            "properties": properties,
            "additionalProperties": False,
        }
    if tier == "legend":
        action = "legend"
    elif tier == "epic":
        action = "epic"
    else:
        action = "approve"
    approve_properties: dict[str, Any] = {
        "action": {"const": action},
        "commit_plan": {"type": "boolean"},
        "run_coder": {"type": "boolean"},
        "coder_prompt": {"type": "string"},
        "coder_model": {"type": "string"},
        "weight": dict(_WEIGHT_SCHEMA),
        "urgency": dict(PLAN_GATE_URGENCY_SCHEMA),
        "capacity": dict(
            _TALE_CAPACITY_SCHEMA if tier == "tale" else PLAN_GATE_CAPACITY_SCHEMA
        ),
        "epic_launch_owner": {"const": "host"},
        "wait_agents": {"type": "array", "items": {"type": "string"}},
        "wait_beads": {"type": "array", "items": {"type": "string"}},
        "wait_hoods": {"type": "array", "items": {"type": "string"}},
        "wait_turn_agents": {"type": "array", "items": {"type": "string"}},
    }
    required = ["action", "commit_plan", "run_coder"]
    if decision_properties and option_id in {
        PLAN_APPROVE_OPTION_ID,
        PLAN_COMMIT_OPTION_ID,
    }:
        decisions_props = {
            key.removeprefix("decision_"): schema
            for key, schema in decision_properties.items()
        }
        approve_properties["decisions"] = {
            "type": "object",
            "required": sorted(decisions_props.keys()),
            "properties": decisions_props,
            "additionalProperties": False,
        }
        required.append("decisions")
    return {
        "type": "object",
        "required": required,
        "properties": approve_properties,
        "additionalProperties": False,
    }


__all__ = [
    "authored_tier_from_payload",
    "PLAN_APPROVE_OPTION_ID",
    "PLAN_COMMIT_OPTION_ID",
    "PLAN_CONTINUATION_MODE",
    "PLAN_EDIT_OPERATION_ID",
    "PLAN_FEEDBACK_OPTION_ID",
    "PLAN_GATE_CAPACITY_SCHEMA",
    "PLAN_REJECT_OPTION_ID",
    "PLAN_RESOURCE_PATH",
    "build_plan_approval_gate_spec",
    "execute_plan_gate_command",
    "original_plan_file_for_resource",
    "original_plan_file_from_bundle",
    "plan_context_from_envelope",
    "plan_gate_command_script",
    "plan_gate_edit_operation",
    "plan_gate_option_icon",
    "plan_gate_option_label",
    "plan_gate_option_ids",
    "plan_gate_query",
    "effective_plan_auto_argument",
    "plan_auto_covers_tier",
    "recorded_auto_covers_plan",
    "validate_plan_auto_argument",
    "translate_plan_gate_response",
]
