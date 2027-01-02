"""Plan approval types, validation, and response protocol mapping."""

from __future__ import annotations

import re
import shlex
from collections.abc import Sequence
from dataclasses import dataclass, replace
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal

from sase.plan_approval_choices import (
    PLAN_APPROVAL_CLI_KINDS,
    PlanApprovalTier,
    plan_approval_protocol_for_selection,
    plan_approval_response_message_for_selection,
    require_plan_approval_choice,
)
from sase.sdd.plan_tiers import PLAN_TIERS, is_multi_phase_tier
from sase.sdd.plan_validate import (
    PlanFrontmatterFieldSpec,
    PlanValidationResult,
    plan_frontmatter_schema,
    validate_plan,
    validate_plan_file,
)

PLAN_APPROVAL_KINDS = PLAN_APPROVAL_CLI_KINDS
PLAN_APPROVAL_ACTIONS = frozenset({"PlanApproval", "EpicApproval"})
EpicLaunchMode = Literal["launch", "detached", "skip"]

if TYPE_CHECKING:
    from sase.macro.directive_edit import PromptWaitDirective
    from sase.macro.queue_directive import QueueCapacity


@dataclass(frozen=True)
class PlanApprovalActionContext:
    id: str
    host_files: tuple[str, ...]
    host_action_data: dict[str, str]


@dataclass(frozen=True)
class PlanApprovalActionResult:
    notification_id: str
    response_file: str
    response_path: Path
    response_json: dict[str, Any]
    message: str
    epic_launch_monitor_id: str | None = None
    epic_launch_task_id: str | None = None
    coder_agent: str | None = None
    coder_error: str | None = None
    gate_turn_member: str | None = None


