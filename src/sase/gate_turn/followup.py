"""Launch the follow-up agent into a settled gate turn's lane."""

from __future__ import annotations

from sase.plan_chain import (
    agent_session_value,
)

import json
import time
from pathlib import Path
from typing import Any

from sase.agent.launch_bead import continued_launch_bead_env
from sase.agent.launcher import spawn_agent_subprocess
from sase.axe.run_agent_helpers_artifacts import update_meta_field
from sase.workflows.utils import get_project_file_path
from sase.gate_turn.followup_policy import GateFollowupPolicy
from sase.gate_turn.followup_prompt import (
    GateOptionOutcome,
    compose_gate_followup_prompt,
    format_gate_outcome_line,
)
from sase.gate_turn.log import GATE_TURN_LOG_FILENAME, gate_turn_output_tail
from sase.gate_turn.models import GateTurnState
from sase.notification_gates.branches import GateBranchData
from sase.turns.followup import (
    DEFAULT_STARTER_SETTLE_TIMEOUT_SECONDS,
    STARTER_SETTLE_POLL_SECONDS,
    FollowupLaunchResult,
    FollowupPersistence,
    TurnFollowupWorkspace,
    launch_turn_followup,
    record_followup_launched,
    record_followup_not_launchable,
    spawn_turn_agent_session_successor,
    starter_identity,
    vcs_ref_from_meta,
    wait_for_starter,
)
from sase.turns.prompt import turn_routing_prefix
from sase.turns.followup_starter import starter_predecessor

_SAVED_FOLLOWUP_PROMPT_NAME = "gate_followup_prompt.md"

GATE_FOLLOWUP_PERSISTENCE = FollowupPersistence(
    agent_field="gate_followup_agent",
    error_field="gate_followup_error",
    prompt_path_field="gate_followup_prompt_path",
    degraded_reason_field="gate_followup_degraded_reason",
    prompt_filename=_SAVED_FOLLOWUP_PROMPT_NAME,
    prompt_label="Unlaunched gate follow-up prompt",
)


