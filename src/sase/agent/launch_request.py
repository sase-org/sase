"""Host-side LaunchApproval request creation and approved dispatch.

This module is the stable public facade for launch approval requests.  The
planning, gate-adapter, and response-handling details live in focused sibling
modules.
"""

from __future__ import annotations

import os
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from sase.agent.launch_project_scope import launch_project_scope
from sase.agent.launch_guard import launch_units_payload
from sase.agent.launch_preview import (
    build_launch_preview_request,
    render_launch_preview_markdown,
)
from sase.agent.launch_request_gate import (
    execute_launch_gate_command as _execute_launch_gate_command,
    launch_gate_command_script,
    launch_gate_spec as _launch_gate_spec,
)
from sase.agent.launch_request_continuation import (
    launch_shell_branch_prompt,
    normalize_requester_continuation,
)
from sase.agent.launch_request_planning import (
    build_preview_plan as _build_preview_plan,
    expand_prompt_for_typed_launch as _expand_prompt_for_typed_launch,
    needs_typed_admission as _needs_typed_admission,
    normalize_request_payload as _normalize_request_payload,
    prepare_typed_launch_plan as _prepare_typed_launch_plan,
    preview_context as _preview_context,
    preview_slot_contexts as _preview_slot_contexts,
    preview_slot_labels as _preview_slot_labels,
    requester_context as _requester_context,
    resolve_typed_launch_selected_project as _resolve_typed_launch_selected_project,
    typed_launch_project_display_name as _typed_launch_project_display_name,
)
from sase.agent.launch_request_targets import (
    reject_workspace_refs_after_prose as _reject_workspace_refs_after_prose,
)
from sase.agent.launch_admission import stop_launch_admission
from sase.agent.launch_request_response import (
    cancel_launch_approval_request,
    dispatch_approved_launch_request,
    read_launch_request,
    wait_for_launch_approval,
)
from sase.agent.launch_request_types import (
    LAUNCH_REQUEST_SCHEMA_VERSION,
    LaunchRequestCreationResult,
    LaunchRequestError,
    LaunchRequestResult,
    LaunchRequestStatus,
    StagedLaunchRequestCreationResult,
)
from sase.gate_turn.models import GateTurnError
from sase.notification_gates.entrypoints import gate_command_entrypoint
from sase.notification_gates.models import GateError
from sase.notification_gates.paths import RESPONSE_FILENAME


def create_launch_approval_request_from_prompt(
    prompt: str,
    *,
    reason: str,
    approval: str = "required",
    max_slots: int = 1,
    source_surface: str | None = None,
    command: str = "sase launch request",
) -> LaunchRequestResult:
    """Create a pending LaunchApproval request from a prompt string."""
    return create_launch_approval_request(
        {
            "schema_version": LAUNCH_REQUEST_SCHEMA_VERSION,
            "prompt": prompt,
            "reason": reason,
            "approval": approval,
            "max_slots": max_slots,
        },
        source_surface=source_surface,
        command=command,
    )


