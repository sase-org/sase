"""Publish a manual gate from a finished runner's frozen approval inputs."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import replace
from pathlib import Path
from typing import Any

from sase.agent.bead_cancel import refuse_canceled_start
from sase.agent.held_approval import HeldApproval, check_workspace, verify_gate
from sase.agent.staged_handoff import StagedHandoffError
from sase.axe._run_agent_exec_staged_recovery_shared import read_run_metadata
from sase.axe._run_agent_exec_staged_shared import StagedInlineContinuation
from sase.axe.run_agent_exec_staged_recovery_facts import was_killed_or_discarded
from sase.gate_turn.models import GateTurnRecord
from sase.gate_turn.transaction import GateTurnCreation


def _reclaim(saved: HeldApproval, pid: int) -> None:
    """Reserve the exact released slot before the publisher transfers it."""
    from sase.running_field import claim_workspace, release_workspace

    execution = saved.approval["execution"]
    if not check_workspace(saved.approval, pid):
        raise StagedHandoffError("workspace changed before reclaim")
    stamp = saved.approval["creator"]["agent_root_timestamp"]
    args = (execution["project_file"], execution["workspace_num"], "ace-run")
    result = claim_workspace(
        *args,
        pid,
        cl_name=execution["cl_name"],
        artifacts_timestamp=stamp,
        pinned=True,
        caller_tag="approval-recovery",
    )
    if not result.success:
        raise StagedHandoffError(result.error or "could not reclaim workspace")
    try:
        from sase.agent.held_approval import require_clean_workspace

        require_clean_workspace(execution["workspace_dir"])
    except Exception:
        release_workspace(
            *args,
            execution["cl_name"],
            expected_pid=pid,
            artifacts_timestamp=stamp,
            caller_tag="approval-recovery",
        )
        raise


def _check_start(origin: str) -> None:
    refuse_canceled_start(origin)
    if was_killed_or_discarded(origin, read_run_metadata(origin)):
        raise StagedHandoffError("the turn was killed or discarded")


def reopen_gate(
    origin: str, stage: Mapping[str, Any], saved: HeldApproval
) -> GateTurnRecord:
    from sase.agent._escalation_publish_runner import runner_for_origin
    from sase.agent._staged_handoff_approval import restore_staged_approval_loop_state
    from sase.axe.run_agent_exec_gate import capture_recovered_gate
    from sase.axe.run_agent_exec_plan import (
        handle_staged_plan_marker,
        save_planner_chat,
    )
    from sase.axe.run_agent_exec_questions import (
        handle_staged_questions_marker,
        save_questions_chat,
    )
    from sase.axe.run_agent_exec_staged_adopters import runner_ctx_from_approval_context
    from sase.axe.run_agent_helpers_artifacts import update_meta_fields
    from sase.gate_turn._transaction_creator import creator_context_from_persisted
    from sase.gate_turn._transaction_spec import spec_from_request
    from sase.gate_turn.handoff import with_gate_followup_lock
    from sase.gate_turn.lane_lock import gate_lane_lock
    from sase.gate_turn.store import read_gate_turn_marker
    from sase.gate_turn.transaction import publish_gate_turn
    from sase.sdd._plan_decisions_shared import decision_project_root

    approval = saved.approval
    stage_id = approval["session_id"]
    creator = approval["creator"]
    _check_start(origin)
    runner = runner_for_origin(origin, ctx=None, state=None)
    state = runner.state
    restore_staged_approval_loop_state(state, approval)
    meta = read_run_metadata(origin)
    if not state.current_role_suffix and meta.get("role_suffix"):
        state.current_role_suffix = meta["role_suffix"]
        # The handlers restore their own copy of the frozen loop inputs.
        approval = {
            **approval,
            "execution": {
                **approval["execution"],
                "current_role_suffix": state.current_role_suffix,
            },
        }
    # The reviewer's member identity belongs on the request. Keep execution's
    # original runner name for follow-up placement and conversation capture.
    approval = {
        **approval,
        "creator": {**creator, "agent": meta["name"], "agent_name": meta["name"]},
    }
    ctx = runner_ctx_from_approval_context(
        StagedInlineContinuation(ctx=runner.ctx, state=state), meta, approval
    )
    identity = creator_context_from_persisted(
        {
            "project": ctx.project_name,
            "project_file": ctx.project_file,
            "artifacts_dir": origin,
            "timestamp": Path(origin).name,
            "agent": meta["name"],
            "workspace_num": ctx.workspace_num,
            "runner_pid": meta["pid"],
            "cl_name": ctx.cl_name,
            "claim_artifacts_timestamp": creator["agent_root_timestamp"],
        }
    )
    payload = dict(stage["payload"])
    plan = stage["kind"] == "plan"

    def publish(
        request: dict[str, Any], bind_context: Callable[[str], None]
    ) -> GateTurnCreation:
        spec = spec_from_request(request)
        if spec.request_id != stage_id:
            raise StagedHandoffError("approval session changed")

        def prepare(member: str) -> None:
            _check_start(origin)
            check_workspace(approval, meta["pid"], member)
            bind_context(member)
            update_meta_fields(
                member,
                {
                    "gate_strict_workspace": ctx.workspace_num > 0,
                    **{
                        k: meta[k]
                        for k in (
                            "launch_bead_id",
                            "launch_bead_close_event",
                            "swarm_owner",
                            "follows",
                        )
                        if k in meta
                    },
                },
            )
            if (
                not meta.get("chat_path")
                or not Path(meta["chat_path"]).expanduser().is_file()
            ):
                if plan:
                    save_planner_chat(
                        payload["plan_file"],
                        ctx,
                        state,
                        planner_response=saved.response,
                    )
                else:
                    save_questions_chat(
                        ctx, state, base_meta=meta, provider_response=saved.response
                    )
            capture_recovered_gate(
                {
                    "gate_id": stage_id,
                    "kind": spec.kind,
                    "member_artifacts_dir": member,
                    "member_agent_name": read_run_metadata(member)["name"],
                },
                ctx,
                state,
                saved.response,
            )
            _check_start(origin)

        _check_start(origin)
        existing = saved.member
        if existing is not None:
            with (
                gate_lane_lock(ctx.project_name, identity.durable_lane),
                with_gate_followup_lock(existing.artifacts_dir, timeout=5),
            ):
                creation = verify_gate(origin, stage, approval, existing)
                prepare(existing.artifacts_dir)
                return GateTurnCreation(
                    # Reusing the durable notification must not ping the desktop twice.
                    replace(creation, notification_id=None),
                    existing,
                    ctx.project_file,
                    None,
                    ctx.cl_name,
                )
        if saved.reclaim:
            _reclaim(saved, meta["pid"])
        return publish_gate_turn(
            spec, creator=identity, creator_live=False, before_publish=prepare
        )

    token = decision_project_root.set(Path(ctx.workspace_dir))
    try:
        if plan:
            outcome = handle_staged_plan_marker(
                payload,
                ctx,
                state,
                planner_response=saved.response,
                staged_id=stage_id,
                approval_context=approval,
                republish=True,
                publisher=publish,
            )
            member = state.plan_gate_artifacts_dir
        else:
            outcome = handle_staged_questions_marker(
                payload,
                ctx,
                state,
                provider_response=saved.response,
                staged_id=stage_id,
                approval_context=approval,
                republish=True,
                publisher=publish,
            )
            member = state.question_gate_artifacts_dir
    finally:
        decision_project_root.reset(token)
    if outcome != "gated" or not member:
        raise StagedHandoffError("the saved approval did not open a manual gate")
    record = read_gate_turn_marker(ctx.project_name, member)
    if record is None:
        raise StagedHandoffError("published gate member is unreadable")
    verify_gate(origin, stage, approval, record)
    return record