def launch_gate_followup_agent(
    artifacts_dir: str,
    meta: dict[str, Any],
    *,
    project_name: str,
    gate_state: GateTurnState,
    policy: GateFollowupPolicy,
    envelope: dict[str, Any],
    response: dict[str, Any],
    reason: str | None = None,
    settle_timeout_seconds: float = DEFAULT_STARTER_SETTLE_TIMEOUT_SECONDS,
) -> FollowupLaunchResult:
    """Launch the agent named by the resolved gate follow-up ``policy``.

    Returns the launch disposition. On failure, ``gate_followup_error`` is
    recorded on the gate turn member's own metadata; the caller is
    responsible for releasing the workspace claim and notifying.
    """
    lane = str(agent_session_value(meta) or "")
    if not lane:
        return FollowupLaunchResult(launched=False)
    from sase.agent.bead_cancel import BeadCanceledError, canceled_start

    canceled = canceled_start(artifacts_dir)
    if canceled is not None:
        return FollowupLaunchResult(launched=False, canceled_reason=canceled.reason)

    parent_timestamp = meta.get("parent_timestamp")
    starter_role = starter_identity(project_name, parent_timestamp)[1]
    predecessor_dir, predecessor_name = starter_predecessor(
        project_name, parent_timestamp
    )
    settled = wait_for_starter(
        project_name,
        parent_timestamp,
        timeout_seconds=settle_timeout_seconds,
        poll_seconds=STARTER_SETTLE_POLL_SECONDS,
    )
    fork_target = _fork_target(policy.fork, lane=lane, settled=settled)
    base_kwargs = _base_prompt_kwargs(
        artifacts_dir,
        meta,
        gate_state=gate_state,
        policy=policy,
        envelope=envelope,
        response=response,
        reason=reason,
    )

    def _compose(degraded_reason: str | None) -> str:
        return _compose_policy_prompt(
            fork_target=fork_target,
            policy=policy,
            workspace_degraded_reason=degraded_reason,
            **base_kwargs,
        )

    from sase.agent.hijack.spawn_guard import latch_guard_from_predecessor

    latch_guard = latch_guard_from_predecessor(
        project_file=get_project_file_path(project_name),
        session_or_agent=lane,
        artifacts_dir=predecessor_dir,
        member=predecessor_name,
    )

    def _spawn(
        prompt: str,
        workspace_dir: str,
        workspace_num: int,
        transfer_pid: int | None,
        vcs_ref: tuple[str, str] | None,
    ) -> Any:
        return spawn_turn_agent_session_successor(
            agent_session=lane,
            project_name=project_name,
            prompt=prompt,
            workspace_dir=workspace_dir,
            workspace_num=workspace_num,
            transfer_from_pid=transfer_pid,
            cl_name=_clean_str(meta.get("cl_name")),
            suffix=policy.suffix,
            agent_session_role=policy.role or starter_role,
            predecessor_artifacts_dir=predecessor_dir,
            predecessor_name=predecessor_name,
            vcs_ref=vcs_ref,
            extra_env={
                **continued_launch_bead_env(meta),
                **(
                    _coder_commit_expectation_env(
                        gate_artifacts_dir, policy.role or starter_role
                    )
                    or {}
                ),
            }
            or None,
            spawn_fn=spawn_agent_subprocess,
            latch_guard=latch_guard,
        )

    gate_artifacts_dir = artifacts_dir

    def _record_launched_result(
        agent_name: str | None,
        *,
        degraded_reason: str | None = None,
        artifacts_dir: str | None = None,
        pid: int | None = None,
    ) -> FollowupLaunchResult:
        return record_followup_launched(
            gate_artifacts_dir,
            meta,
            agent_name=agent_name,
            degraded_reason=degraded_reason,
            launched_artifacts_dir=artifacts_dir,
            pid=pid,
            persistence=GATE_FOLLOWUP_PERSISTENCE,
            update_meta_field=update_meta_field,
        )

    def _record_not_launchable_result(error: str, prompt: str) -> FollowupLaunchResult:
        return record_followup_not_launchable(
            artifacts_dir,
            meta,
            error=error,
            prompt=prompt,
            persistence=GATE_FOLLOWUP_PERSISTENCE,
            update_meta_field=update_meta_field,
        )

    workspace_policy = str(meta.get("gate_workspace_policy") or "inherit")
    transfer_from_pid = (
        None
        if workspace_policy == "release"
        else _optional_int(meta.get("gate_claim_holder_pid"))
        or _optional_int(meta.get("gate_creator_claim_pid"))
    )

    try:
        return launch_turn_followup(
            project_name=project_name,
            meta_workspace_num=meta.get("workspace_num"),
            strict_workspace=meta.get("gate_strict_workspace") is True,
            meta_workspace_dir=str(meta.get("workspace_dir") or ""),
            transfer_from_pid=transfer_from_pid,
            compose_prompt=_compose,
            spawn=_spawn,
            recorded_vcs_ref=vcs_ref_from_meta(meta),
            workspace=TurnFollowupWorkspace(
                meta_pairing_reason=_meta_pairing_degraded_reason,
                fresh_claim_reason=_fresh_claim_degraded_reason,
                pool_claim_reason=_pool_claim_degraded_reason,
                workspace_zero_reason=_workspace_zero_degraded_reason,
            ),
            record_launched=_record_launched_result,
            record_not_launchable=_record_not_launchable_result,
            latch_guard=latch_guard,
        )
    except BeadCanceledError as exc:
        # Canceled while the prompt was being prepared.
        return FollowupLaunchResult(launched=False, canceled_reason=str(exc))


def build_suppressed_gate_followup_prompt(
    artifacts_dir: str,
    meta: dict[str, Any],
    *,
    gate_state: GateTurnState,
    policy: GateFollowupPolicy,
    envelope: dict[str, Any],
    response: dict[str, Any],
    reason: str | None,
) -> str:
    """Compose the follow-up prompt for a policy that will not be launched.

    Used when the agent that would otherwise be handed off is still live (the
    ``%auto`` short-circuit, or after a failed handoff): the prompt is
    stashed as an artifact instead of launched, so nothing the shell's author
    declared is silently lost. Never forks -- there is no settled starter to
    fork from, since the creator is still running this very call stack.
    """
    base_kwargs = _base_prompt_kwargs(
        artifacts_dir,
        meta,
        gate_state=gate_state,
        policy=policy,
        envelope=envelope,
        response=response,
        reason=reason,
    )
    return _compose_policy_prompt(
        fork_target=None,
        policy=policy,
        workspace_degraded_reason=None,
        **base_kwargs,
    )


