"""Read-only checks for reopening a held plan or question from frozen inputs."""

from __future__ import annotations

import math
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from sase.agent._staged_handoff_approval import read_staged_approval_context
from sase.agent.held_plan import present, undecided_plan
from sase.agent.staged_handoff import (
    StagedHandoffError,
    read_recovery_context,
    read_staged_handoff_response,
    staged_response_is_partial,
)
from sase.axe._run_agent_exec_staged_recovery_shared import read_run_metadata
from sase.gate_turn.models import GateTurnRecord
from sase.notification_gates.model_results import GateCreationResult
from sase.plan_chain import agent_session_value
from sase.turns.settlement import project_name_from_artifacts_dir


@dataclass(frozen=True)
class HeldApproval:
    approval: dict[str, Any]
    response: str
    member: GateTurnRecord | None
    reclaim: bool


def _require(condition: object, reason: str) -> None:
    if not condition:
        raise StagedHandoffError(reason)


def _rounds_valid(rounds: Any) -> bool:
    return isinstance(rounds, list) and all(
        isinstance(item, dict)
        and all(
            isinstance(item.get(key), list)
            and all(isinstance(row, dict) for row in item[key])
            for key in ("questions", "answers")
        )
        and (item.get("global_note") is None or isinstance(item["global_note"], str))
        for item in rounds
    )


def _validate_snapshot(
    origin: str, meta: Mapping[str, Any], approval: Mapping[str, Any]
) -> None:
    """The creator can be a review member of a different, root execution."""
    from sase.agent._agent_session_promotion import (
        is_exact_agent_session_root_promotion,
    )
    from sase.core.agent_artifact_paths import parse_agent_artifact_path
    from sase.workflows.utils import get_project_file_path

    creator, execution = approval["creator"], approval["execution"]
    project = project_name_from_artifacts_dir(origin)
    name = meta.get("name")
    lane = agent_session_value(meta) or name
    timestamp = approval["request_timestamp"]
    _require(
        type(timestamp) in (int, float) and math.isfinite(timestamp) and timestamp > 0,
        "invalid request timestamp",
    )
    _require(
        project and project == execution.get("project_name"), "wrong approval project"
    )
    _require(
        isinstance(name, str)
        and name
        and creator.get("artifacts_dir") == origin
        and (
            creator.get("agent_name") == name
            or (
                creator.get("agent_name") == lane
                and is_exact_agent_session_root_promotion(name, lane, meta)
            )
        ),
        "wrong approval creator",
    )
    _require(
        execution.get("agent_name") in (lane, name)
        or str(execution.get("agent_name") or "").startswith(f"{lane}--"),
        "wrong runner session",
    )
    for key in (
        "cl_name",
        "project_file",
        "workspace_dir",
        "timestamp",
        "artifacts_timestamp",
        "artifacts_dir",
        "current_prompt",
        "original_prompt",
    ):
        _require(
            isinstance(execution.get(key), str) and execution[key].strip(),
            f"missing approval {key}",
        )
    for key in ("current_role_suffix", "question_base_prompt", "output_path"):
        _require(isinstance(execution.get(key), str), f"invalid approval {key}")
    for key in (
        "agent_model",
        "agent_llm_provider",
        "agent_vcs_provider",
        "vcs_tag",
        "authored_local_request",
        "initial_authored_local_request",
        "question_base_authored_request",
        "sdd_spec_path",
        "question_gate_artifacts_dir",
        "plan_gate_artifacts_dir",
    ):
        _require(
            execution.get(key) is None or isinstance(execution[key], str),
            f"invalid approval {key}",
        )
    _require(
        type(execution.get("feedback_round")) is int
        and execution["feedback_round"] >= 0
        and _rounds_valid(execution.get("qa_rounds")),
        "invalid approval conversation",
    )
    for key in ("feedback_bullets", "saved_chat_paths"):
        _require(isinstance(execution.get(key), list), "invalid approval history")
    _require(
        all(isinstance(line, str) for line in execution["feedback_bullets"])
        and all(
            isinstance(pair, list)
            and len(pair) == 2
            and all(isinstance(item, str) for item in pair)
            for pair in execution["saved_chat_paths"]
        ),
        "invalid approval history",
    )
    root = Path(execution["artifacts_dir"])
    root_stamp = creator.get("agent_root_timestamp")
    runner_path = parse_agent_artifact_path(root)
    member_path = parse_agent_artifact_path(origin)
    _require(
        runner_path is not None
        and member_path is not None
        and runner_path.project_name == member_path.project_name == project
        and runner_path.workflow_dir_name == member_path.workflow_dir_name
        and root.name == execution["artifacts_timestamp"]
        and root_stamp in (execution["timestamp"], root.name),
        "invalid root runner identity",
    )
    _require(
        creator.get("agent_project_file") == execution["project_file"]
        and creator.get("agent_cl_name") == execution["cl_name"],
        "conflicting creator context",
    )
    _require(
        execution["project_file"] == get_project_file_path(execution["project_name"]),
        "wrong project file",
    )
    number = execution.get("workspace_num")
    _require(
        type(number) is int and number >= 0 and number == meta.get("workspace_num"),
        "wrong workspace number",
    )
    workspace = Path(execution["workspace_dir"])
    _require(
        workspace.is_absolute()
        and workspace.is_dir()
        and str(workspace) == meta.get("workspace_dir"),
        "wrong workspace directory",
    )
    if approval["kind"] == "questions":
        questions = approval["questions"]
        _require(
            isinstance(questions.get("base_prompt"), str)
            and questions["base_prompt"].strip()
            and _rounds_valid(questions.get("prior_rounds")),
            "invalid question context",
        )
        parent = questions.get("parent_artifacts_dir")
        if parent is not None:
            _require(
                isinstance(parent, str)
                and project_name_from_artifacts_dir(parent) == project,
                "invalid question parent",
            )
            parent_meta = read_run_metadata(parent)
            _require(
                parent_meta.get("gate_kind") == "question"
                and agent_session_value(parent_meta) == lane,
                "wrong question chain",
            )