class PlanApprovalActionError(RuntimeError):
    """Deterministic host-side plan action failure."""

    def __init__(self, code: str, target: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.target = target


class PlanApprovalValidationError(PlanApprovalActionError):
    """An approval target tier rejected the pending plan."""

    def __init__(
        self,
        *,
        plan_path: Path,
        tier: str,
        validation: PlanValidationResult,
        schema: tuple[PlanFrontmatterFieldSpec, ...],
    ) -> None:
        self.plan_path = plan_path
        self.tier = tier
        self.validation = validation
        self.schema = schema
        details = "; ".join(
            _approval_diagnostic_text(plan_path, diagnostic)
            for diagnostic in validation.diagnostics
            if diagnostic.is_error
        )
        command = f"sase plan validate {shlex.quote(str(plan_path))} --explain"
        message = f"plan failed {tier} validation"
        if details:
            message += f": {details}"
        message += f". Fix the plan and retry; run `{command}` for the full schema."
        super().__init__("plan_validation_failed", str(plan_path), message)


def resolve_plan_approval_choice(plan_file: str, choice: str | None) -> str:
    """Resolve an implicit approval choice and validate its target tier."""
    plan_path = Path(plan_file).expanduser()
    if choice is None:
        from sase.sdd.plan_tiers import read_plan_tier

        choice = read_plan_tier(plan_path)
        if choice is None:
            raise PlanApprovalActionError(
                "invalid_request",
                "tier",
                "approval kind was omitted, but the plan has no valid authored "
                "tier; add `tier: tale`, `tier: epic`, or `tier: legend`, or pass `--kind`",
            )

    try:
        require_plan_approval_choice(choice)
    except KeyError as exc:
        raise PlanApprovalActionError(
            "unsupported_action", choice, "unsupported plan action choice"
        ) from exc

    if choice in PLAN_TIERS:
        require_plan_approval_validation(plan_path, choice)
    return choice


def require_plan_approval_validation(
    plan_file: str | Path,
    tier: str,
) -> PlanValidationResult:
    """Validate an approval target before notifications or files are mutated."""
    plan_path = Path(plan_file).expanduser()
    validation = _validate_plan_for_approval(plan_path, tier)
    if validation.ok:
        return validation
    raise PlanApprovalValidationError(
        plan_path=plan_path,
        tier=tier,
        validation=validation,
        schema=plan_frontmatter_schema(tier),
    )


def _validate_plan_for_approval(
    plan_path: Path,
    tier: str,
) -> PlanValidationResult:
    """Validate as the target tier that approval will persist.

    A cross-tier approval override replaces only the authored ``tier`` scalar
    in the validation copy. This lets an epic-authored plan be intentionally
    downgraded (its epic fields become tale warnings), while upgrading a tale
    still fails on missing epic structure. Epic-to-tale downgrades also drop
    top-level ``plan.model`` on the returned plan so the epic lander model
    cannot leak into the tale coder. The source file is never changed by the
    gate.
    """
    from sase.sdd.plan_tiers import read_plan_tier

    authored_tier = read_plan_tier(plan_path)
    if authored_tier is None or authored_tier == tier:
        return validate_plan_file(plan_path, tier, mode="launch")

    try:
        content = plan_path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return validate_plan_file(plan_path, tier, mode="launch")
    target_content, replacements = re.subn(
        r"(?m)^tier[ \t]*:.*$",
        f"tier: {tier}",
        content,
        count=1,
    )
    if replacements != 1:
        return validate_plan_file(plan_path, tier, mode="launch")
    validation = validate_plan(target_content, tier, mode="launch")
    if (
        is_multi_phase_tier(authored_tier)
        and tier == "tale"
        and validation.plan is not None
    ):
        return replace(
            validation,
            plan=replace(validation.plan, model=None),
        )
    return validation


def _approval_diagnostic_text(plan_path: Path, diagnostic: Any) -> str:
    location = f"{plan_path}:{diagnostic.line}" if diagnostic.line else str(plan_path)
    return f"{location} [{diagnostic.code}] {diagnostic.message}"


def plan_response_json(
    choice: str,
    *,
    feedback: str | None,
    commit_plan: bool | None,
    run_coder: bool | None,
    coder_prompt: str | None,
    coder_model: str | None,
    wait_spec: PromptWaitDirective | None = None,
    capacity: QueueCapacity | None = None,
    weight: float | None = None,
    urgency: int | None = None,
) -> tuple[dict[str, Any], str]:
    """Map a product-level plan choice to the existing runner protocol."""
    try:
        record = require_plan_approval_choice(choice)
    except KeyError as exc:
        raise PlanApprovalActionError(
            "unsupported_action", choice, "unsupported plan action choice"
        ) from exc

    if record.protocol is not None:
        protocol = record.protocol
        response: dict[str, Any] = {
            "action": protocol.action,
            "commit_plan": protocol.commit_plan,
            "run_coder": protocol.run_coder,
        }
        if record.allow_protocol_overrides:
            if commit_plan is not None:
                response["commit_plan"] = commit_plan
            if run_coder is not None:
                response["run_coder"] = run_coder
        if record.allow_coder_options:
            _add_optional_coder_fields(
                response, coder_prompt=coder_prompt, coder_model=coder_model
            )
        if record.allow_wait_option:
            _add_optional_wait_fields(response, wait_spec)
        _add_optional_queue_fields(response, capacity, weight, urgency)
        return response, record.response_message

    if choice == "reject":
        response = {"action": "reject"}
        if feedback is not None:
            response["feedback"] = feedback
        return response, record.response_message

    if choice == "feedback":
        if not feedback:
            raise PlanApprovalActionError(
                "invalid_request", "feedback", "feedback text is required"
            )
        return {"action": "reject", "feedback": feedback}, record.response_message

    raise PlanApprovalActionError(
        "unsupported_action", choice, "unsupported plan action choice"
    )


def plan_response_json_for_selection(
    selected_option_ids: Sequence[str],
    *,
    tier: PlanApprovalTier,
    feedback: str | None = None,
    coder_prompt: str | None = None,
    coder_model: str | None = None,
    epic_launch_owner: str | None = None,
    wait_spec: PromptWaitDirective | None = None,
    capacity: QueueCapacity | None = None,
    weight: float | None = None,
    urgency: int | None = None,
) -> tuple[dict[str, Any], str]:
    """Derive the runner protocol solely from a v2 selected option set."""
    selected = tuple(selected_option_ids)
    if selected == ("reject",):
        response: dict[str, Any] = {"action": "reject"}
        if feedback:
            response["feedback"] = feedback
        return response, plan_approval_response_message_for_selection(
            selected, tier=tier
        )
    if selected == ("feedback",):
        if not feedback:
            raise PlanApprovalActionError(
                "invalid_request", "feedback", "feedback text is required"
            )
        return {
            "action": "reject",
            "feedback": feedback,
        }, plan_approval_response_message_for_selection(selected, tier=tier)
    try:
        protocol = plan_approval_protocol_for_selection(selected, tier=tier)
    except ValueError as exc:
        raise PlanApprovalActionError(
            "unsupported_action",
            ",".join(selected),
            f"unsupported {tier} plan option selection",
        ) from exc
    message = plan_approval_response_message_for_selection(selected, tier=tier)
    response = {
        "action": protocol.action,
        "commit_plan": protocol.commit_plan,
        "run_coder": protocol.run_coder,
    }
    if protocol.run_coder:
        _add_optional_coder_fields(
            response,
            coder_prompt=coder_prompt,
            coder_model=coder_model,
        )
        _add_optional_wait_fields(response, wait_spec)
    elif protocol.action in {"epic", "legend"}:
        _add_optional_wait_fields(response, wait_spec)
    _add_optional_queue_fields(response, capacity, weight, urgency)
    if protocol.action in {"epic", "legend"} and epic_launch_owner == "host":
        response["epic_launch_owner"] = "host"
    return response, message


def _add_optional_coder_fields(
    response: dict[str, Any],
    *,
    coder_prompt: str | None,
    coder_model: str | None,
) -> None:
    if coder_prompt is not None:
        response["coder_prompt"] = coder_prompt
    if coder_model is not None:
        response["coder_model"] = coder_model


def _add_optional_wait_fields(
    response: dict[str, Any],
    wait_spec: PromptWaitDirective | None,
) -> None:
    if not wait_spec:
        return
    if wait_spec.agents:
        response["wait_agents"] = list(wait_spec.agents)
    if wait_spec.beads:
        response["wait_beads"] = list(wait_spec.beads)
    if wait_spec.hoods:
        response["wait_hoods"] = list(wait_spec.hoods)
    if wait_spec.turn_target_agents:
        response["wait_turn_agents"] = list(wait_spec.turn_target_agents)


def _add_optional_queue_fields(
    response: dict[str, Any],
    capacity: QueueCapacity | None,
    weight: float | None,
    urgency: int | None,
) -> None:
    action = response.get("action")
    if action in {"epic", "legend"} or (
        action == "approve" and response.get("run_coder")
    ):
        if capacity is not None:
            from sase._plan_gate_shared import plan_gate_capacity_json

            response["capacity"] = plan_gate_capacity_json(capacity)
        if weight is not None:
            response["weight"] = weight
        if urgency is not None:
            response["urgency"] = urgency


def persisted_plan_action(response_json: dict[str, Any]) -> str | None:
    """Return the canonical persisted action for a plan response.

    Legend approvals persist as ``"epic"``: the shared EpicApproval
    transport launches child epics, and core maps ``plan_action == "epic"``
    with a ``legend`` plan tier to ``LEGEND APPROVED``.
    """
    action = response_json.get("action")
    if action == "epic":
        return str(action)
    if action == "legend":
        return "epic"
    if action != "approve":
        return None

    if (
        response_json.get("run_coder", True) is False
        and response_json.get("commit_plan") is True
    ):
        return "commit"
    if response_json.get("commit_plan") is True:
        return "tale"
    return "approve"
