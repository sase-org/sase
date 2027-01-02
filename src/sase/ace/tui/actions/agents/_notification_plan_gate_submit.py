"""Neutral plan gate response execution."""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal

from sase._plan_gate_shared import plan_gate_capacity_json
from sase.ace.tui.actions._durable_ops import (
    durable_fingerprint,
    durable_request_payload,
    sase_argv,
)
from sase.ops.names import GATE_ANSWER
from ._notification_plan_gate_load import refresh_notifications
from ._notification_plan_gate_stale import handle_stale_review
from ._notification_plan_response import (
    plan_approval_choice_for_status,
    request_agents_after_plan_response,
)
from sase.plan_approval_choices import PlanApprovalModalChoice

if TYPE_CHECKING:
    from sase.notifications import Notification

    from ...models import Agent
    from ...modals import PlanApprovalResult


def submit_neutral_plan_response(
    app: object,
    notification: Notification,
    agent: Agent | None,
    result: PlanApprovalResult,
) -> bool:
    """Execute a neutral plan choice as tracked background work."""
    choice = result.choice or plan_approval_choice_for_status(result)
    if choice is None:
        choice = "feedback" if result.feedback else "reject"

    durable_submitted = _submit_durable_neutral_plan_response(
        app,
        notification,
        agent,
        result,
        choice,
    )
    if durable_submitted is not None:
        return durable_submitted

    submit = getattr(app, "_submit_session_worker", None)
    if not callable(submit):
        app.notify("Plan execution is unavailable", severity="error")  # type: ignore[attr-defined]
        return False

    from ...actions.proc_actions import TrackedProcResult
    from sase.main.plan_pending import plan_context_from_notification
    from sase.plan_approval_actions import execute_plan_approval_response

    def work() -> TrackedProcResult[object]:
        try:
            kwargs: dict[str, Any] = {
                "feedback": result.feedback,
                "commit_plan": result.commit_plan,
                "run_coder": result.run_coder,
                "coder_prompt": result.coder_prompt,
                "coder_model": result.coder_model,
                "wait": result.wait_spec,
                "capacity": result.capacity,
                "weight": result.weight,
                "urgency": result.urgency,
                "epic_launch_mode": "launch",
                "epic_launch_origin": "ace",
                "option_inputs": result.option_inputs or None,
                "source": "tui",
            }
            if result.review_revision is not None:
                kwargs["expected_review_revision"] = result.review_revision
            action_result = execute_plan_approval_response(
                plan_context_from_notification(notification),
                choice,
                **kwargs,  # type: ignore[arg-type]
            )
        except Exception as exc:
            return TrackedProcResult(
                success=False,
                message=str(exc),
                error=str(exc),
                payload={"code": getattr(exc, "code", None)},
            )
        return TrackedProcResult(
            success=True,
            message=action_result.message,
            payload=action_result,
        )

    def on_complete(completion: object) -> None:
        if not getattr(completion, "success", False):
            payload = getattr(completion, "payload", None)
            code = payload.get("code") if isinstance(payload, dict) else None
            if code is None:
                try:
                    from sase.notification_gates.models import GateError as _GateError

                    err = getattr(completion, "error", "")
                    if isinstance(err, _GateError):
                        code = err.code
                except Exception:
                    code = None
            if code == "stale_review":
                if handle_stale_review(app, notification, result):
                    return
            app.notify(  # type: ignore[attr-defined]
                getattr(completion, "message", "Plan command failed"),
                severity="error",
            )
            return
        if agent is not None:
            if result.action == "reject" and result.feedback is None:
                app._agent_status_overrides.pop(agent.identity, None)  # type: ignore[attr-defined]
                app._do_kill_agent(agent)  # type: ignore[attr-defined]
            else:
                request_agents_after_plan_response(app, agent)
        app._refresh_notification_count()  # type: ignore[attr-defined]

    cl_name = (
        notification.action_data.get("agent_cl_name")
        or Path(notification.files[0]).stem
    )
    project_file = notification.action_data.get("agent_project_file") or (
        notification.action_data.get("project_dir") or notification.files[0]
    )
    submit(
        "plan-gate",
        work,
        display_name=f"Plan response: {choice}",
        cl_name=str(cl_name),
        project_file=str(project_file),
        on_complete=on_complete,
    )
    return True