@launch_project_scope()
def create_launch_approval_request(
    payload: Mapping[str, Any],
    *,
    source_surface: str | None = None,
    command: str = "sase launch request",
) -> LaunchRequestResult:
    """Build and durably register a neutral LaunchApproval gate."""
    from sase.agent.launch_submission import capture_launch_submitted_at

    launch_submitted_at = capture_launch_submitted_at()
    normalized = _normalize_request_payload(payload)
    source = source_surface or _default_source_surface()
    prompt = str(normalized["prompt"])
    # Lineage inheritance (R2): the approver reviews the prompt the child
    # will actually run, so stamp the inherited tab before planning.
    from sase.macro.directive_edit import (
        apply_inherited_agent_tab,
        inherited_agent_tab,
    )

    inherited = apply_inherited_agent_tab(prompt, inherited_agent_tab())
    if inherited != prompt:
        prompt = inherited
        normalized = dict(normalized)
        normalized["prompt"] = prompt
    max_slots = int(normalized["max_slots"])
    slot_plan = _build_preview_plan(prompt)
    if running_agent_context_requires_launch_approval():
        _reject_workspace_refs_after_prose(prompt)
    slot_count = len(slot_plan.slots)
    if slot_count > max_slots:
        raise LaunchRequestError(
            "max_slots_exceeded",
            "max_slots",
            f"launch request plans {slot_count} slot(s), max_slots is {max_slots}",
        )

    requester = _requester_context()
    request = build_launch_preview_request(
        plan=slot_plan.fanout_plan(),
        context=_preview_context(),
        source_surface=source,
        submitted_prompt=prompt,
        slot_contexts=_preview_slot_contexts(slot_plan),
        slot_labels=_preview_slot_labels(slot_plan),
        # An approved agent request runs no `$(command)`, so it cannot grow.
        slot_count_exact=slot_plan.exact or bool(requester.get("SASE_AGENT")),
        response_file=RESPONSE_FILENAME,
    )
    request["launch_request"] = normalized
    request["requester"] = requester
    request["requester_continuation"] = normalize_requester_continuation(
        normalized.get("requester_continuation"),
        requester=requester,
        reason=str(normalized["reason"]),
        prompt=prompt,
    )
    request["dispatch"] = {
        "cwd": str(Path.cwd()),
        "prompt": prompt,
    }
    request["launch_submitted_at"] = launch_submitted_at
    typed_plan = _typed_plan_payload(prompt, slot_count=slot_count)
    if typed_plan is not None:
        request["typed_plan"] = typed_plan
        request["plan_digest"] = typed_plan.get("content_digest")
        request["plan_schema_version"] = typed_plan.get("schema_version")
        selected_project = typed_plan.get("selected_project")
        if isinstance(selected_project, str) and selected_project:
            request["selected_project"] = selected_project
            display = _typed_launch_project_display_name(selected_project)
            if display:
                request["selected_project_display"] = display
    elif slot_plan.exact and slot_plan.units:
        # Freeze what the preview shows: a macro may change before approval. A
        # `$(command)` still has to run, so such a prompt expands at launch.
        # So does one with a `#coder`, because its bead may change hands.
        request["launch_units"] = launch_units_payload(slot_plan.units)

    from sase.agent.launch_configured import review_projects
    from sase.project_tags import ProjectTagError

    try:
        review_projects(request, (slot.prompt for slot in slot_plan.slots))
    except ProjectTagError as exc:
        raise LaunchRequestError("invalid_request", "prompt", str(exc)) from exc
    gate_spec = _launch_gate_spec(
        request,
        preview=render_launch_preview_markdown(request),
        source_surface=source,
        slot_count=slot_count,
    )

    try:
        if running_agent_context_requires_launch_approval():
            return _create_agent_launch_approval_request(
                request,
                gate_spec,
                command=command,
            )
        from sase.notification_gates.service import create_gate

        gate = create_gate(gate_spec)
    except GateError as exc:
        raise LaunchRequestError(exc.code, exc.target, str(exc)) from exc
    except GateTurnError as exc:
        raise LaunchRequestError("gate_turn_failed", "turn", str(exc)) from exc
    return _published_launch_result(request, gate, gate_turn_creation=None)


def maybe_handoff_launch_approval_from_agent(
    request: LaunchRequestResult,
    *,
    artifacts_dir: str | None = None,
) -> bool:
    """Release an unused reservation after a non-staged LaunchApproval request.

    In-agent pending LaunchApproval requests stage and return. This helper
    never kills the runner; it only drops a reservation that publication did
    not consume.
    """
    del artifacts_dir
    if isinstance(request, StagedLaunchRequestCreationResult):
        return False
    _release_unused_launch_reservation(request)
    return False


def _create_agent_launch_approval_request(
    request: dict[str, Any],
    gate_spec: dict[str, Any],
    *,
    command: str,
) -> LaunchRequestResult:
    from sase.gate_turn.entry import (
        STAGED_GATE_INSTRUCTION,
        run_gate_entry,
    )

    shell_spec = _launch_shell_gate_spec(gate_spec)
    _reject_automatic_launch_resolution(shell_spec)
    outcome = run_gate_entry(
        lambda: shell_spec,
        command=command,
        allow_auto=False,
    )
    if outcome.is_staged:
        if outcome.preparation is None:
            raise LaunchRequestError(
                "invalid_state",
                str(request.get("request_id") or "launch"),
                "staged launch request has no preparation",
            )
        return StagedLaunchRequestCreationResult(
            request_id=str(request["request_id"]),
            staged_id=outcome.preparation.staged_id,
            workspace_mode=outcome.preparation.workspace_mode,
            request=request,
            instruction=STAGED_GATE_INSTRUCTION,
        )
    if outcome.creation is None:
        raise LaunchRequestError(
            "invalid_state",
            str(request.get("request_id") or "launch"),
            "published launch request has no gate turn",
        )
    return _published_launch_result(
        request,
        outcome.creation.gate,
        gate_turn_creation=outcome.creation,
        reservation_id=outcome.reservation_id,
    )


def _reject_automatic_launch_resolution(spec: Mapping[str, Any]) -> None:
    """Refuse LaunchApproval auto-resolution before any publication."""
    auto = spec.get("auto")
    if auto is True or (isinstance(auto, Mapping) and auto.get("enabled") is True):
        raise LaunchRequestError(
            "invalid_auto",
            "auto",
            "LaunchApproval cannot auto-execute",
        )


