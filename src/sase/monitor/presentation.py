"""Compact presentation helpers for monitor results and continuations."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Literal

from sase.monitor_state import (
    MONITOR_HANDOFF_FOLLOWUP_OUTCOMES,
    MONITOR_HELD_STATE,
    monitor_state_is_terminal,
)

from .models import MONITOR_FOLLOWUP_DEGRADED_OUTCOME
from .naming import default_label

HOST_COMPLETED_OUTCOME = "host-completed"
HOST_COMPLETION_FINALIZING_STATUS = "finalizing"
HOST_COMPLETION_DONE_STATUS = "completed_by_host"


def monitor_result_summary(
    *,
    monitor_state: str | None,
    exit_code: int | None = None,
    profile: str | None = None,
    stage_held: bool = False,
) -> str:
    """Return a compact human summary of the monitor command outcome."""
    if stage_held:
        return "Never ran; its handoff was not adopted"
    if monitor_state == "running":
        return "Command running"
    if monitor_state == "completed":
        if profile == "verify":
            return "Required checks passed"
        return "Command completed"
    if monitor_state == "failed":
        if exit_code is not None:
            return f"Command failed (exit {exit_code})"
        return "Command failed"
    if monitor_state == "timeout":
        return "Command timed out"
    if monitor_state == "stopped":
        return "Stopped by request"
    if monitor_state == "lost":
        return "Outcome unknown; supervisor lost"
    return "Outcome pending"


def monitor_next_summary(
    *,
    monitor_state: str | None,
    next_action: str | None = None,
    next_model: str | None = None,
    followup_agent: str | None = None,
    followup_outcome: str | None = None,
    followup_error: str | None = None,
    followup_degraded_reason: str | None = None,
    completion_ref: str | None = None,
    host_completion_status: str | None = None,
    host_completion_message: str | None = None,
    stage_held: bool = False,
) -> str:
    """Return a compact human summary of the continuation disposition."""
    if stage_held:
        return "On hold until the handoff is adopted"
    if followup_outcome == HOST_COMPLETED_OUTCOME:
        return "Completed by host"
    if host_completion_status == HOST_COMPLETION_DONE_STATUS:
        return host_completion_message or "Completed by host"
    if host_completion_status == HOST_COMPLETION_FINALIZING_STATUS:
        return "Finalizing"
    if followup_error:
        return f"Needs attention - {followup_error}"
    if followup_outcome == MONITOR_FOLLOWUP_DEGRADED_OUTCOME:
        reason = followup_degraded_reason or "degraded workspace"
        if followup_agent:
            return f"Continuing - {followup_agent} - {reason}"
        return f"Continuing - {reason}"
    if followup_agent:
        model = next_model or "inherited model"
        return f"Continuing - {followup_agent} - {model}"
    if completion_ref and monitor_state == "completed":
        return "Finalizing"
    if monitor_state in {"stopped", "lost"}:
        return "No continuation"
    if next_action:
        model = next_model or "inherited model"
        return f"Ready to continue - {model}"
    return "None"


#: How a plain-language monitor sentence should read at a glance.
MonitorTone = Literal["neutral", "active", "warning", "success", "failure"]


@dataclass(frozen=True, slots=True)
class MonitorName:
    """The words that name one monitor, and where they came from."""

    text: str
    source: Literal["label", "command", "fallback"]
    #: Whether ``text`` already holds the complete command.
    is_whole_command: bool = False


@dataclass(frozen=True, slots=True)
class MonitorSentence:
    """One plain-language fact about a monitor."""

    text: str
    tone: MonitorTone = "neutral"


@dataclass(frozen=True, slots=True)
class _MonitorFollowup:
    """What happens after a monitor, and how to introduce its instructions."""

    sentence: MonitorSentence
    #: Heading for the recorded next action while it still describes the plan,
    #: or ``""`` when the sentence introduces it. ``None`` means that the action
    #: did not decide this outcome, so it does not belong beside the sentence.
    instructions_label: str | None = None


def monitor_name(
    label: str | None,
    command: str | None,
    *,
    fallback: str,
) -> MonitorName:
    """Name a monitor by its authored label, else its command, else *fallback*.

    A label that :func:`default_label` derived is only the command's first
    word, so the command's first line names the monitor better.
    """
    authored = " ".join((label or "").split())
    body = (command or "").strip()
    if authored and not (body and authored == default_label(body)):
        return MonitorName(authored, "label", is_whole_command=authored == body)
    if body:
        first, _, rest = body.partition("\n")
        first = first.strip()
        return MonitorName(
            f"{first} …" if rest else first, "command", is_whole_command=not rest
        )
    return MonitorName(fallback, "fallback")


def monitor_progress_sentence(
    *,
    monitor_state: str | None,
    elapsed: str | None = None,
    limit: str | None = None,
    idle_limit: str | None = None,
    deadline: str | None = None,
    near_limit: bool = False,
    exit_code: int | None = None,
    profile: str | None = None,
) -> MonitorSentence:
    """Say what the command is doing now, or how it ended.

    Durations and the deadline arrive already formatted; ``None`` means that
    the record does not say, and the sentence leaves the fact out.
    """
    if monitor_state == MONITOR_HELD_STATE:
        return MonitorSentence(
            "Never ran. The handoff needs re-adoption.", tone="warning"
        )
    if monitor_state == "staged":
        return MonitorSentence("Waiting to start.")
    if monitor_state == "running":
        text = f"Running for {elapsed}" if elapsed else "Running"
        limits: list[str] = []
        if limit:
            limits.append(f"after {limit}" + (f", at {deadline}" if deadline else ""))
        if idle_limit:
            limits.append(f"after {idle_limit} without output")
        if limits:
            text += f" · gives up {' or '.join(limits)}"
        return MonitorSentence(text, tone="warning" if near_limit else "active")
    after = f" after {elapsed}" if elapsed else ""
    if monitor_state == "completed":
        took = f" in {elapsed}" if elapsed else ""
        if profile == "verify":
            return MonitorSentence(f"Required checks passed{took}", tone="success")
        bound = f" (limit {limit})" if limit else ""
        return MonitorSentence(f"Finished{took}{bound}", tone="success")
    if monitor_state == "failed":
        code = f" with exit code {exit_code}" if exit_code is not None else ""
        return MonitorSentence(f"Failed{code}{after}", tone="failure")
    if monitor_state == "timeout":
        return MonitorSentence(f"Timed out{after}", tone="failure")
    if monitor_state == "stopped":
        return MonitorSentence(f"Stopped by request{after}")
    if monitor_state == "lost":
        return MonitorSentence(f"Lost{after}. The result is unknown.", tone="failure")
    if monitor_state:
        return MonitorSentence(f"Reported state: {monitor_state}")
    return MonitorSentence("No state reported yet.")


def monitor_followup_story(
    *,
    monitor_state: str | None,
    settling: bool = False,
    profile: str | None = None,
    policy_digest: str | None = None,
    next_action: str | None = None,
    next_model: str | None = None,
    completion_ref: str | None = None,
    followup_agent: str | None = None,
    followup_outcome: str | None = None,
    followup_error: str | None = None,
    followup_degraded_reason: str | None = None,
    host_completion_status: str | None = None,
    host_completion_message: str | None = None,
) -> _MonitorFollowup:
    """Say what follows the command, preferring recorded outcomes to plans.

    Pass only fully loaded facts: an absent *next_action* here means that none
    was recorded. The policy itself is never evaluated. Its digest shows only
    that some outcome may have its own branch.
    """
    if monitor_state == MONITOR_HELD_STATE:
        return _followup("On hold until the handoff is adopted", "warning")
    if (
        followup_outcome == HOST_COMPLETED_OUTCOME
        or host_completion_status == HOST_COMPLETION_DONE_STATUS
    ):
        return _followup(host_completion_message or "Completed by host", "success")
    if host_completion_status == HOST_COMPLETION_FINALIZING_STATUS:
        return _followup("Finalizing", "active")
    if followup_outcome in MONITOR_HANDOFF_FOLLOWUP_OUTCOMES or (
        followup_agent and not followup_error
    ):
        text = f"Continued by {followup_agent or 'a follow-up agent'}"
        if next_model:
            text += f" on {next_model}"
        if followup_degraded_reason:
            text += f" ({followup_degraded_reason})"
        return _followup(text, "active")
    if followup_error:
        return _followup(f"Needs attention: {followup_error}", "warning")
    if followup_outcome == "not-launchable":
        return _followup("Needs attention: the follow-up could not launch", "warning")
    if followup_outcome == "hijacked":
        return _followup("No follow-up started. The agent was hijacked.")
    if followup_outcome:
        return _followup("No follow-up started")

    requested = bool(next_action or completion_ref or profile or policy_digest)
    if monitor_state_is_terminal(monitor_state):
        if settling:
            return _followup("Deciding what happens next", "active")
        return _followup(
            "No follow-up recorded" if requested else "No follow-up requested"
        )

    if completion_ref:
        return _followup(
            "SASE can finish eligible work on success. Otherwise it requests recovery.",
            instructions_label="Recovery instructions",
        )
    if next_action:
        return _followup(
            f"Planned follow-up on {next_model or 'the inherited model'}",
            instructions_label="",
        )
    if profile == "verify":
        return _followup(
            "A failure or timeout starts recovery. Success needs no follow-up."
        )
    if requested:
        return _followup("Next step depends on the result")
    return _followup("No follow-up requested")


def _followup(
    text: str,
    tone: MonitorTone = "neutral",
    *,
    instructions_label: str | None = None,
) -> _MonitorFollowup:
    return _MonitorFollowup(MonitorSentence(text, tone), instructions_label)


def monitor_evidence_summary(
    *,
    next_output: str | None,
    output_truncated: bool = False,
    diagnostic_manifest_ref: str | None = None,
    retained_log_ref: str | None = None,
    monitor_result_ref: str | None = None,
    checkpoint_ref: str | None = None,
) -> str:
    """Return a compact human summary of retained evidence."""
    mode = next_output or "auto"
    details: list[str] = []
    if diagnostic_manifest_ref:
        details.append("diagnostics")
    if monitor_result_ref:
        details.append("result ref")
    if checkpoint_ref:
        details.append("checkpoint")
    if retained_log_ref:
        details.append("retained log")
    if output_truncated:
        details.append("truncated")
    if details:
        return f"{mode} - {', '.join(details)}"
    if mode == "file":
        return "file - refs and log locators"
    if mode == "none":
        return "none - inspect on demand"
    if mode == "tail":
        return "tail - retained output tail"
    return "auto - outcome-aware evidence"


def monitor_result_object(
    *,
    monitor_state: str | None,
    exit_code: int | None = None,
    profile: str | None = None,
    stage_held: bool = False,
) -> dict[str, Any]:
    """Return the JSON object for the monitor result view model."""
    return {
        "state": monitor_state,
        "exit_code": exit_code,
        "profile": profile,
        "summary": monitor_result_summary(
            monitor_state=monitor_state,
            exit_code=exit_code,
            profile=profile,
            stage_held=stage_held,
        ),
    }


def monitor_continuation_object(
    *,
    monitor_state: str | None,
    next_action: str | None = None,
    next_model: str | None = None,
    next_output: str | None = None,
    followup_agent: str | None = None,
    followup_outcome: str | None = None,
    followup_error: str | None = None,
    followup_degraded_reason: str | None = None,
    followup_prompt_path: str | None = None,
    completion_ref: str | None = None,
    host_completion_status: str | None = None,
    host_completion_message: str | None = None,
    host_completion_reason: str | None = None,
    continuation_node_ref: str | None = None,
    continuation_manifest_ref: str | None = None,
    checkpoint_ref: str | None = None,
    stage_held: bool = False,
) -> dict[str, Any]:
    """Return the JSON object for the monitor continuation view model."""
    return {
        "next_action": next_action,
        "next_model": next_model,
        "next_output": next_output,
        "followup_agent": followup_agent,
        "followup_outcome": followup_outcome,
        "followup_error": followup_error,
        "followup_degraded_reason": followup_degraded_reason,
        "followup_prompt_path": followup_prompt_path,
        "completion_ref": completion_ref,
        "host_completion_status": host_completion_status,
        "host_completion_message": host_completion_message,
        "host_completion_reason": host_completion_reason,
        "checkpoint_ref": checkpoint_ref,
        "continuation_node_ref": continuation_node_ref,
        "continuation_manifest_ref": continuation_manifest_ref,
        "summary": monitor_next_summary(
            monitor_state=monitor_state,
            next_action=next_action,
            next_model=next_model,
            followup_agent=followup_agent,
            followup_outcome=followup_outcome,
            followup_error=followup_error,
            followup_degraded_reason=followup_degraded_reason,
            completion_ref=completion_ref,
            host_completion_status=host_completion_status,
            host_completion_message=host_completion_message,
            stage_held=stage_held,
        ),
    }


def monitor_evidence_object(
    *,
    next_output: str | None,
    output_truncated: bool = False,
    diagnostic_manifest_ref: str | None = None,
    retained_log_ref: str | None = None,
    monitor_result_id: str | None = None,
    monitor_result_ref: str | None = None,
    checkpoint_ref: str | None = None,
    requested_output: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Return the JSON object for the monitor evidence view model."""
    return {
        "mode": next_output or "auto",
        "diagnostic_manifest_ref": diagnostic_manifest_ref,
        "retained_log_ref": retained_log_ref,
        "monitor_result_id": monitor_result_id,
        "monitor_result_ref": monitor_result_ref,
        "checkpoint_ref": checkpoint_ref,
        "output_truncated": output_truncated,
        "requested_output": requested_output,
        "summary": monitor_evidence_summary(
            next_output=next_output,
            output_truncated=output_truncated,
            diagnostic_manifest_ref=diagnostic_manifest_ref,
            retained_log_ref=retained_log_ref,
            monitor_result_ref=monitor_result_ref,
            checkpoint_ref=checkpoint_ref,
        ),
    }


def monitor_context_budget_object(
    *,
    budget_decision_path: str | None = None,
) -> dict[str, Any]:
    """Return the JSON object for context-budget evidence."""
    return {
        "budget_decision_path": budget_decision_path,
        "summary": "Budget decision recorded" if budget_decision_path else "Inherited",
    }


__all__ = [
    "HOST_COMPLETED_OUTCOME",
    "HOST_COMPLETION_DONE_STATUS",
    "HOST_COMPLETION_FINALIZING_STATUS",
    "MonitorName",
    "MonitorSentence",
    "MonitorTone",
    "monitor_context_budget_object",
    "monitor_continuation_object",
    "monitor_evidence_object",
    "monitor_evidence_summary",
    "monitor_followup_story",
    "monitor_name",
    "monitor_next_summary",
    "monitor_progress_sentence",
    "monitor_result_object",
    "monitor_result_summary",
]
