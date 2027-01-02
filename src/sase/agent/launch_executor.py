"""Shared execution core for Rust-backed agent launch fan-out plans."""

from __future__ import annotations

from typing import TYPE_CHECKING

from sase.agent.launch_executor_types import (
    LaunchExecutionContext,
    LaunchExecutionRecord,
    LaunchExecutionResult,
    LaunchNameReservationEvidence,
    LaunchSpawnRequest,
    SlotContextCallback,
    SlotEnvCallback,
    SlotExecutedCallback,
    SlotLocalMacrosCallback,
    SlotNameReservationCallback,
    SpawnCallback,
    BeforeSpawnCallback,
    StopRequestedCallback,
)
from sase.agent.launch_executor_workspace import (
    LaunchPauseRequested,
    spawn_slot_with_workspace_retry,
    workspace_allocation_attempt_limit,
)
from sase.agent.launch_types import AgentLaunchResult
from sase.core.agent_launch_facade import LaunchTimestampBatchAllocator
from sase.core.agent_launch_wire import LaunchFanoutPlanWire, LaunchFanoutSlotWire

if TYPE_CHECKING:
    from sase.agent.agent_session_attach import AgentSessionAttachSibling


def _default_spawn(request: LaunchSpawnRequest) -> AgentLaunchResult:
    from sase.agent import launcher as launcher_mod

    return launcher_mod.spawn_agent_subprocess(
        cl_name=request.cl_name,
        project_file=request.project_file,
        workspace_dir=request.workspace_dir,
        workspace_num=request.workspace_num,
        workflow_name=request.workflow_name,
        prompt=request.prompt,
        timestamp=request.timestamp,
        update_target=request.update_target,
        project_name=request.project_name,
        history_sort_key=request.history_sort_key,
        is_home_mode=request.is_home_mode,
        vcs_ref=request.vcs_ref,
        deferred_workspace=request.deferred_workspace,
        local_macros_file=request.local_macros_file,
        extra_env=request.extra_env,
        retry_transfer_from_pid=request.transfer_from_pid,
    )