def _published_launch_result(
    request: dict[str, Any],
    gate: Any,
    *,
    gate_turn_creation: Any | None,
    reservation_id: str | None = None,
) -> LaunchRequestCreationResult:
    if gate.notification_id is None:
        raise LaunchRequestError(
            "invalid_state",
            str(gate.bundle_path),
            "published launch approval gate has no notification id",
        )
    if gate.preview_path is None:
        raise LaunchRequestError(
            "invalid_state",
            str(gate.bundle_path),
            "published launch approval gate has no preview",
        )
    return LaunchRequestCreationResult(
        request_id=str(request["request_id"]),
        notification_id=gate.notification_id,
        response_dir=gate.bundle_path,
        request_path=gate.request_path,
        preview_path=gate.preview_path,
        response_path=gate.response_path,
        request=request,
        gate_turn_creation=gate_turn_creation,
        reservation_id=reservation_id,
    )


def _release_unused_launch_reservation(request: LaunchRequestCreationResult) -> None:
    reservation_id = request.reservation_id
    if not reservation_id:
        return
    from sase.agent.staged_handoff import release_staging_reservation

    release_staging_reservation(reservation_id)


def _launch_shell_gate_spec(spec: dict[str, Any]) -> dict[str, Any]:
    shell_spec = dict(spec)
    payload = shell_spec.get("payload")
    request_payload = payload if isinstance(payload, Mapping) else {}
    shell_spec["shell"] = {
        "pending_status": "LAUNCH",
        "settled_status": "LAUNCHED",
        "accent": "#00D7D7",
        "workspace": "inherit",
        "next": {
            "fork": "session",
            "output": ["results"],
        },
        "branches": {
            "approve": {
                "status": "LAUNCHED",
                "accent": "#00D7D7",
                "prompt": launch_shell_branch_prompt("approve", request_payload),
            },
            "reject": {
                "status": "LAUNCH REJECTED",
                "accent": "#FF5F5F",
                "prompt": launch_shell_branch_prompt("reject", request_payload),
            },
            "timeout": {
                "status": "LAUNCH TIMED OUT",
                "accent": "#FFAF00",
                "prompt": launch_shell_branch_prompt("timeout", request_payload),
            },
            "stopped": {
                "status": "LAUNCH CANCELLED",
                "accent": "#FFAF00",
                "prompt": None,
            },
            "failed": {
                "status": "LAUNCH FAILED",
                "accent": "#FF5F5F",
                "prompt": launch_shell_branch_prompt("failed", request_payload),
            },
        },
    }
    return shell_spec


def _typed_plan_payload(prompt: str, *, slot_count: int) -> dict[str, Any] | None:
    """Return the typed plan to admit on approval, or ``None`` to launch directly.

    Directives count wherever they come from, so the fully expanded prompt
    decides. A prompt that launches directly is still planned as a check: a wait
    cycle or a bad ``target=`` then fails the request, not the approved launch.
    """
    from sase.agent.multi_prompt import split_segments_protecting_fences
    from sase.macro.read_only import read_only_expansion

    with read_only_expansion():
        expanded = _expand_prompt_for_typed_launch(prompt)
        fans_out = slot_count != len(split_segments_protecting_fences(expanded))
        if not _needs_typed_admission(expanded, fans_out=fans_out):
            # The planner merges a fan-out's branches, which can make valid
            # branches look like duplicate directives.
            if not fans_out:
                _prepare_typed_launch_plan(expanded)
            return None
        selected_project = _resolve_typed_launch_selected_project(expanded)
        return _prepare_typed_launch_plan(expanded, selected_project=selected_project)


def running_agent_context_requires_launch_approval() -> bool:
    """Return whether this process is running inside an agent context."""
    return bool(os.environ.get("SASE_AGENT"))


@gate_command_entrypoint
def execute_launch_gate_command(option_id: str) -> int:
    """Run a generated launch gate command through the public facade."""
    return _execute_launch_gate_command(
        option_id,
        dispatch_request=dispatch_approved_launch_request,
    )


def _default_source_surface() -> str:
    return "agent_skill" if running_agent_context_requires_launch_approval() else "cli"


__all__ = [
    "LAUNCH_REQUEST_SCHEMA_VERSION",
    "LaunchRequestCreationResult",
    "LaunchRequestError",
    "LaunchRequestResult",
    "LaunchRequestStatus",
    "StagedLaunchRequestCreationResult",
    "cancel_launch_approval_request",
    "create_launch_approval_request",
    "create_launch_approval_request_from_prompt",
    "dispatch_approved_launch_request",
    "execute_launch_gate_command",
    "launch_gate_command_script",
    "maybe_handoff_launch_approval_from_agent",
    "read_launch_request",
    "running_agent_context_requires_launch_approval",
    "stop_launch_admission",
    "wait_for_launch_approval",
]