def _submit_durable_neutral_plan_response(
    app: object,
    notification: Notification,
    agent: Agent | None,
    result: PlanApprovalResult,
    choice: PlanApprovalModalChoice | str,
) -> bool | None:
    """Submit a neutral plan response through ACE's durable proc queue."""
    submit = getattr(app, "_submit_durable_proc", None)
    if not callable(submit):
        return None

    from sase.notification_gates.paths import resolve_notification_bundle

    bundle = resolve_notification_bundle(notification)
    if bundle is None or bundle.legacy:
        return None

    request_id = str(notification.action_data.get("request_id") or notification.id)
    request_kind = str(notification.action_data.get("request_kind") or bundle.kind)
    selected_option_ids, input_data, per_option_inputs = _plan_gate_submission_payload(
        notification,
        result,
        choice,
    )

    def on_complete(completion: object) -> None:
        if not getattr(completion, "success", False):
            payload = getattr(completion, "payload", None)

            def report_failure() -> None:
                app.notify(  # type: ignore[attr-defined]
                    getattr(completion, "message", "Plan command failed"),
                    severity="error",
                )
                refresh_notifications(app)

            if isinstance(payload, dict) and payload.get("code") == "stale_review":
                if handle_stale_review(app, notification, result):
                    return
                report_failure()
                return
            if isinstance(payload, dict) and payload.get("code") == "partial_attempt":
                from ._notification_gate_execution import (
                    GateSubmission,
                    offer_partial_attempt_retry,
                )

                offer_partial_attempt_retry(
                    app,
                    notification,
                    GateSubmission(
                        selected_option_ids,
                        feedback=result.feedback,
                        input_data=(
                            None if per_option_inputs is not None else input_data
                        ),
                        option_inputs=per_option_inputs,
                    ),
                    bundle.root,
                    on_unavailable=report_failure,
                )
                return
            report_failure()
            return
        if agent is not None:
            if result.action == "reject" and result.feedback is None:
                app._agent_status_overrides.pop(agent.identity, None)  # type: ignore[attr-defined]
                app._do_kill_agent(agent)  # type: ignore[attr-defined]
            else:
                request_agents_after_plan_response(app, agent)
        refresh_notifications(app)

    cl_name = str(
        notification.action_data.get("agent_cl_name")
        or (Path(notification.files[0]).stem if notification.files else request_id)
    )
    project_file = str(
        notification.action_data.get("agent_project_file")
        or notification.action_data.get("project_dir")
        or (notification.files[0] if notification.files else bundle.root)
    )

    payload_kwargs: dict[str, Any] = {
        "feedback": result.feedback,
        "input_data": None if per_option_inputs is not None else input_data,
        "option_ids": list(selected_option_ids),
        "option_inputs": per_option_inputs,
        "source": "tui",
    }
    if result.review_revision is not None:
        payload_kwargs["review_revision"] = result.review_revision
    task = submit(
        sase_argv(
            "gate",
            "answer",
            "--id",
            request_id,
            "--kind",
            request_kind,
            "--no-detach",
            "--json",
        ),
        operation=GATE_ANSWER,
        request=durable_request_payload(**payload_kwargs),
        request_fingerprint=durable_fingerprint(
            GATE_ANSWER,
            request_kind,
            request_id,
            ",".join(selected_option_ids),
            "tui",
        ),
        concurrency_keys=(f"notification-gate:{notification.id}",),
        label=f"Plan response: {choice}",
        display_name=f"Plan response: {choice}",
        cl_name=cl_name,
        project_file=project_file,
        on_complete=on_complete,
        reload_on_complete=False,
        notify_on_complete=False,
    )
    if task is None:
        return False

    from ._notification_utils import schedule_gate_decision_receipt_refresh

    schedule_gate_decision_receipt_refresh(
        app,
        notification=notification,
        bundle_path=bundle.root,
        agent=agent,
    )
    return True


def _plan_gate_submission_payload(
    notification: Notification,
    result: PlanApprovalResult,
    choice: PlanApprovalModalChoice | str,
) -> tuple[tuple[str, ...], dict[str, object], dict[str, object] | None]:
    """Return gate.answer option ids and input payload for one plan result."""
    from sase.plan_approval_choices import plan_approval_selection_for_choice
    from sase.plan_tier_presentation import normalize_plan_tier_value
    from sase.sdd.plan_tiers import is_multi_phase_tier

    is_epic_gate = (
        notification.action == "EpicApproval"
        or notification.action_data.get("request_kind") == "epic_plan"
    )
    raw_tier = normalize_plan_tier_value(notification.action_data.get("plan_tier"))
    tier: Literal["tale", "epic", "legend"] = (
        "legend"
        if (is_epic_gate or choice == "legend") and raw_tier == "legend"
        else ("epic" if is_epic_gate else "tale")
    )
    selected_option_ids = result.selected_option_ids
    if not selected_option_ids:
        selected_option_ids = plan_approval_selection_for_choice(
            str(choice),
            tier=tier,
            commit_plan=result.commit_plan,
            run_coder=result.run_coder,
        )

    input_data: dict[str, object] = {}
    if result.feedback is not None:
        input_data["feedback"] = result.feedback
    if "approve" in selected_option_ids and tier == "tale":
        if result.coder_prompt is not None:
            input_data["coder_prompt"] = result.coder_prompt
        if result.coder_model is not None:
            input_data["coder_model"] = result.coder_model
    if result.wait_spec is not None and any(
        option_id in selected_option_ids for option_id in ("approve", "commit")
    ):
        input_data["wait"] = result.wait_spec
    if is_multi_phase_tier(tier) and selected_option_ids == ("approve",):
        input_data["epic_launch_mode"] = "launch"
    if "approve" in selected_option_ids and result.capacity is not None:
        input_data["capacity"] = plan_gate_capacity_json(result.capacity)
    if "approve" in selected_option_ids and result.weight is not None:
        input_data["weight"] = result.weight
    if "approve" in selected_option_ids and result.urgency is not None:
        input_data["urgency"] = result.urgency

    per_option_inputs: dict[str, object] | None = None
    if result.option_inputs and any(result.option_inputs.values()):
        per_option_inputs = {
            option_id: {
                **input_data,
                **dict(result.option_inputs.get(option_id, {})),
            }
            for option_id in selected_option_ids
        }
    return selected_option_ids, input_data, per_option_inputs