def _workspace_claim(
    execution: Mapping[str, Any], pid: int, timestamp: str, *, gate: bool
) -> bool:
    """Return True only for a verified release that can be reclaimed."""
    from sase.core.agent_launch_claims import list_workspace_claims_from_content
    from sase.gate_turn.claims import GATE_WORKSPACE_CLAIM_WORKFLOW
    from sase.workspace_provider.lookup import peek_workspace_checkout_dir

    number = execution["workspace_num"]
    if not number:
        return False
    project_file = execution["project_file"]
    checkout = peek_workspace_checkout_dir(project_file, number)
    _require(
        checkout and Path(checkout).samefile(execution["workspace_dir"]),
        "workspace location is uncertain",
    )
    claims = [
        c
        for c in list_workspace_claims_from_content(
            Path(project_file).read_text(encoding="utf-8")
        )
        if c.workspace_num == number
    ]
    if claims or gate:
        _require(
            len(claims) == 1
            and claims[0].pid == pid
            and claims[0].artifacts_timestamp == timestamp
            and claims[0].cl_name == execution["cl_name"]
            and (not gate or claims[0].workflow == GATE_WORKSPACE_CLAIM_WORKFLOW),
            "workspace claim is missing or has changed owners",
        )
        return False

    from sase.logs.workspace_claim_ledger import read_ledger_records

    history = read_ledger_records(
        project_file=project_file, workspace_num=number, strict=True
    )
    latest: dict[str, Any] = next(
        (item for item in reversed(history) if item.get("success")), {}
    )
    before = latest.get("before") or []
    _require(
        latest.get("operation") == "release"
        and latest.get("after") == []
        and len(before) == 1
        and before[0].get("pid") == pid
        and before[0].get("artifacts_timestamp") == timestamp
        and before[0].get("cl_name") == execution["cl_name"],
        "no proof of release by the original runner",
    )
    require_clean_workspace(execution["workspace_dir"])
    return True


def require_clean_workspace(workspace: str) -> None:
    """Positive VCS evidence is required both before and after reclaim."""
    from sase.vcs_provider import get_vcs_provider

    ok, dirty = get_vcs_provider(workspace).has_local_changes(workspace)
    _require(ok and dirty == "false", "released workspace is not proven clean")


