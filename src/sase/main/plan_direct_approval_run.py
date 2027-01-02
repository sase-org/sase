"""Executor for gateless ``sase plan approve`` runs.

Follows the eight-step order from the epic plan: validate/resolve (read-only,
in the resolver), adopt, re-check receipt, archive, write receipt, retire
gate, launch coder, rewrite receipt, record planner metadata.
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING

from sase.main.plan_direct_approval import (
    CoderPlacement,
    DirectApprovalPlan,
    DirectApprovalRefusal,
    DirectApprovalRefused,
    compose_coder_prompt,
)

if TYPE_CHECKING:
    from sase.agent.launch_types import AgentLaunchResult


@dataclass
class DirectApprovalOutcome:
    """Result of one executed direct approval."""

    plan: DirectApprovalPlan
    local_plan_path: Path
    plan_ref: str
    saved_plan_path: str | None
    coder_prompt: str
    coder: AgentLaunchResult | None = None
    coder_error: str | None = None
    warnings: tuple[str, ...] = ()
    gate_answered_concurrently: bool = False
    placement: CoderPlacement | None = None

    @property
    def incomplete(self) -> bool:
        """Whether the plan is committed but a coder is left for the user to check."""
        if self.coder_error:
            return True
        return self.gate_answered_concurrently and self.plan.kind == "tale"


def execute_direct_approval(plan: DirectApprovalPlan) -> DirectApprovalOutcome:
    """Execute a resolved direct approval through the eight-step order."""
    from sase._plan_approval_protocol import PlanApprovalActionError

    if os.environ.get("SASE_AGENT"):
        raise PlanApprovalActionError(
            "agent_launch_denied",
            plan.name,
            "plan approval launches agents and must be run by the user, "
            "not from inside a running SASE agent",
        )
    # 2. Adopt scratch plans into ~/.sase/plans, then re-check the receipt.
    local_plan = _adopt_plan(plan)
    from sase.agent.held_plan import approval_lock, open_plan_gate

    with approval_lock(local_plan):
        if plan.gate is None and open_plan_gate(local_plan):
            raise PlanApprovalActionError(
                "conflict_already_handled",
                plan.name,
                "An approval gate opened. Answer that gate instead.",
            )
        return _approve_locked(plan, local_plan)


def _approve_locked(
    plan: DirectApprovalPlan, local_plan: Path
) -> DirectApprovalOutcome:
    _refuse_if_receipt(local_plan, plan)
    _stamp_direct_decisions(
        local_plan,
        plan.decide_values,
        list(getattr(plan, "decide_definitions", ()) or ()),
    )
    # 3. Publish to the SDD store for tale/commit.
    plan_ref, saved_plan = _archive_plan(plan, local_plan)
    # 4. Write the receipt with coder fields still empty.
    warnings: list[str] = []
    try:
        _write_receipt(
            plan, local_plan, plan_ref, saved_plan, coder=None, coder_error=None
        )
    except OSError as exc:
        warnings.append(f"approval receipt could not be written: {exc}")
    # 5. Retire a stale or orphaned gate, all best-effort.
    coder_prompt = _coder_prompt(plan, plan_ref, local_plan)
    if _retire_gate(plan, warnings):
        return _settle_concurrent_answer(
            plan, local_plan, plan_ref, saved_plan, coder_prompt, warnings
        )
    # 6. Launch the coder for tale/approve.
    coder: AgentLaunchResult | None = None
    coder_error: str | None = None
    effective_placement = plan.placement
    if plan.kind in ("tale", "approve"):
        from sase.main.plan_direct_approval_launch import (
            CoderLaunch,
            launch_coder_once,
            launch_coder_with_fallbacks,
        )

        launched: CoderLaunch = launch_coder_with_fallbacks(
            plan,
            local_plan,
            plan_ref or str(local_plan),
            launch_with_placement=lambda prompt, launch_plan, placement: (
                launch_coder_once(
                    prompt,
                    launch_plan,
                    project_name=plan.project,
                    placement=placement,
                    plan_ref=plan_ref or str(local_plan),
                    bead_work=plan.request.bead_work,
                )
            ),
        )
        coder = launched.coder  # type: ignore[assignment]
        coder_error = launched.error
        coder_prompt = launched.prompt or coder_prompt
        if launched.placement is not None:
            effective_placement = launched.placement
        warnings.extend(launched.notes)
    # 7. Rewrite the receipt with the coder outcome.
    try:
        _write_receipt(
            plan,
            local_plan,
            plan_ref,
            saved_plan,
            coder=coder,
            coder_error=coder_error,
            placement=effective_placement,
        )
    except Exception as exc:
        warnings.append(
            f"approval receipt could not be updated: {exc}; the coder is running"
            if coder is not None
            else f"approval receipt could not be updated: {exc}"
        )
    # 8. Record planner metadata, best-effort.
    _record_planner_metadata(plan, warnings)
    return DirectApprovalOutcome(
        plan=plan,
        local_plan_path=local_plan,
        plan_ref=plan_ref,
        saved_plan_path=saved_plan,
        coder_prompt=coder_prompt,
        coder=coder,
        coder_error=coder_error,
        warnings=tuple(warnings),
        placement=effective_placement,
    )


def _coder_prompt(plan: DirectApprovalPlan, plan_ref: str, local_plan: Path) -> str:
    """Return the final coder prompt, or the dry-run preview for a commit."""
    if plan.kind not in ("tale", "approve"):
        return plan.coder_prompt_preview
    return compose_coder_prompt(
        project_tag=plan.project_tag,
        model_directive=plan.model_directive,
        plan_argument=plan_ref or str(local_plan),
        extra_prompt=plan.request.coder_prompt,
        urgency=plan.request.urgency,
        wait=_request_wait(plan),
        bead=plan.bead,
        placement=plan.placement,
    )


def _adopt_plan(plan: DirectApprovalPlan) -> Path:
    if plan.location != "scratch":
        return plan.source_path.expanduser().resolve(strict=False)
    from sase.llm_provider._plan_utils import adopt_plan_into_sase

    return adopt_plan_into_sase(plan.source_path)


def _refuse_if_receipt(local_plan: Path, plan: DirectApprovalPlan) -> None:
    try:
        from sase.plan_approval_receipts import read_direct_approval_receipt
    except Exception:
        return
    try:
        receipt = read_direct_approval_receipt(local_plan)
    except Exception:
        return
    if receipt is None:
        return
    from sase._plan_approval_protocol import PlanApprovalActionError

    raise PlanApprovalActionError(
        "already_approved",
        plan.name,
        f"{plan.name} was already approved as a tale via sase plan approve"
        f" ({receipt.approved_at})",
    )


def _stamp_direct_decisions(
    local_plan: Path,
    values: dict[str, object],
    definitions: list[dict[str, object]] | None = None,
) -> None:
    """Stamp the resolved decision answers into a gateless approval file.

    The normal resolved approval path supplies frozen definitions from the
    exact resolution; the live rebuild below is legacy compatibility for
    older callers that predate frozen definitions.
    """
    if not values:
        return
    import logging as _logging

    from sase.main.plan_decide import caller_for_decide
    from sase.plan_gate_stamp import stamp_direct_file

    caller = caller_for_decide()
    resolved_definitions: list[dict[str, object]] | None = (
        [dict(item) for item in definitions] if definitions else None
    )
    if resolved_definitions is None:
        _logging.getLogger(__name__).debug(
            "direct stamp without frozen definitions; rebuilding live: %s",
            local_plan,
        )
        try:
            from sase.sdd.plan_decisions import (
                artifacts_dir_from_env,
                build_definitions,
            )
            from sase.sdd.plan_validate import validate_plan_file

            validation = validate_plan_file(local_plan, "tale", mode="launch")
            resolved_definitions = [
                dict(item)
                for item in build_definitions(validation, artifacts_dir_from_env())
            ]
        except Exception:
            resolved_definitions = None
    stamp_direct_file(
        local_plan,
        dict(values),
        decided_by="agent" if caller == "agent" else "reviewer",
        decided_via="cli",
        definitions=resolved_definitions,  # type: ignore[arg-type]
    )


def _archive_plan(plan: DirectApprovalPlan, local_plan: Path) -> tuple[str, str | None]:
    if plan.kind == "approve":
        ref = plan.predicted_plan_ref or str(local_plan)
        return ref, None
    from sase._plan_approval_side_effects import preflight_plan_archive_credential
    from sase._plan_archive_approval import (
        PlanAlreadyArchivedError,
        archive_approved_plan,
    )
    from sase._plan_approval_protocol import PlanApprovalActionError

    try:
        preflight_plan_archive_credential(("commit",))
    except PlanApprovalActionError as exc:
        if getattr(exc, "code", None) == "git_credential_denied":
            exc_message = f"{exc} to launch the coder without archiving the plan: sase plan approve {local_plan} -k approve"
            raise PlanApprovalActionError(exc.code, exc.target, exc_message) from exc
        raise
    try:
        archived = archive_approved_plan(
            {},
            local_plan,
            tier="tale",
            project_name=plan.project,
            if_exists="refuse",
        )
    except PlanAlreadyArchivedError as exc:
        raise PlanApprovalActionError(
            "already_committed", str(exc.path), str(exc)
        ) from exc
    except PlanApprovalActionError:
        raise
    except Exception as exc:
        raise PlanApprovalActionError(
            "plan_archive_failed",
            plan.name,
            f"{exc}; to launch the coder without archiving the plan: "
            f"sase plan approve {local_plan} -k approve",
        ) from exc
    return archived.plan_archive_ref, archived.saved_plan_path


def _write_receipt(
    plan: DirectApprovalPlan,
    local_plan: Path,
    plan_ref: str,
    saved_plan: str | None,
    *,
    coder: AgentLaunchResult | None,
    coder_error: str | None,
    gate_answered_concurrently: bool = False,
    placement: CoderPlacement | None = None,
) -> None:
    from sase.plan_approval_receipts import (
        DirectApprovalReceipt,
        write_direct_approval_receipt,
    )

    effective = placement or plan.placement
    # A concurrently answered gate was never retired here and no coder was
    # placed, so neither the route, agent session, nor retired gate is recorded.
    placed = not gate_answered_concurrently
    route = (
        "none"
        if plan.kind == "commit" or not placed
        else ("session" if effective.mode == "session" else "standalone")
    )
    agent_session = effective.agent_session if placed else None
    if route == "standalone":
        agent_session = None
    receipt = DirectApprovalReceipt(
        plan_path=str(local_plan),
        action=plan.kind,
        approved_at=datetime.now(UTC).isoformat(),
        source="cli",
        route=route,
        project=plan.project,
        plan_archive_ref=plan_ref or None,
        saved_plan_path=saved_plan,
        coder_agent=getattr(coder, "agent_name", None) if coder is not None else None,
        coder_pid=getattr(coder, "pid", None) if coder is not None else None,
        coder_error=coder_error,
        agent_session=agent_session,
        retired_gate_id=(
            plan.gate.notification_id if plan.gate is not None and placed else None
        ),
        original_path=str(plan.source_path),
    )
    write_direct_approval_receipt(receipt)


def _retire_gate(plan: DirectApprovalPlan, warnings: list[str]) -> bool:
    """Retire a stale gate; return whether it was answered concurrently instead."""
    gate = plan.gate
    if gate is None:
        return False
    if gate.bundle_path is None:
        warnings.append(f"gate {gate.notification_id} has no bundle to retire")
        return False
    try:
        from sase.notification_gates.executor_cancellation import cancel_gate
    except Exception as exc:
        warnings.append(f"gate {gate.notification_id} could not be retired: {exc}")
        return False
    try:
        cancel_gate(gate.bundle_path, reason="approved_directly", source="plan_approve")
    except Exception as exc:
        if getattr(exc, "code", None) == "already_answered":
            return True
        warnings.append(f"gate {gate.notification_id} could not be retired: {exc}")
        return False
    try:
        from sase.notifications.pending_actions import mark_already_handled

        mark_already_handled(
            gate.notification_id, source="plan_approve", action=plan.kind
        )
    except Exception as exc:
        warnings.append(f"gate {gate.notification_id} could not be marked: {exc}")
    try:
        from sase.plan_approval_actions import dismiss_notification_best_effort

        dismiss_notification_best_effort(gate.notification_id)
    except Exception as exc:
        warnings.append(f"gate {gate.notification_id} could not be dismissed: {exc}")
    return False


def _settle_concurrent_answer(
    plan: DirectApprovalPlan,
    local_plan: Path,
    plan_ref: str,
    saved_plan: str | None,
    coder_prompt: str,
    warnings: list[str],
) -> DirectApprovalOutcome:
    """Record what this command did when another responder answered the gate.

    The gate's responder owns the coder, so none is launched and the gate,
    notification, and planner metadata are left to it. A tale or commit has
    already been published by then, so the receipt keeps that fact. An
    ``approve`` publishes nothing: its receipt is withdrawn and the run refuses.
    """
    gate_id = plan.gate.notification_id if plan.gate is not None else plan.name
    answered = f"gate {gate_id} was answered concurrently"
    if plan.kind == "approve":
        from sase.plan_approval_receipts import delete_direct_approval_receipt

        warnings.append(f"{answered}; nothing was changed by this command")
        try:
            delete_direct_approval_receipt(local_plan)
        except OSError as exc:
            warnings.append(f"the approval receipt could not be removed: {exc}")
        raise DirectApprovalRefused(
            DirectApprovalRefusal(
                code="conflict_already_handled",
                header=f"{plan.name} was already handled",
                detail_lines=tuple(warnings),
                hints=("sase plan list",),
            )
        )
    note = f"{answered}; no coder was launched by this command"
    warnings.append(note)
    _write_receipt(
        plan,
        local_plan,
        plan_ref,
        saved_plan,
        coder=None,
        coder_error=note,
        gate_answered_concurrently=True,
    )
    return DirectApprovalOutcome(
        plan=plan,
        local_plan_path=local_plan,
        plan_ref=plan_ref,
        saved_plan_path=saved_plan,
        coder_prompt=coder_prompt,
        warnings=tuple(warnings),
        gate_answered_concurrently=True,
    )


def execute_coder_recovery(plan: DirectApprovalPlan) -> DirectApprovalOutcome:
    """Launch one replacement coder for an already-approved plan.

    Skips every approval side effect (adopt, archive, gate retirement,
    planner metadata): the approval already happened. Writes the receipt
    before launching so a crash between the two stays recoverable, then
    rewrites it with the new coder outcome.
    """
    from sase._plan_approval_protocol import PlanApprovalActionError

    if os.environ.get("SASE_AGENT"):
        raise PlanApprovalActionError(
            "agent_launch_denied",
            plan.name,
            "plan approval launches agents and must be run by the user, "
            "not from inside a running SASE agent",
        )
    recovery = plan.recovery
    if recovery is None:
        raise PlanApprovalActionError(
            "invalid_request",
            plan.name,
            "coder recovery needs an evaluated recovery plan",
        )
    local_plan = plan.source_path.expanduser().resolve(strict=False)
    from sase.notification_gates.durability import file_lock
    from sase.plan_approval_receipts import receipt_path_for

    lock_path = Path(str(receipt_path_for(local_plan)) + ".lock")
    binding = plan.request.bead_work
    keeps_receipt = binding is None or not binding.receipt_is_foreign
    try:
        with file_lock(lock_path, timeout=30.0):
            _refuse_if_recovered(plan, local_plan)
            prior_names = _prior_coder_names(plan, local_plan)
            warnings: list[str] = []
            try:
                if keeps_receipt:
                    _write_recovery_receipt(
                        plan, local_plan, coder=None, coder_error=None
                    )
                else:
                    warnings.append(
                        "this launch has no approval receipt, because the one at "
                        f"{receipt_path_for(local_plan)} belongs to another plan"
                    )
            except OSError as exc:
                warnings.append(f"approval receipt could not be written: {exc}")
            coder: AgentLaunchResult | None = None
            coder_error: str | None = None
            effective_placement = plan.placement
            coder_prompt = _coder_prompt(plan, plan.predicted_plan_ref, local_plan)
            from sase.main.plan_direct_approval_launch import (
                CoderLaunch,
                launch_coder_once,
                launch_coder_with_fallbacks,
            )

            launched: CoderLaunch = launch_coder_with_fallbacks(
                plan,
                local_plan,
                plan.predicted_plan_ref or str(local_plan),
                launch_with_placement=lambda prompt, launch_plan, placement: (
                    launch_coder_once(
                        prompt,
                        launch_plan,
                        project_name=plan.project,
                        placement=placement,
                        plan_ref=plan.predicted_plan_ref or str(local_plan),
                        bead_work=plan.request.bead_work,
                    )
                ),
            )
            coder = launched.coder  # type: ignore[assignment]
            coder_error = launched.error
            coder_prompt = launched.prompt or coder_prompt
            if launched.placement is not None:
                effective_placement = launched.placement
            warnings.extend(launched.notes)
            try:
                if keeps_receipt:
                    _write_recovery_receipt(
                        plan,
                        local_plan,
                        coder=coder,
                        coder_error=coder_error,
                        prior_names=prior_names,
                        placement=effective_placement,
                    )
            except Exception as exc:
                warnings.append(
                    f"approval receipt could not be updated: {exc}; the coder is running"
                    if coder is not None
                    else f"approval receipt could not be updated: {exc}"
                )
    except Exception as exc:
        if getattr(exc, "code", None) == "lock_timeout":
            raise PlanApprovalActionError(
                "approval_in_progress",
                plan.name,
                f"another sase plan approve for {plan.name} holds the lock; "
                "retry when it finishes",
            ) from exc
        raise
    return DirectApprovalOutcome(
        plan=plan,
        local_plan_path=local_plan,
        plan_ref=plan.predicted_plan_ref,
        saved_plan_path=None,
        coder_prompt=coder_prompt,
        coder=coder,
        coder_error=coder_error,
        warnings=tuple(warnings),
        placement=effective_placement,
    )


def _refuse_if_recovered(plan: DirectApprovalPlan, local_plan: Path) -> None:
    """Re-evaluate coder evidence under the lock; refuse when it changed."""
    from sase.main.plan_direct_approval import (
        DirectApprovalRefused,
        already_implemented_refusal,
        coder_running_refusal,
    )
    from sase.main.plan_direct_approval_recovery import evaluate_approval_recovery
    from sase.main.plan_pending_diagnosis import classify_plan_gate_history

    binding = plan.request.bead_work
    if binding is not None and binding.receipt_is_foreign:
        recovery = evaluate_approval_recovery(
            local_plan=local_plan,
            history=classify_plan_gate_history(local_plan, use_receipt=False),
            project=plan.project,
            cwd=plan.request.cwd,
            use_receipt=False,
        )
    else:
        recovery = evaluate_approval_recovery(
            local_plan=local_plan,
            history=classify_plan_gate_history(local_plan),
            project=plan.project,
            cwd=plan.request.cwd,
        )
    if recovery is None or recovery.verdict == "recover":
        return
    if binding is not None and recovery.verdict == "succeeded":
        # ``sase bead work`` launches for the open task, not for the old coder.
        return
    if recovery.verdict == "live":
        raise DirectApprovalRefused(
            coder_running_refusal(plan.name, plan.title or plan.name, recovery)
        )
    raise DirectApprovalRefused(
        already_implemented_refusal(
            plan.name,
            plan.title or plan.name,
            recovery,
            _coder_prompt(plan, plan.predicted_plan_ref, local_plan),
        )
    )


def _prior_coder_names(plan: DirectApprovalPlan, local_plan: Path) -> tuple[str, ...]:
    """Return prior coder names to record as replaced, oldest first."""
    from sase.main.plan_direct_approval_recovery import CoderRecovery

    names: list[str] = []
    recovery = plan.recovery
    if isinstance(recovery, CoderRecovery):
        for prior in recovery.prior_coders:
            if prior.name not in names:
                names.append(prior.name)
    if plan.request.bead_work is not None and plan.request.bead_work.receipt_is_foreign:
        return tuple(names)
    try:
        from sase.plan_approval_receipts import read_direct_approval_receipt

        receipt = read_direct_approval_receipt(local_plan)
    except Exception:
        receipt = None
    if receipt is not None:
        for old in receipt.replaced_coders:
            if old not in names:
                names.append(old)
        if receipt.coder_agent and receipt.coder_agent not in names:
            names.append(receipt.coder_agent)
    return tuple(names)


def _write_recovery_receipt(
    plan: DirectApprovalPlan,
    local_plan: Path,
    *,
    coder: AgentLaunchResult | None,
    coder_error: str | None,
    prior_names: tuple[str, ...] | None = None,
    placement: CoderPlacement | None = None,
) -> None:
    from datetime import UTC, datetime

    from sase.main.plan_direct_approval_recovery import CoderRecovery
    from sase.plan_approval_receipts import (
        DirectApprovalReceipt,
        read_direct_approval_receipt,
        write_direct_approval_receipt,
    )

    recovery = plan.recovery
    gate_id = recovery.gate_id if isinstance(recovery, CoderRecovery) else None
    replaced = tuple(prior_names or ())
    plan_archive_ref: str | None = None
    saved_plan_path: str | None = None
    if plan.predicted_plan_ref.startswith("plan:"):
        plan_archive_ref = plan.predicted_plan_ref
    try:
        previous = read_direct_approval_receipt(local_plan)
    except Exception:
        previous = None
    if previous is not None:
        if plan_archive_ref is None:
            plan_archive_ref = previous.plan_archive_ref
        if saved_plan_path is None:
            saved_plan_path = previous.saved_plan_path
    effective = placement or plan.placement
    route = "session" if effective.mode == "session" else "standalone"
    agent_session = effective.agent_session
    if route == "standalone":
        agent_session = None
    receipt = DirectApprovalReceipt(
        plan_path=str(local_plan),
        action=plan.kind,
        approved_at=datetime.now(UTC).isoformat(),
        source="cli",
        route=route,
        project=plan.project,
        plan_archive_ref=plan_archive_ref,
        saved_plan_path=saved_plan_path,
        coder_agent=getattr(coder, "agent_name", None) if coder is not None else None,
        coder_pid=getattr(coder, "pid", None) if coder is not None else None,
        coder_error=coder_error,
        agent_session=agent_session,
        retired_gate_id=None,
        original_path=str(plan.source_path),
        replaced_coders=replaced,
        recovered_gate_id=gate_id,
    )
    write_direct_approval_receipt(receipt)


def _request_wait(plan: DirectApprovalPlan) -> object:
    return plan.request.wait


def _record_planner_metadata(plan: DirectApprovalPlan, warnings: list[str]) -> None:
    artifacts_dir = plan.placement.planner_artifacts_dir
    if not artifacts_dir:
        return
    try:
        from sase.plan_approval_actions import (
            PlanApprovalActionContext,
            record_plan_approval_metadata,
        )

        context = PlanApprovalActionContext(
            id=plan.gate.notification_id if plan.gate is not None else plan.name,
            host_files=(str(plan.source_path),),
            host_action_data={"artifacts_dir": artifacts_dir},
        )
        record_plan_approval_metadata(
            context, plan.kind, plan_committed=plan.kind in ("tale", "commit")
        )
    except Exception as exc:
        warnings.append(f"planner metadata could not be recorded: {exc}")


__all__ = [
    "DirectApprovalOutcome",
    "execute_coder_recovery",
    "execute_direct_approval",
]
