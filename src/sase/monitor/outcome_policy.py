"""Load, freeze, and apply versioned monitor outcome policies."""

from __future__ import annotations

from collections.abc import Mapping
import json
from pathlib import Path
from typing import Any

from sase.core.continuation_facade import (
    freeze_continuation_policy,
    validate_continuation_policy,
)
from sase.core.continuation_wire import (
    CONTINUATION_WIRE_SCHEMA_VERSION,
    ContinuationAction,
    ContinuationEvidencePolicy,
    JsonObject,
    MonitorOutcome,
)

from .request import StartMonitorRequest
from .result_projection import LEGACY_NEXT_OUTPUT, NEXT_OUTPUT_CHOICES

_POLICY_OUTCOMES: tuple[MonitorOutcome, ...] = (
    "completed",
    "failed",
    "timeout",
    "stopped",
    "lost",
)
_CANCELLED_OUTCOMES = frozenset({"stopped", "lost"})


def load_outcome_policy_file(path: str) -> JsonObject:
    """Parse and validate a JSON/YAML outcome-policy file without evaluating code."""

    policy_path = Path(path).expanduser()
    try:
        raw = policy_path.read_bytes()
    except OSError as exc:
        raise ValueError(f"could not read -P/--policy file: {exc}") from exc
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise ValueError(f"-P/--policy {path!r} is not valid UTF-8: {exc}") from exc
    try:
        payload = json.loads(text)
    except json.JSONDecodeError:
        from sase._yaml_safe import yaml_safe_load

        try:
            payload = yaml_safe_load(text)
        except Exception as exc:
            raise ValueError(
                f"-P/--policy {path!r} is not JSON or YAML: {exc}"
            ) from exc
    if not isinstance(payload, dict):
        raise ValueError("-P/--policy file must contain a JSON/YAML object")
    try:
        return validate_continuation_policy(payload)
    except (TypeError, ValueError) as exc:
        raise ValueError(
            f"-P/--policy {path!r} is not a valid outcome policy: {exc}"
        ) from exc


def freeze_start_outcome_policy(
    request: StartMonitorRequest,
    *,
    inherited_model: str | None = None,
    inherited_effort: str | None = None,
    prepared_completion_accept: str | None = None,
) -> JsonObject | None:
    """Freeze every outcome branch for *request* before claim changes.

    Returns ``None`` when the start is fire-and-forget with no profile, policy,
    next action, or prepared completion intent.
    """

    if not _requires_frozen_policy(request):
        return None
    freeze_request: dict[str, Any] = {
        "schema_version": CONTINUATION_WIRE_SCHEMA_VERSION,
        "explicit_policy": request.outcome_policy,
        "profile": request.profile,
        "shared_next": request.next_action,
        "shared_model": request.next_model,
        "cli_model": request.next_model,
        "cli_evidence": request.cli_evidence,
        "inherited_model": inherited_model,
        "inherited_effort": inherited_effort,
        "prepared_completion_ref": request.completion_ref,
        "prepared_completion_accept": prepared_completion_accept,
    }
    return freeze_continuation_policy(freeze_request)


def inherited_route_from_meta(
    meta: Mapping[str, Any] | None,
) -> tuple[str | None, str | None]:
    """Return the parent agent's model and effort, if recorded."""

    if not meta:
        return None, None
    model = _optional_text(meta.get("model"))
    effort = _optional_text(meta.get("reasoning_effort"))
    if effort is not None:
        from sase.llm_provider.registry import honoured_reasoning_effort

        effort = honoured_reasoning_effort(
            _optional_text(meta.get("llm_provider")),
            effort,
            model=model,
        )
    return model, effort


def settlement_policy_decision(
    artifacts_dir: str,
    meta: Mapping[str, Any],
    monitor_state: str,
) -> JsonObject:
    """Return the frozen or reconstructed decision for *monitor_state*."""

    outcome = _settlement_outcome(monitor_state)
    frozen = _load_frozen_policy(artifacts_dir, meta)
    if frozen is not None:
        branches = frozen.get("branches")
        if isinstance(branches, Mapping):
            selected = branches.get(outcome) or branches.get("failed")
            if isinstance(selected, Mapping):
                return dict(selected)
    return _legacy_decision(meta, outcome)


