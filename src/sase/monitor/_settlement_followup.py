"""Monitor follow-up settlement and continuation disposition."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any

from sase.axe.run_agent_helpers_artifacts import update_meta_field, update_meta_fields
from sase.continuation_capture.rollout import (
    monitor_continuation_records_enabled_for_meta,
)
from sase.core.runner_slots import (
    MONITOR_INHERITED_QUEUE_WEIGHT_EXPLICIT_KEY,
    MONITOR_INHERITED_QUEUE_WEIGHT_KEY,
    MONITOR_QUEUE_WEIGHT_OVERRIDDEN_KEY,
    inheritable_queue_weight,
    notify_runner_slot_state_changed,
)
from sase.turns.settlement import (
    TurnSettlementConfig,
    record_canceled_followup,
    record_turn_followup_outcome,
    settle_turn_claim_and_followup,
)

from ._settlement_retention import keep_monitor_claim, release_monitor_claim
from .followup import FollowupLaunchResult, launch_followup_agent
from .host_completion import HOST_COMPLETED_OUTCOME, settle_host_completion
from .interrupt_settlement import (
    close_followup,
    deciding_interrupt,
    record_interrupt,
)
from .launch_evidence import FollowupLaunchEvidence, fence_open_deliveries
from .models import MONITOR_FOLLOWUP_DEGRADED_OUTCOME, MonitorState
from .naming import short_monitor_id
from .output import OutputCapture
from .restart_loss import (
    choose_followup_starter,
    followup_refusal,
    forget_followup_starter,
    restart_plan,
    was_lost_to_restart,
)
from .worktree_recovery import snapshot_worktree_recovery_diff

LOST_FOLLOWUP_ERROR = (
    "follow-up not launched because the monitor command outcome is unknown"
)

FollowupLauncher = Callable[..., bool | FollowupLaunchResult]

_MONITOR_SETTLEMENT_CONFIG = TurnSettlementConfig(
    next_action_field="monitor_next_action",
    agent_field="monitor_followup_agent",
    outcome_field="monitor_followup_outcome",
    error_field="monitor_followup_error",
    degraded_reason_field="monitor_followup_degraded_reason",
    prompt_path_field="monitor_followup_prompt_path",
    canceled_reason_field="monitor_followup_canceled_reason",
    lost_state="lost",
    stopped_state="stopped",
    lost_followup_error=LOST_FOLLOWUP_ERROR,
    degraded_outcome=MONITOR_FOLLOWUP_DEGRADED_OUTCOME,
    fallback_followup_error="follow-up launch failed",
    missing_project_error=(
        "could not resolve the monitor's project from its artifacts path"
    ),
)


@dataclass(frozen=True, slots=True)
class _MonitorFollowupSettlementResult:
    """Disposition recorded while settling a monitor follow-up."""

    error: str | None = None
    launch_result: FollowupLaunchResult | None = None
    hijack_handled: bool = False
    hijack_settled: bool = False
    hijack_id: str | None = None


def settle_claim_and_followup_under_lane_lock(
    artifacts_dir: str,
    meta: dict[str, Any],
    *,
    monitor_state: MonitorState,
    exit_code: int | None,
    elapsed_seconds: float,
    capture: OutputCapture,
    timeout_kind: str | None,
    project_name: str | None,
    transfer_from_pid: int | None = None,
    launch_followup: FollowupLauncher | None = None,
) -> _MonitorFollowupSettlementResult:
    """Settle follow-up while holding the monitor lane if it can be resolved.

    Callers that already hold ``log_file_lock(monitor_lane_lock_path(...))``
    must call :func:`settle_claim_and_followup` directly.
    """
    lane = meta.get("agent_session")
    if (
        isinstance(project_name, str)
        and project_name
        and isinstance(lane, str)
        and lane
    ):
        from sase.agent.hijack.locks import acquire_monitor_lane_lock

        from ._proc_adapter_helpers import require_member

        with acquire_monitor_lane_lock(project_name, lane):
            require_member(artifacts_dir, meta.get("monitor_id"))
            return settle_claim_and_followup(
                artifacts_dir,
                meta,
                monitor_state=monitor_state,
                exit_code=exit_code,
                elapsed_seconds=elapsed_seconds,
                capture=capture,
                timeout_kind=timeout_kind,
                project_name=project_name,
                transfer_from_pid=transfer_from_pid,
                launch_followup=launch_followup,
            )
    return settle_claim_and_followup(
        artifacts_dir,
        meta,
        monitor_state=monitor_state,
        exit_code=exit_code,
        elapsed_seconds=elapsed_seconds,
        capture=capture,
        timeout_kind=timeout_kind,
        project_name=project_name,
        transfer_from_pid=transfer_from_pid,
        launch_followup=launch_followup,
    )


def _return_borrowed_units(artifacts_dir: str, meta: dict[str, Any]) -> None:
    """Put a finished monitor back on the weight that its follow-up starts with.

    A granted role ends with the monitor. The follow-up starts while the monitor
    is still a live record and shares its claim, so it would keep those units.
    A monitor that held nothing has nothing to return.
    """
    if meta.get(MONITOR_QUEUE_WEIGHT_OVERRIDDEN_KEY) is not True or not meta.get(
        "queue_weight"
    ):
        return
    weight, explicit = inheritable_queue_weight(meta)
    fields = (
        {}
        if weight is None
        else {"queue_weight": weight, "queue_weight_explicit": explicit}
    )
    removed = (
        "queue_weight",
        "queue_weight_explicit",
        MONITOR_QUEUE_WEIGHT_OVERRIDDEN_KEY,
        MONITOR_INHERITED_QUEUE_WEIGHT_KEY,
        MONITOR_INHERITED_QUEUE_WEIGHT_EXPLICIT_KEY,
    )
    for key in removed:
        meta.pop(key, None)
    meta.update(fields)
    update_meta_fields(artifacts_dir, fields, remove_keys=removed)
    notify_runner_slot_state_changed()


def settle_claim_and_followup(
    artifacts_dir: str,
    meta: dict[str, Any],
    *,
    monitor_state: MonitorState,
    exit_code: int | None,
    elapsed_seconds: float,
    capture: OutputCapture,
    timeout_kind: str | None,
    project_name: str | None,
    transfer_from_pid: int | None = None,
    launch_followup: FollowupLauncher | None = None,
) -> _MonitorFollowupSettlementResult:
    """Launch/record follow-up disposition and dispose of the monitor claim."""
    # Deferred: the hijack checkpoint pulls in ``sase.agent.hijack``, which
    # must stay out of the TUI startup import closure.
    from .hijack_settlement import settle_monitor_hijack

    hijack = settle_monitor_hijack(
        artifacts_dir,
        meta,
        monitor_state=monitor_state,
        project_name=project_name,
    )
    if hijack.handled:
        return _MonitorFollowupSettlementResult(
            error=hijack.error,
            hijack_handled=True,
            hijack_settled=hijack.settled,
            hijack_id=hijack.hijack_id,
        )

    _return_borrowed_units(artifacts_dir, meta)
    launcher = launch_followup or launch_followup_agent
    captured_launch_result: FollowupLaunchResult | None = None

    def launch_and_capture(*args: Any, **kwargs: Any) -> FollowupLaunchResult:
        nonlocal captured_launch_result
        from ._proc_adapter_helpers import require_member

        if meta.get("monitor_id"):
            require_member(artifacts_dir, meta["monitor_id"])
        raw = launcher(*args, **kwargs)
        captured_launch_result = _coerce_monitor_followup_result(raw, meta)
        return captured_launch_result

    launch_kwargs: dict[str, Any] = {
        "monitor_state": monitor_state,
        "exit_code": exit_code,
        "elapsed_seconds": elapsed_seconds,
        "capture": capture,
        "timeout_kind": timeout_kind,
        "project_name": project_name,
        "transfer_from_pid": transfer_from_pid,
    }

    def settle_turn(shell_state: str) -> _MonitorFollowupSettlementResult:
        error = settle_turn_claim_and_followup(
            artifacts_dir,
            meta,
            shell_state=shell_state,
            project_name=project_name,
            config=_MONITOR_SETTLEMENT_CONFIG,
            release_claim=_make_retention_release_claim(artifacts_dir),
            launch_followup=launch_and_capture,
            launch_kwargs=launch_kwargs,
            update_meta_field=update_meta_field,
        )
        return _MonitorFollowupSettlementResult(
            error=error, launch_result=captured_launch_result
        )

    def settle_ordinary_turn() -> _MonitorFollowupSettlementResult:
        settlement = settle_turn(monitor_state)
        if not meta.get(_MONITOR_SETTLEMENT_CONFIG.outcome_field):
            close_followup(artifacts_dir, meta)
        return settlement

    interrupt = deciding_interrupt(artifacts_dir, meta, monitor_state)
    if interrupt is not None:
        unconfirmed = record_interrupt(
            artifacts_dir, meta, interrupt, monitor_state=monitor_state
        )
        refusal = (
            f"the stop could not be confirmed: {unconfirmed}; the workspace stays "
            "claimed and no agent was started"
            if unconfirmed
            else _interrupt_blocked_error(meta)
        )
        if refusal:
            return refuse_followup(
                artifacts_dir, meta, refusal, project_name=project_name
            )
        # Not the ``stopped`` state, which suppresses the follow-up.
        return settle_turn("interrupted")

    if was_lost_to_restart(meta):
        restart_settlement = settle_restart_loss(
            artifacts_dir, meta, project_name=project_name
        )
        return restart_settlement or settle_ordinary_turn()

    if not monitor_continuation_records_enabled_for_meta(meta):
        return settle_ordinary_turn()

    blocked_reason = None
    if monitor_state not in ("stopped", "lost"):
        blocked_reason = _continuation_dispatch_blocked_reason(meta)
        if blocked_reason and _repair_missing_starter_parent(artifacts_dir, meta):
            blocked_reason = _continuation_dispatch_blocked_reason(meta)
    if blocked_reason:
        return refuse_followup(
            artifacts_dir,
            meta,
            _blocked_followup_error(blocked_reason, meta),
            project_name=project_name,
        )

    from sase.monitor.outcome_policy import (
        apply_frozen_branch,
        frozen_action,
        settlement_policy_decision,
        should_launch_frozen_followup,
    )

    decision = settlement_policy_decision(artifacts_dir, meta, monitor_state)
    if frozen_action(decision) == "complete":
        completion_ref = decision.get("completion_ref")
        if isinstance(completion_ref, str) and completion_ref.strip():
            meta.setdefault("monitor_completion_ref", completion_ref.strip())
        host_settlement = settle_host_completion(
            artifacts_dir,
            meta,
            monitor_state=monitor_state,
            exit_code=exit_code,
            elapsed_seconds=elapsed_seconds,
            project_name=project_name,
            launch_recovery=launch_and_capture,
            release_claim=_make_retention_release_claim(artifacts_dir),
            capture=capture,
            selected_action="complete",
            timeout_kind=timeout_kind,
            transfer_from_pid=transfer_from_pid,
        )
        if host_settlement is not None:
            if captured_launch_result is None:
                captured_launch_result = host_settlement.launch_result
            settlement_launch_result = captured_launch_result
            if (
                settlement_launch_result is not None
                and settlement_launch_result.host_completed
                and not meta.get(_MONITOR_SETTLEMENT_CONFIG.outcome_field)
            ):
                record_turn_followup_outcome(
                    artifacts_dir,
                    meta,
                    outcome=HOST_COMPLETED_OUTCOME,
                    config=_MONITOR_SETTLEMENT_CONFIG,
                    update_meta_field=update_meta_field,
                )
            elif (
                captured_launch_result is not None
                and captured_launch_result.canceled_reason
            ):
                record_canceled_followup(
                    artifacts_dir,
                    meta,
                    reason=captured_launch_result.canceled_reason,
                    config=_MONITOR_SETTLEMENT_CONFIG,
                    update_meta_field=update_meta_field,
                )
            elif captured_launch_result is not None and not meta.get(
                _MONITOR_SETTLEMENT_CONFIG.outcome_field
            ):
                if captured_launch_result.launched:
                    outcome = (
                        _MONITOR_SETTLEMENT_CONFIG.degraded_outcome
                        if captured_launch_result.degraded_reason
                        else "launched"
                    )
                else:
                    outcome = "not-launchable"
                record_turn_followup_outcome(
                    artifacts_dir,
                    meta,
                    outcome=outcome,
                    config=_MONITOR_SETTLEMENT_CONFIG,
                    update_meta_field=update_meta_field,
                    degraded_reason=captured_launch_result.degraded_reason,
                    prompt_path=captured_launch_result.prompt_path,
                )
            return _MonitorFollowupSettlementResult(
                error=host_settlement.error, launch_result=captured_launch_result
            )

    if should_launch_frozen_followup(decision, monitor_state):
        apply_frozen_branch(artifacts_dir, meta, decision)
    elif monitor_state not in ("stopped", "lost"):
        meta.pop(_MONITOR_SETTLEMENT_CONFIG.next_action_field, None)

    return settle_ordinary_turn()


def settle_restart_loss(
    artifacts_dir: str,
    meta: dict[str, Any],
    *,
    project_name: str | None,
    recovery_declined: bool = False,
) -> _MonitorFollowupSettlementResult | None:
    """Settle a command that a restart cut off, without starting anybody.

    The workspace stays reserved while the recovery after the restart may still
    start the follow-up agent. Once it has decided not to, *recovery_declined*
    leaves that agent to a person. ``None`` means that no agent follows, so that
    the ordinary settlement applies.
    """
    plan = restart_plan(artifacts_dir, meta)
    starter = choose_followup_starter(
        artifacts_dir, meta, plan, recovery_declined=recovery_declined
    )
    if starter is None:
        if not plan.is_wait:
            meta.pop(_MONITOR_SETTLEMENT_CONFIG.next_action_field, None)
        return None
    from sase.agent.bead_cancel import canceled_start

    canceled = canceled_start(artifacts_dir)
    if canceled is not None:
        forget_followup_starter(meta)
        record_canceled_followup(
            artifacts_dir,
            meta,
            reason=canceled.reason,
            config=_MONITOR_SETTLEMENT_CONFIG,
            update_meta_field=update_meta_field,
        )
        return _MonitorFollowupSettlementResult(
            error=release_monitor_claim(
                meta, project_name=project_name, artifacts_dir=artifacts_dir
            )
        )
    return refuse_followup(
        artifacts_dir,
        meta,
        followup_refusal(meta),
        project_name=project_name,
        keep_claim=starter == "recovery",
    )


def refuse_followup(
    artifacts_dir: str,
    meta: dict[str, Any],
    error: str,
    *,
    project_name: str | None,
    keep_claim: bool = False,
) -> _MonitorFollowupSettlementResult:
    """Record that no follow-up runs, say why, and dispose of the claim.

    With *keep_claim* the workspace stays reserved for a follow-up that starts
    later.
    """
    snapshot_worktree_recovery_diff(artifacts_dir, meta)
    # The reason lands first: settlement never revisits a recorded outcome, so
    # one without its reason would stay unexplained.
    for field, value in (
        (_MONITOR_SETTLEMENT_CONFIG.error_field, error),
        (_MONITOR_SETTLEMENT_CONFIG.outcome_field, "not-launchable"),
    ):
        meta[field] = value
        update_meta_field(artifacts_dir, field, value)
    dispose_of_claim = keep_monitor_claim if keep_claim else release_monitor_claim
    release_error = dispose_of_claim(
        meta, project_name=project_name, artifacts_dir=artifacts_dir
    )
    return _MonitorFollowupSettlementResult(
        error=release_error or error,
        launch_result=FollowupLaunchResult(launched=False, error=error),
    )


def settle_interrupted_launch(
    artifacts_dir: str,
    meta: dict[str, Any],
    evidence: FollowupLaunchEvidence,
    *,
    project_name: str | None,
) -> _MonitorFollowupSettlementResult | None:
    """Record what happened to a follow-up whose launcher died.

    Returns ``None`` when nothing was dispatched, so the caller settles
    normally. Never launches anything: a launch that cannot be proven is fenced
    and reported. The caller holds the monitor lane and has already waited out
    or deferred a ``starting`` verdict.
    """
    if evidence.verdict == "none":
        return None
    if evidence.verdict != "launched":
        reason = evidence.reason or "the follow-up launch was interrupted"
        launched = fence_open_deliveries(
            artifacts_dir, reason=reason, include_undispatched=False
        )
        if launched is None:
            return refuse_followup(
                artifacts_dir,
                meta,
                followup_refusal_error(reason, meta),
                project_name=project_name,
            )
        evidence = launched
    return _record_proven_launch(
        artifacts_dir, meta, evidence, project_name=project_name
    )


def _record_proven_launch(
    artifacts_dir: str,
    meta: dict[str, Any],
    evidence: FollowupLaunchEvidence,
    *,
    project_name: str | None,
) -> _MonitorFollowupSettlementResult:
    config = _MONITOR_SETTLEMENT_CONFIG
    if evidence.agent_name:
        meta[config.agent_field] = evidence.agent_name
        update_meta_field(artifacts_dir, config.agent_field, evidence.agent_name)
    recorded_reason = meta.get(config.degraded_reason_field)
    degraded_reason = (
        recorded_reason
        if isinstance(recorded_reason, str) and recorded_reason
        else None
    )
    if evidence.workspace_degraded and degraded_reason is None:
        degraded_reason = (
            "The follow-up was launched outside the monitor's claimed workspace, "
            "and the monitor supervisor died before it recorded why."
        )
    record_turn_followup_outcome(
        artifacts_dir,
        meta,
        outcome=config.degraded_outcome if degraded_reason else "launched",
        config=config,
        update_meta_field=update_meta_field,
        degraded_reason=degraded_reason,
    )
    # A no-op when the claim already moved to the follow-up.
    return _MonitorFollowupSettlementResult(
        error=release_monitor_claim(
            meta, project_name=project_name, artifacts_dir=artifacts_dir
        )
    )


def _continuation_dispatch_blocked_reason(meta: dict[str, Any]) -> str | None:
    from sase.continuation_capture import continuation_dispatch_blocked_reason

    return continuation_dispatch_blocked_reason(meta)


def _repair_missing_starter_parent(artifacts_dir: str, meta: dict[str, Any]) -> bool:
    """Give a missing-starter-parent disposition one more chance to clear.

    The starter may settle in the gap between result-capture publish (which
    already waited, bounded, for it once) and this settlement call.
    """
    from sase.continuation_capture import repair_missing_starter_parent_disposition

    return repair_missing_starter_parent_disposition(artifacts_dir, meta)


def _blocked_followup_error(reason: str, meta: dict[str, Any]) -> str:
    from sase.continuation_capture import starter_capture_error_summary

    message = reason
    authored_request_over_limit = False
    if reason == _missing_starter_parent_error():
        starter_dir = meta.get("monitor_starter_artifacts_dir")
        summary = starter_capture_error_summary(
            starter_dir if isinstance(starter_dir, str) else None
        )
        if summary:
            authored_request_over_limit = (
                "authored_local_request is too large" in summary
            )
            starter = meta.get("monitor_starter_agent")
            starter_name = (
                starter if isinstance(starter, str) and starter else "unknown"
            )
            message += (
                f"; starter {starter_name} continuation capture failed ({summary})"
            )

    if authored_request_over_limit:
        return (
            f"{message}; inspect the retained starter request, response, and monitor "
            "evidence, then write a bounded authored checkpoint; recover with "
            f"`sase monitor resume {_short_id(meta)} -k FILE`"
        )
    return followup_refusal_error(message, meta)


def _interrupt_blocked_error(meta: dict[str, Any]) -> str | None:
    if not monitor_continuation_records_enabled_for_meta(meta):
        return None
    reason = _continuation_dispatch_blocked_reason(meta)
    return followup_refusal_error(reason, meta) if reason else None


def followup_refusal_error(message: str, meta: Mapping[str, Any]) -> str:
    """Return *message* plus what can still continue this monitor's work."""
    short_id = _short_id(meta)
    if meta.get("monitor_state") == "stopped":
        # Only an interrupt continues a stopped monitor, and resume refuses it.
        return (
            f"{message}; a stopped monitor cannot be resumed, so start the agent "
            "again yourself"
        )
    if meta.get("monitor_host_completion_status"):
        # Resume refuses these: host completion may have committed already.
        return (
            f"{message}; host completion had already started, so check the workspace "
            f"and `sase monitor show {short_id}`, then finish by hand"
        )
    return (
        f"{message}; recover with `sase monitor resume {short_id} -k FILE` "
        f"or `sase monitor resume {short_id} -m MODEL`"
    )