def _base_prompt_kwargs(
    artifacts_dir: str,
    meta: dict[str, Any],
    *,
    gate_state: GateTurnState,
    policy: GateFollowupPolicy,
    envelope: dict[str, Any],
    response: dict[str, Any],
    reason: str | None,
) -> dict[str, Any]:
    answered = gate_state in ("answered", "completed")
    options = _option_outcomes(envelope, response) if answered else ()
    outcome_line = format_gate_outcome_line(
        gate_state=gate_state,
        selected_labels=tuple(option.label for option in options),
        gate_timeout_seconds=float(envelope.get("gate_timeout_seconds") or 0.0),
        reason=reason,
    )
    gate_log_path = (
        str(Path(artifacts_dir) / GATE_TURN_LOG_FILENAME)
        if "file" in policy.output
        else None
    )
    feedback = response.get("feedback")
    from sase.gate_turn.kind_next_action import resolve_turn_next_action
    from sase.gate_turn.settlement import gate_decision_title

    _gate_model = _clean_str(meta.get("model"))
    _gate_effort = _clean_str(meta.get("reasoning_effort"))
    if _gate_effort is not None:
        from sase.llm_provider.registry import honoured_reasoning_effort

        _gate_effort = honoured_reasoning_effort(
            _clean_str(meta.get("llm_provider")),
            _gate_effort,
            model=_gate_model,
        )

    return {
        "model": _gate_model,
        "reasoning_effort": _gate_effort,
        "next_model": policy.model,
        "answered": answered,
        "title": gate_decision_title(envelope, meta),
        "gate_ref": f"{meta.get('gate_kind') or ''}/{meta.get('gate_id') or ''}",
        "outcome_line": outcome_line,
        "answered_via": (
            str(response["source"]) if answered and response.get("source") else None
        ),
        "opened_at": _format_unix(envelope.get("created_at_unix")),
        "answered_at": (
            _format_unix(response.get("responded_at_unix")) if answered else None
        ),
        "options": options,
        "reviewer_note": str(feedback) if feedback else None,
        "output": policy.output,
        "output_text": (
            gate_turn_output_tail(artifacts_dir) if "tail" in policy.output else ""
        ),
        "tail_lines": 200,
        "gate_log_path": gate_log_path,
        "next_action": resolve_turn_next_action(
            kind=_clean_str(meta.get("gate_kind")),
            artifacts_dir=artifacts_dir,
            meta=meta,
            envelope=envelope,
            response=response,
            declared=policy.prompt,
            gate_state=gate_state,
        ),
    }


def _compose_policy_prompt(
    *,
    fork_target: str | None,
    policy: GateFollowupPolicy,
    model: str | None,
    reasoning_effort: str | None,
    next_model: str | None,
    next_action: str,
    workspace_degraded_reason: str | None = None,
    **kwargs: Any,
) -> str:
    """Compose either the legacy gate wrapper or a kind-provided raw prompt."""
    if policy.raw_prompt:
        del model, reasoning_effort
        prefix = turn_routing_prefix(fork_target, None, None, next_model)
        prompt = f"{prefix}\n{next_action}" if prefix else next_action
        return _append_raw_prompt_degraded_warning(prompt, workspace_degraded_reason)
    return compose_gate_followup_prompt(
        fork_target=fork_target,
        model=model,
        reasoning_effort=reasoning_effort,
        next_model=next_model,
        next_action=next_action,
        workspace_degraded_reason=workspace_degraded_reason,
        **kwargs,
    )


def _option_outcomes(
    envelope: dict[str, Any], response: dict[str, Any]
) -> tuple[GateOptionOutcome, ...]:
    try:
        branch_data = GateBranchData.from_envelope(envelope)
    except Exception:
        return ()
    options_by_id = {option.id: option for option in branch_data.options}
    results_by_id: dict[str, object] = {}
    raw_results = response.get("option_results")
    if isinstance(raw_results, list):
        for entry in raw_results:
            if isinstance(entry, dict) and isinstance(entry.get("id"), str):
                results_by_id[entry["id"]] = entry.get("result")
    raw_selected = response.get("selected_option_ids")
    selected_ids = (
        [str(option_id) for option_id in raw_selected]
        if isinstance(raw_selected, list)
        else []
    )
    outcomes = []
    for option_id in selected_ids:
        option = options_by_id.get(option_id)
        if option is None:
            continue
        outcomes.append(
            GateOptionOutcome(
                option_id=option_id,
                label=option.label,
                command=option.command.argv[0],
                result=results_by_id.get(option_id),
            )
        )
    return tuple(outcomes)