def restart_policy_decision(
    artifacts_dir: str, meta: Mapping[str, Any]
) -> JsonObject | None:
    """Return what follows the command of *meta* if a restart cuts it off.

    A monitor from before policies had a branch for that falls back to the next
    action that it recorded. ``None`` means that its policy cannot be read.
    """
    branches = _frozen_branches(artifacts_dir, meta)
    if branches is None:
        return None
    if "restarted" not in branches:
        return _legacy_decision(meta, "unknown")
    branch = branches["restarted"]
    return dict(branch) if isinstance(branch, Mapping) else None


def completes_by_host(artifacts_dir: str, meta: Mapping[str, Any]) -> bool | None:
    """Return whether SASE may finish the work by itself after some outcome.

    ``None`` means that its policy cannot be read.
    """
    if _optional_text(meta.get("monitor_completion_ref")) is not None:
        return True
    branches = _frozen_branches(artifacts_dir, meta)
    if branches is None:
        return None
    return any(
        isinstance(branch, Mapping) and frozen_action(branch) == "complete"
        for branch in branches.values()
    )


def apply_frozen_branch(
    artifacts_dir: str,
    meta: dict[str, Any],
    decision: Mapping[str, Any],
) -> None:
    """Write the resolved continue-branch fields onto the monitor member."""

    from sase.axe.run_agent_helpers_artifacts import update_meta_field

    next_action = _optional_text(decision.get("next_action"))
    if next_action:
        meta["monitor_next_action"] = next_action
        update_meta_field(artifacts_dir, "monitor_next_action", next_action)
    next_model = _followup_model(
        decision,
        meta=meta,
        frozen=_load_frozen_policy(artifacts_dir, meta),
    )
    if next_model:
        meta["monitor_next_model"] = next_model
        update_meta_field(artifacts_dir, "monitor_next_model", next_model)
    evidence = _evidence_policy(decision.get("evidence_policy"))
    if evidence:
        meta["monitor_next_output"] = evidence
        update_meta_field(artifacts_dir, "monitor_next_output", evidence)


def should_launch_frozen_followup(
    decision: Mapping[str, Any],
    monitor_state: str,
) -> bool:
    """Return whether ordinary follow-up launch should run for *decision*."""

    return monitor_state not in _CANCELLED_OUTCOMES and decision_continues(decision)


def decision_continues(decision: Mapping[str, Any]) -> bool:
    """Return whether *decision* names a follow-up agent."""
    return decision.get("action") == "continue" and bool(
        _optional_text(decision.get("next_action"))
    )


def frozen_action(decision: Mapping[str, Any]) -> ContinuationAction:
    """Return the resolved continuation action, defaulting to ``none``."""

    action = decision.get("action")
    if action in {"continue", "none", "complete"}:
        return action
    return "none"


def _requires_frozen_policy(request: StartMonitorRequest) -> bool:
    return bool(
        request.outcome_policy
        or request.profile
        or request.next_action
        or request.completion_ref
        or request.cli_evidence
    )


def _load_frozen_policy(
    artifacts_dir: str,
    meta: Mapping[str, Any],
) -> JsonObject | None:
    inline = meta.get("continuation_frozen_policy")
    if isinstance(inline, Mapping):
        return dict(inline)
    from sase.continuation_capture.policy import load_frozen_outcome_policy

    return load_frozen_outcome_policy(artifacts_dir)


def _frozen_branches(
    artifacts_dir: str, meta: Mapping[str, Any]
) -> Mapping[str, Any] | None:
    """Return the branches of the frozen policy, which are empty without one.

    A loss of power can damage the policy that the metadata names. That is
    ``None``, and not the same as a monitor that never had one.
    """
    frozen = _load_frozen_policy(artifacts_dir, meta)
    if frozen is None:
        return None if meta.get("continuation_outcome_policy_ref") else {}
    branches = frozen.get("branches")
    return branches if isinstance(branches, Mapping) else None