def verify_gate(
    origin: str,
    stage: Mapping[str, Any],
    approval: Mapping[str, Any],
    member: GateTurnRecord,
) -> GateCreationResult:
    """Prove ownership and non-settlement without replaying gate creation."""
    from sase.notification_gates.decision import DECISION_RECEIPT_FILENAME
    from sase.notification_gates.durability import read_json_object
    from sase.notification_gates.hashing import load_and_verify_bundle
    from sase.notification_gates.paths import bundle_paths

    meta = read_run_metadata(origin)
    gate_meta = read_run_metadata(member.artifacts_dir)
    execution = approval["execution"]
    session_id = approval["session_id"]
    paths = bundle_paths(member.kind, session_id)
    _require(
        member.project_name == execution["project_name"]
        and member.gate_id == session_id
        and member.creator_agent == meta["name"]
        and member.lane == agent_session_value(meta)
        and gate_meta.get("parent_timestamp") == Path(origin).name
        and gate_meta.get("name") == member.member_agent_name
        and gate_meta.get("gate_id") == session_id,
        "gate belongs to a different creator",
    )
    _require(
        member.gate_state == "pending"
        and gate_meta.get("gate_state") == "pending"
        and not member.has_execution_failure
        and not present(Path(member.artifacts_dir) / "done.json")
        and not any(
            present(p)
            for p in (
                paths.response,
                paths.cancellation,
                paths.root / DECISION_RECEIPT_FILENAME,
            )
        ),
        "gate is answered, stopped or no longer pending",
    )
    _require(
        member.bundle_path == str(paths.root)
        and member.workspace_policy == "inherit"
        and gate_meta.get("workspace_num") == execution["workspace_num"]
        and gate_meta.get("workspace_dir") == execution["workspace_dir"],
        "invalid gate bundle or workspace",
    )
    envelope, _ = load_and_verify_bundle(paths.root)
    creation = GateCreationResult.from_mapping(read_json_object(paths.creation_result))
    payload = envelope["payload"]
    _require(
        creation.request_id
        == session_id
        == envelope["request_id"]
        == payload["session_id"]
        and creation.kind == member.kind == envelope["kind"]
        and creation.bundle_path == paths.root
        and creation.request_path == paths.request
        and creation.response_path == paths.response
        and creation.hashes.get("request")
        == member.request_fingerprint
        == envelope["hashes"]["request"]
        and creation.auto_resolution.get("state") != "resolved"
        and envelope["producer"].get("artifacts_dir") == origin
        and payload["timestamp"] == approval["request_timestamp"],
        "gate request conflicts with the frozen approval",
    )
    if stage["kind"] == "plan":
        _require(
            member.kind in ("plan", "epic_plan")
            and payload.get("original_plan_file") == stage["payload"]["plan_file"],
            "gate references another plan",
        )
    else:
        from sase.core.question_copy_facade import normalize_questions_copy

        _require(
            member.kind == "question"
            and payload.get("questions")
            == normalize_questions_copy(stage["payload"]["questions"]),
            "gate references different questions",
        )
    _workspace_claim(execution, meta["pid"], member.timestamp, gate=True)
    return creation


def check_workspace(
    approval: Mapping[str, Any], pid: int, member: str | None = None
) -> bool:
    stamp = Path(member).name if member else approval["creator"]["agent_root_timestamp"]
    return _workspace_claim(approval["execution"], pid, stamp, gate=member is not None)


def inspect_approval(origin: str, stage: Mapping[str, Any]) -> HeldApproval:
    """Read all frozen inputs before promotion, metadata writes or publication."""
    from sase.gate_turn.store import find_gate_turn_by_gate_id
    from sase.notification_gates.paths import bundle_paths

    stage_id, kind = stage["staged_id"], stage["kind"]
    meta = read_run_metadata(origin)
    approval = read_staged_approval_context(origin, staged_id=stage_id, kind=kind)
    if approval is None:
        raise StagedHandoffError("missing frozen approval context")
    _validate_snapshot(origin, meta, approval)
    recovery = read_recovery_context(origin, staged_id=stage_id)
    if recovery is not None:
        _require(
            recovery["origin_artifacts_dir"] == origin
            and recovery["kind"] == kind
            and recovery["origin_agent"]
            in (
                meta["name"],
                approval["creator"]["agent_name"],
                approval["execution"]["agent_name"],
            )
            and recovery.get("project", approval["execution"]["project_name"])
            == approval["execution"]["project_name"]
            and recovery.get("workspace_dir", meta["workspace_dir"])
            == meta["workspace_dir"],
            "inconsistent recovery context",
        )
    response = read_staged_handoff_response(stage_id, artifacts_dir=origin)
    if (
        not response
        or not response.strip()
        or staged_response_is_partial(stage_id, artifacts_dir=origin)
    ):
        raise StagedHandoffError("missing saved provider response")
    project = approval["execution"]["project_name"]
    member = find_gate_turn_by_gate_id(project, stage_id)
    if kind == "plan":
        from sase.plan_approval_actions import require_plan_approval_validation
        from sase.sdd._plan_decisions_shared import decision_project_root

        plan = Path(stage["payload"]["plan_file"])
        tier = undecided_plan(plan, project, stage_id)
        token = decision_project_root.set(Path(approval["execution"]["workspace_dir"]))
        try:
            require_plan_approval_validation(plan, tier)
        finally:
            decision_project_root.reset(token)
        gate_kind = "plan" if tier == "tale" else "epic_plan"
    else:
        from sase.user_question_actions import validate_user_questions

        validate_user_questions(stage["payload"]["questions"])
        gate_kind = "question"
    if member is not None:
        _require(member.kind == gate_kind, "wrong gate kind")
        verify_gate(origin, stage, approval, member)
        return HeldApproval(approval, response, member, False)
    _require(
        not present(bundle_paths(gate_kind, stage_id).root),
        "gate bundle has no matching member",
    )
    reclaim = check_workspace(approval, meta["pid"])
    return HeldApproval(approval, response, None, reclaim)