def execute_launch_plan(
    plan: LaunchFanoutPlanWire,
    context: LaunchExecutionContext,
    *,
    spawn: SpawnCallback | None = None,
    on_slot_executed: SlotExecutedCallback | None = None,
    before_spawn: BeforeSpawnCallback | None = None,
    stop_requested: StopRequestedCallback | None = None,
    slot_context: SlotContextCallback | None = None,
    slot_extra_env: SlotEnvCallback | None = None,
    slot_local_macros_file: SlotLocalMacrosCallback | None = None,
    slot_name_reservation: SlotNameReservationCallback | None = None,
    extra_env: dict[str, str] | None = None,
    timestamp_allocator: LaunchTimestampBatchAllocator | None = None,
    base_timestamp: str | None = None,
    allow_reserved_agent_session_separator_names: bool = False,
    allow_hyphenated_names: bool | None = None,
    pending_agent_session_parents: list[AgentSessionAttachSibling] | None = None,
) -> LaunchExecutionResult:
    """Execute a normalized fan-out plan through a host-provided spawn hook."""
    if allow_hyphenated_names is not None:
        allow_reserved_agent_session_separator_names = allow_hyphenated_names

    if not plan.slots:
        return LaunchExecutionResult(records=[])

    from sase.agent.names import ensure_historical_auto_name_migration

    ensure_historical_auto_name_migration()

    name_reservations = _slot_name_reservations(plan, slot_name_reservation)
    if _name_reservation_evidence_covers_plan(plan, name_reservations):
        from sase.agent.launch_validation import preflight_launch_name_requests

        preflight_launch_name_requests(
            [slot.prompt for slot in plan.slots],
            allow_reserved_agent_session_separator_names=(
                allow_reserved_agent_session_separator_names
            ),
        )
    else:
        from sase.agent.launch_validation import validate_launch_name_requests

        validate_launch_name_requests(
            [slot.prompt for slot in plan.slots],
            allow_reserved_agent_session_separator_names=(
                allow_reserved_agent_session_separator_names
            ),
        )

    from sase.macro.role_directive import require_known_prompt_role
    from sase.macro.urgency_directive import require_known_prompt_urgency

    for slot in plan.slots:
        require_known_prompt_role(slot.prompt, context.project_name)
        require_known_prompt_urgency(slot.prompt)

    allocator = timestamp_allocator or LaunchTimestampBatchAllocator()
    missing_timestamp_count = sum(1 for slot in plan.slots if slot.timestamp is None)
    if base_timestamp is not None and missing_timestamp_count == 1:
        allocated = [base_timestamp]
    else:
        allocated = allocator.allocate(missing_timestamp_count)

    allocated_iter = iter(allocated)

    spawn_fn = spawn or _default_spawn
    records: list[LaunchExecutionRecord] = []
    paused = False
    pending_siblings: list[AgentSessionAttachSibling] = (
        [] if pending_agent_session_parents is None else pending_agent_session_parents
    )
    for slot in plan.slots:
        if stop_requested is not None and stop_requested():
            paused = True
            break
        timestamp = slot.timestamp or next(allocated_iter)
        workflow_name = slot.workflow_name or f"ace(run)-{timestamp}"
        slot_ctx = slot_context(slot, context) if slot_context else context
        env = dict(extra_env or {})
        if slot_extra_env is not None:
            env.update(slot_extra_env(slot))
        from sase.agent.agent_session_attach import (
            build_agent_session_attach_sibling_from_spawn,
            load_agent_session_attach_plan_from_env,
            prepare_agent_session_attach_launch,
        )

        slot_ctx, prepared_env = prepare_agent_session_attach_launch(
            slot.prompt,
            slot_ctx,
            env,
            pending_agent_session_parents=pending_siblings,
        )
        env = dict(prepared_env or {})
        if not slot_ctx.is_home_mode:
            from sase.agent.bead_takeover import refuse_or_stamp_takeover

            env = refuse_or_stamp_takeover(slot_ctx.project_name, slot.prompt, env)
        agent_session_attach_plan = load_agent_session_attach_plan_from_env(env)
        local_macros_file = (
            None if slot_local_macros_file is None else slot_local_macros_file(slot)
        )
        name_reservation = name_reservations.get(slot.slot_index)

        def _before_spawn_request(
            request: LaunchSpawnRequest,
            slot_: LaunchFanoutSlotWire = slot,
        ) -> None:
            if before_spawn is not None:
                before_spawn(slot_, request)

        try:
            request, result = spawn_slot_with_workspace_retry(
                slot=slot,
                context=slot_ctx,
                workflow_name=workflow_name,
                timestamp=timestamp,
                extra_env=env or None,
                local_macros_file=local_macros_file,
                name_reservation=name_reservation,
                before_spawn=_before_spawn_request
                if before_spawn is not None
                else None,
                stop_requested=stop_requested,
                spawn=spawn_fn,
            )
        except LaunchPauseRequested:
            paused = True
            break
        record = LaunchExecutionRecord(slot=slot, request=request, result=result)
        records.append(record)
        if agent_session_attach_plan is not None:
            sibling = build_agent_session_attach_sibling_from_spawn(
                request,
                agent_session_attach_plan.agent_name,
                agent_session_base_name=agent_session_attach_plan.parent_base,
                can_attach_parent=True,
            )
            if sibling is not None:
                pending_siblings.append(sibling)
        else:
            explicit_name = _explicit_static_name_for_pending_agent_session_parent(
                slot.prompt
            )
            if explicit_name is not None:
                sibling = build_agent_session_attach_sibling_from_spawn(
                    request,
                    explicit_name,
                    can_attach_parent=True,
                )
                if sibling is not None:
                    pending_siblings.append(sibling)
        if on_slot_executed is not None:
            on_slot_executed(record)

    return LaunchExecutionResult(records=records, paused=paused)


def _explicit_static_name_for_pending_agent_session_parent(prompt: str) -> str | None:
    from sase.agent.multi_prompt_references import extract_static_name_directive
    from sase.agent.names import is_agent_name_template

    explicit_name = extract_static_name_directive(prompt)
    if explicit_name is None or is_agent_name_template(explicit_name):
        return None
    return explicit_name


def _slot_name_reservations(
    plan: LaunchFanoutPlanWire,
    callback: SlotNameReservationCallback | None,
) -> dict[int, LaunchNameReservationEvidence | None]:
    if callback is None:
        return {}
    return {slot.slot_index: callback(slot) for slot in plan.slots}


def _name_reservation_evidence_covers_plan(
    plan: LaunchFanoutPlanWire,
    reservations: dict[int, LaunchNameReservationEvidence | None],
) -> bool:
    if not reservations or len(reservations) != len(plan.slots):
        return False

    from sase.agent.multi_prompt_references import extract_static_name_directive
    from sase.core.agent_identity_facade import (
        AgentIdentitySnapshot,
        normalize_owned_agent_name,
    )

    identity = AgentIdentitySnapshot.current()
    for slot in plan.slots:
        reservation = reservations.get(slot.slot_index)
        if reservation is None:
            return False
        explicit_name = extract_static_name_directive(slot.prompt)
        if explicit_name is None:
            return False
        if normalize_owned_agent_name(explicit_name, identity) != (
            normalize_owned_agent_name(reservation.agent_name, identity)
        ):
            return False
    return True


__all__ = [
    "LaunchExecutionContext",
    "LaunchExecutionRecord",
    "LaunchExecutionResult",
    "LaunchNameReservationEvidence",
    "LaunchSpawnRequest",
    "execute_launch_plan",
    "workspace_allocation_attempt_limit",
]