def _legacy_decision(meta: Mapping[str, Any], outcome: MonitorOutcome) -> JsonObject:
    next_action = _optional_text(meta.get("monitor_next_action"))
    cancelled = outcome in _CANCELLED_OUTCOMES
    action: ContinuationAction = "none" if cancelled or not next_action else "continue"
    reasons = ["legacy_record"]
    if cancelled:
        reasons.append("cancelled_or_lost_outcome_does_not_auto_continue")
    evidence = _evidence_policy(meta.get("monitor_next_output")) or LEGACY_NEXT_OUTPUT
    effort = _optional_text(meta.get("reasoning_effort"))
    if effort is not None:
        from sase.llm_provider.registry import honoured_reasoning_effort

        effort = honoured_reasoning_effort(
            _optional_text(meta.get("llm_provider")),
            effort,
            model=_optional_text(meta.get("model")),
        )
    return {
        "schema_version": CONTINUATION_WIRE_SCHEMA_VERSION,
        "outcome": outcome,
        "branch": outcome if outcome != "unknown" else "failed",
        "action": action,
        "evidence_policy": evidence,
        "next_action": None if cancelled else next_action,
        "model": _optional_text(meta.get("monitor_next_model")),
        "effort": effort,
        "completion_ref": _optional_text(meta.get("monitor_completion_ref")),
        "launchable": action == "continue" and bool(next_action),
        "reasons": reasons,
    }


def _settlement_outcome(monitor_state: str) -> MonitorOutcome:
    if monitor_state in _POLICY_OUTCOMES:
        return monitor_state  # type: ignore[return-value]
    return "unknown"


def _followup_model(
    decision: Mapping[str, Any],
    *,
    meta: Mapping[str, Any] | None = None,
    frozen: Mapping[str, Any] | None = None,
) -> str | None:
    model = _optional_text(decision.get("model"))
    effort = _optional_text(decision.get("effort"))
    if model and effort and "@" not in model and meta is not None:
        if not _decision_effort_is_explicit(meta, decision, frozen):
            from sase.llm_provider.registry import honoured_reasoning_effort

            starter_model = _optional_text(meta.get("model"))
            provider = (
                _optional_text(meta.get("llm_provider"))
                if model == starter_model
                else None
            )
            effort = honoured_reasoning_effort(provider, effort, model=model)
    if model and effort and "@" not in model:
        return f"{model}@{effort}"
    return model


def _decision_effort_is_explicit(
    meta: Mapping[str, Any],
    decision: Mapping[str, Any],
    frozen: Mapping[str, Any] | None,
) -> bool:
    """Return whether a settled decision's effort was explicitly authored."""
    explicit_policy = (
        frozen.get("explicit_policy") if isinstance(frozen, Mapping) else None
    )
    if isinstance(explicit_policy, Mapping):
        branch = _optional_text(decision.get("branch")) or _optional_text(
            decision.get("outcome")
        )
        candidates: list[Mapping[str, Any]] = []
        if branch is not None:
            branch_policy = explicit_policy.get(branch)
            if isinstance(branch_policy, Mapping):
                candidates.append(branch_policy)
        for branch_policy in candidates:
            if _optional_text(branch_policy.get("model")) is not None:
                return True
            if _optional_text(branch_policy.get("effort")) is not None:
                return True
    monitor_next_model = _optional_text(meta.get("monitor_next_model"))
    if monitor_next_model:
        from sase.macro.effort import split_model_effort

        _, monitor_effort = split_model_effort(monitor_next_model)
        if monitor_effort is not None:
            return True
    return False


def _evidence_policy(value: object) -> ContinuationEvidencePolicy | None:
    if isinstance(value, str) and value in NEXT_OUTPUT_CHOICES:
        return value  # type: ignore[return-value]
    return None


def _optional_text(value: object) -> str | None:
    if not isinstance(value, str):
        return None
    stripped = value.strip()
    return stripped or None


__all__ = [
    "apply_frozen_branch",
    "completes_by_host",
    "decision_continues",
    "freeze_start_outcome_policy",
    "frozen_action",
    "inherited_route_from_meta",
    "load_outcome_policy_file",
    "restart_policy_decision",
    "settlement_policy_decision",
    "should_launch_frozen_followup",
]