def _short_id(meta: Mapping[str, Any]) -> str:
    monitor_id = meta.get("monitor_id")
    return short_monitor_id(monitor_id) if isinstance(monitor_id, str) else "unknown"


def _missing_starter_parent_error() -> str:
    from sase.continuation_capture.monitor import _MISSING_STARTER_PARENT_ERROR

    return _MISSING_STARTER_PARENT_ERROR


def _coerce_monitor_followup_result(
    raw: bool | FollowupLaunchResult,
    meta: dict[str, Any],
) -> FollowupLaunchResult:
    """Coerce legacy boolean monitor follow-up launchers into a result."""
    if isinstance(raw, FollowupLaunchResult):
        return raw
    if raw:
        agent = meta.get(_MONITOR_SETTLEMENT_CONFIG.agent_field)
        return FollowupLaunchResult(
            launched=True,
            agent_name=agent if isinstance(agent, str) and agent else None,
        )
    error = meta.get(_MONITOR_SETTLEMENT_CONFIG.error_field)
    prompt_path = meta.get(_MONITOR_SETTLEMENT_CONFIG.prompt_path_field)
    return FollowupLaunchResult(
        launched=False,
        error=error if isinstance(error, str) and error else None,
        prompt_path=prompt_path
        if isinstance(prompt_path, str) and prompt_path
        else None,
    )


def _make_retention_release_claim(artifacts_dir: str) -> Any:
    """Return a ``ClaimReleaser`` that settles through the retention adapter."""

    def _release(
        meta: dict[str, Any],
        project_name: str | None,
    ) -> str | None:
        from ._proc_adapter_helpers import require_member

        if meta.get("monitor_id"):
            require_member(artifacts_dir, meta["monitor_id"])
        return release_monitor_claim(
            meta, project_name=project_name, artifacts_dir=artifacts_dir
        )

    return _release
