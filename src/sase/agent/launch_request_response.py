"""Waiting, response translation, and dispatch for launch approval requests."""

from __future__ import annotations

import json
import os
import time
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from pathlib import Path
from typing import TYPE_CHECKING, Any

from sase.agent.launch_project_scope import launch_project_scope
from sase.agent.launch_preview import LAUNCH_REQUEST_FILE
from sase.agent.launch_request_types import (
    DIRECT_TYPED_LAUNCH_KIND,
    ApprovedLaunchDispatchResult,
    LaunchRequestCreationResult,
    LaunchRequestError,
    LaunchRequestOutcome,
    LaunchRequestResult,
    LaunchRequestStatus,
    StagedLaunchRequestCreationResult,
)
from sase.notification_gates.paths import REQUEST_FILENAME

if TYPE_CHECKING:
    from sase.agent.launch_guard import LaunchUnitInput


def wait_for_launch_approval(
    request: LaunchRequestResult,
    *,
    poll_interval: float = 0.2,
) -> LaunchRequestOutcome:
    """Wait mechanically for a launch gate and translate its neutral response."""
    from sase.notification_gates.models import GateError

    if isinstance(request, StagedLaunchRequestCreationResult):
        raise LaunchRequestError(
            "invalid_state",
            request.request_id,
            "cannot wait for an unpublished staged launch request",
        )
    try:
        result = _wait_for_terminal_gate(request.response_dir, poll_interval)
    except GateError as exc:
        raise LaunchRequestError(exc.code, exc.target, str(exc)) from exc
    if result.status != "responded":
        if result.status == "failed":
            status: LaunchRequestStatus = "failed"
            message = _failed_launch_approval_message(request, result)
        else:
            status = "timed_out" if result.status == "timed_out" else "cancelled"
            message = (
                "Launch approval timed out"
                if status == "timed_out"
                else "Launch approval cancelled"
            )
        return LaunchRequestOutcome(
            status=status,
            request_id=request.request_id,
            notification_id=request.notification_id,
            selected_option_ids=(),
            message=message,
            response=result.payload,
        )
    return _launch_outcome_from_response(request, result.payload)


def _wait_for_terminal_gate(bundle_path: Path, poll_interval: float) -> Any:
    from sase.notification_gates.executor import cancel_gate
    from sase.notification_gates.hashing import load_and_verify_bundle
    from sase.notification_gates.models import GateError
    from sase.notification_gates.poller import GatePollResult, poll_gate

    if poll_interval <= 0:
        raise GateError(
            "invalid_poll_interval", "poll_interval", "poll_interval must be positive"
        )
    envelope, _adapter = load_and_verify_bundle(bundle_path)
    deadline = _gate_deadline(envelope)
    while True:
        result = poll_gate(bundle_path)
        if result is not None:
            return result
        if deadline is not None and time.monotonic() >= deadline:
            try:
                payload = cancel_gate(
                    bundle_path, reason="timeout", source="launch_requester"
                )
            except GateError as exc:
                if exc.code != "already_answered":
                    raise
                response = poll_gate(bundle_path)
                if response is not None:
                    return response
                deadline = None
                continue
            return GatePollResult("timed_out", payload)
        sleep_for = poll_interval
        if deadline is not None:
            sleep_for = min(sleep_for, max(0.0, deadline - time.monotonic()))
        time.sleep(sleep_for)


def _failed_launch_approval_message(
    request: LaunchRequestCreationResult,
    result: Any,
) -> str:
    from sase.notification_gates.failure_notifications import (
        gate_failure_action_data,
        gate_failure_requester_message,
    )
    from sase.notification_gates.hashing import load_and_verify_bundle

    failure = result.failure if isinstance(result.failure, dict) else {}
    try:
        envelope, _adapter = load_and_verify_bundle(request.response_dir)
        recovery = gate_failure_action_data(request.response_dir, envelope, failure)
    except Exception:
        recovery = {}
    return gate_failure_requester_message(
        "Launch approval execution failed",
        failure,
        recovery,
    )


def _gate_deadline(envelope: Mapping[str, Any]) -> float | None:
    configured = envelope.get("gate_timeout_seconds")
    if configured is None:
        return None
    created = float(envelope.get("created_at_unix", time.time()))
    remaining = max(0.0, created + float(configured) - time.time())
    return time.monotonic() + remaining