def _fork_target(fork: str, *, lane: str, settled: bool) -> str | None:
    if not settled or fork == "none":
        return None
    return lane


def _format_unix(value: object) -> str | None:
    if not isinstance(value, (int, float)) or isinstance(value, bool):
        return None
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(value))


def _fresh_claim_degraded_reason(workspace_num: int, error: BaseException) -> str:
    return (
        f"The gate turn workspace claim transfer failed for workspace "
        f"#{workspace_num}: {error}. The follow-up was launched by taking a "
        "fresh claim on the same workspace, so the gate's approved-command "
        "workspace should still be present."
    )


def _workspace_zero_degraded_reason(
    workspace_num: int,
    error: BaseException,
    workspace_dir: str,
) -> str:
    return (
        f"The gate turn workspace claim transfer failed, and workspace "
        f"#{workspace_num} could not be freshly claimed because it is already "
        f"claimed: {error}. The follow-up was launched in workspace #0 "
        f"({workspace_dir}) instead. Do not assume the gate's approved-command "
        "workspace files are present; use the gate turn artifacts and log "
        "paths in this prompt."
    )


def _pool_claim_degraded_reason(
    workspace_num: int,
    error: BaseException,
    pool_workspace_num: int,
    pool_workspace_dir: str,
) -> str:
    return (
        f"The gate turn workspace claim transfer failed, and workspace "
        f"#{workspace_num} could not be freshly claimed because it is already "
        f"claimed: {error}. The follow-up was launched in freshly claimed "
        f"workspace #{pool_workspace_num} ({pool_workspace_dir}) instead. "
        "The prompt carries a VCS workflow tag, so the successor will run "
        "workspace setup there instead of using the gate turn's original "
        "workspace."
    )


def _meta_pairing_degraded_reason(
    original_workspace_dir: str,
    primary_workspace_dir: str,
) -> str:
    return (
        "The gate turn member's own metadata did not record a claimed "
        f"workspace number for its directory ({original_workspace_dir or '<empty>'}), "
        "and that directory is not a checkout the workspace registry "
        f"recognizes, so it could not be repaired. The follow-up was launched "
        f"in workspace #0 ({primary_workspace_dir}) instead. Do not assume the "
        "gate's approved-command workspace files are present; use the gate "
        "shell artifacts and log paths in this prompt."
    )


def _append_raw_prompt_degraded_warning(prompt: str, reason: str | None) -> str:
    if not reason:
        return prompt
    return f"{prompt.rstrip()}\n\nWARNING (degraded workspace): {reason}"


def _coder_commit_expectation_env(
    artifacts_dir: str, role: str | None
) -> dict[str, str] | None:
    """Return a coder's launch request recorded on its plan gate turn.

    The plan kind records an approved tale's ``expect_commit: false`` opt-out
    on the gate turn while rebuilding the coder prompt; any other coder keeps
    its role-derived stamp.
    """
    from sase.axe.commit_expectation_stamp import (
        CODER_AGENT_SESSION_ROLE,
        COMMIT_EXPECTATION_REQUEST_FIELD,
        recorded_commit_expectation_env,
    )

    if role != CODER_AGENT_SESSION_ROLE:
        return None
    try:
        with open(Path(artifacts_dir) / "agent_meta.json", encoding="utf-8") as f:
            meta = json.load(f)
    except (OSError, ValueError):
        return None
    if not isinstance(meta, dict):
        return None
    return (
        recorded_commit_expectation_env(meta.get(COMMIT_EXPECTATION_REQUEST_FIELD))
        or None
    )


def _clean_str(value: object) -> str | None:
    return value if isinstance(value, str) and value else None


def _optional_int(value: object) -> int | None:
    if isinstance(value, bool) or not isinstance(value, (int, str)):
        return None
    try:
        return int(value)
    except ValueError:
        return None


__all__ = [
    "GATE_FOLLOWUP_PERSISTENCE",
    "build_suppressed_gate_followup_prompt",
    "launch_gate_followup_agent",
]