def cancel_launch_approval_request(
    request: LaunchRequestResult,
) -> dict[str, Any]:
    """Cancel a request that the requester no longer intends to wait for."""
    from sase.notification_gates.executor import cancel_gate
    from sase.notification_gates.models import GateError

    if isinstance(request, StagedLaunchRequestCreationResult):
        raise LaunchRequestError(
            "invalid_state",
            request.request_id,
            "cannot cancel an unpublished staged launch request",
        )
    try:
        return cancel_gate(request.response_dir, source="launch_requester")
    except GateError as exc:
        raise LaunchRequestError(exc.code, exc.target, str(exc)) from exc


@launch_project_scope()
def dispatch_approved_launch_request(
    response_dir: Path,
) -> ApprovedLaunchDispatchResult:
    """Dispatch a neutral launch bundle or an in-flight legacy request."""
    data = read_launch_request(response_dir)

    dispatch = data.get("dispatch")
    if not isinstance(dispatch, dict):
        raise LaunchRequestError(
            "invalid_request", "dispatch", "launch request has no dispatch payload"
        )
    prompt = dispatch.get("prompt")
    cwd = dispatch.get("cwd")
    if not isinstance(prompt, str) or not prompt.strip():
        raise LaunchRequestError(
            "invalid_request", "dispatch.prompt", "dispatch prompt is missing"
        )
    if not isinstance(cwd, str) or not cwd:
        raise LaunchRequestError(
            "invalid_request", "dispatch.cwd", "dispatch cwd is missing"
        )

    cwd_path = Path(cwd).expanduser()
    if not cwd_path.is_dir():
        raise LaunchRequestError(
            "invalid_request", "dispatch.cwd", f"dispatch cwd does not exist: {cwd}"
        )

    original_cwd = Path.cwd()
    try:
        os.chdir(cwd_path)
        typed_plan = data.get("typed_plan")
        if isinstance(typed_plan, dict) and typed_plan.get("units"):
            from sase.agent.launch_admission import dispatch_typed_launch_request

            return dispatch_typed_launch_request(response_dir, data)
        from sase.agent import launcher as launcher_mod

        from sase.agent.launch_submission import LEGACY_NO_SUBMISSION_STAMP
        from sase.env_contracts import SASE_LAUNCH_SUBMITTED_AT_ENV
        from sase.agent.launch_provenance import PROMPT_AUTHORSHIP_ENV

        stamp = data.get("launch_submitted_at")
        requester = data.get("requester")
        prompt_authored_by_agent = isinstance(requester, Mapping) and bool(
            requester.get("SASE_AGENT")
        )
        extra_env = {
            SASE_LAUNCH_SUBMITTED_AT_ENV: (
                stamp if isinstance(stamp, str) else LEGACY_NO_SUBMISSION_STAMP
            ),
            PROMPT_AUTHORSHIP_ENV: ("agent" if prompt_authored_by_agent else "human"),
        }
        from sase.agent.multi_prompt_launcher import MultiPromptPartialLaunchError
        from sase.agent.partial_launch import roll_back_partial_launch

        from sase.agent.launch_configured import check_reviewed_projects
        from sase.project_tags import ProjectTagError

        launch_units = _reviewed_launch_units(data)
        try:
            check_reviewed_projects(data)
            with _expanding_as_agent(prompt_authored_by_agent):
                results = launcher_mod.launch_agents_from_cwd(
                    prompt,
                    extra_env=extra_env,
                    launch_units=launch_units,
                    origin="generated",
                )
        except ProjectTagError as exc:
            raise LaunchRequestError(
                "invalid_request", "dispatch.prompt", str(exc)
            ) from exc
        except MultiPromptPartialLaunchError as exc:
            # The approver was told this launch is all-or-nothing.
            raise LaunchRequestError(
                "launch_failed", "dispatch.prompt", roll_back_partial_launch(exc)
            ) from exc
    finally:
        os.chdir(original_cwd)

    return ApprovedLaunchDispatchResult(
        request_id=str(data.get("request_id") or ""),
        results=results,
    )


def _reviewed_launch_units(
    data: Mapping[str, Any],
) -> tuple[LaunchUnitInput, ...] | None:
    """Return the segments the approver reviewed, or ``None`` to expand again.

    Requests whose prompt runs a ``$(command)`` store none, and neither do
    requests made before this field existed.
    """
    from sase.agent.launch_guard import (
        LaunchUnitsPayloadError,
        parse_launch_units_payload,
    )

    raw_units = data.get("launch_units")
    if raw_units is None:
        return None
    try:
        return parse_launch_units_payload(raw_units)
    except LaunchUnitsPayloadError as exc:
        raise LaunchRequestError("invalid_request", "launch_units", str(exc)) from exc


@contextmanager
def _expanding_as_agent(authored_by_agent: bool) -> Iterator[None]:
    """Keep an agent's ``$(command)`` inert while this process launches for it.

    The launcher expands macros here, in the approver's process, whose
    environment would otherwise mark the prompt as written by a human.
    """
    from sase.agent.launch_provenance import PROMPT_AUTHORSHIP_ENV

    if not authored_by_agent:
        yield
        return
    previous = os.environ.get(PROMPT_AUTHORSHIP_ENV)
    os.environ[PROMPT_AUTHORSHIP_ENV] = "agent"
    try:
        yield
    finally:
        if previous is None:
            os.environ.pop(PROMPT_AUTHORSHIP_ENV, None)
        else:
            os.environ[PROMPT_AUTHORSHIP_ENV] = previous


def read_launch_request(response_dir: Path) -> dict[str, Any]:
    """Read a LaunchApproval or direct typed-launch bundle, then the legacy file."""
    neutral_path = response_dir / REQUEST_FILENAME
    legacy_path = response_dir / LAUNCH_REQUEST_FILE
    request_path = neutral_path if neutral_path.is_file() else legacy_path
    try:
        data = json.loads(request_path.read_text(encoding="utf-8"))
    except FileNotFoundError as exc:
        raise LaunchRequestError(
            "invalid_request", str(request_path), "launch request is missing"
        ) from exc
    except json.JSONDecodeError as exc:
        raise LaunchRequestError(
            "invalid_request", str(request_path), "launch request is not valid JSON"
        ) from exc
    if not isinstance(data, dict):
        raise LaunchRequestError(
            "invalid_request", str(request_path), "launch request must be an object"
        )

    if request_path == neutral_path:
        kind = data.get("kind")
        if kind not in {"launch", DIRECT_TYPED_LAUNCH_KIND}:
            raise LaunchRequestError(
                "invalid_request",
                str(request_path),
                "bundle is not a launch request",
            )
        payload = data.get("payload")
        if not isinstance(payload, dict):
            raise LaunchRequestError(
                "invalid_request",
                str(request_path),
                "launch request payload must be an object",
            )
        return payload
    return data


def _launch_outcome_from_response(
    request: LaunchRequestCreationResult, response: dict[str, Any]
) -> LaunchRequestOutcome:
    raw_selected = response.get("selected_option_ids")
    option_results = response.get("option_results")
    if (
        not isinstance(raw_selected, list)
        or len(raw_selected) != 1
        or not isinstance(raw_selected[0], str)
        or not isinstance(option_results, list)
    ):
        raise LaunchRequestError(
            "invalid_response",
            str(request.response_path),
            "launch response must select exactly one option",
        )
    selected_option_ids = tuple(raw_selected)
    option_id = selected_option_ids[0]
    result = next(
        (
            entry.get("result")
            for entry in option_results
            if isinstance(entry, Mapping) and entry.get("id") == option_id
        ),
        None,
    )
    if not isinstance(result, dict):
        raise LaunchRequestError(
            "invalid_response",
            str(request.response_path),
            "launch response is missing its selected option result",
        )
    translated_response = dict(response)
    feedback = response.get("feedback")
    if not isinstance(feedback, str) or not feedback:
        legacy_feedback = result.get("feedback")
        feedback = legacy_feedback if isinstance(legacy_feedback, str) else None
    if feedback:
        translated_response["feedback"] = feedback
    if option_id == "approve":
        if result.get("dispatch_status") == "failed":
            status: LaunchRequestStatus = "dispatch_failed"
            message = str(result.get("dispatch_error") or "Launch dispatch failed")
        elif result.get("dispatch_status") == "launched":
            status = "approved"
            count = int(result.get("launched_count") or 0)
            message = (
                f"Launch approved and dispatched {count} agent"
                f"{'s' if count != 1 else ''}"
            )
        else:
            raise LaunchRequestError(
                "invalid_response",
                str(request.response_path),
                "approved launch response has no dispatch status",
            )
    elif option_id == "reject":
        # A rejection carrying a note stays its own reported status, so the
        # waiting agent can tell "no" apart from "no, and here is why".
        status = "feedback" if feedback else "rejected"
        message = "Launch rejected with feedback" if feedback else "Launch rejected"
    elif option_id == "feedback":
        # Legacy only: a launch gate created before feedback became a
        # declared input on `reject` answered through a third option id.
        status = "feedback"
        message = "Launch rejected with feedback"
    else:
        raise LaunchRequestError(
            "invalid_response",
            str(request.response_path),
            f"unsupported launch response option: {option_id}",
        )
    return LaunchRequestOutcome(
        status=status,
        request_id=request.request_id,
        notification_id=request.notification_id,
        selected_option_ids=selected_option_ids,
        message=message,
        response=translated_response,
    )
