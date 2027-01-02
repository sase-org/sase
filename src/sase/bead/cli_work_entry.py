"""CLI target dispatch and output handling for ``sase bead work``."""

from __future__ import annotations

import argparse
import contextlib
import io
import json
import sys
from collections.abc import Callable
from typing import TYPE_CHECKING, Any, NoReturn
from uuid import uuid4

from sase.bead.cli_common import get_project, get_read_view
from sase.bead.model import BeadTier, IssueType

if TYPE_CHECKING:
    from sase.bead.operation_context import BeadOperationContext
    from sase.macro.directive_edit import PromptWaitDirective


def handle_bead_work(
    args: argparse.Namespace,
    *,
    timer_factory: Callable[..., Any],
) -> None:
    """Dispatch plan-file or bead-id work targets in authored order."""
    json_output = bool(getattr(args, "json", False))
    targets = _normalize_targets(args)
    first_target = targets[0] if targets else ""
    correlation_id = uuid4().hex
    _wait_spec_from_args(args)
    _validate_queue_args(args)
    from sase.agent.launch_swap_retry import reexec_after_code_swap, sase_cli_argv
    from sase.core.code_swap_epoch import code_swap_since_boot
    from sase.dev_update.code_swap_lock import code_swap_reader_lock

    with code_swap_reader_lock(op="bead.work", command=sys.argv) as lock:
        # A swap that completed between this process booting and taking the
        # lock may have torn modules it already imported: start over too.
        if lock.acquired and not code_swap_since_boot():
            for index, target in enumerate(targets, start=1):
                _handle_bead_work_locked(
                    args,
                    timer_factory=timer_factory,
                    json_output=json_output,
                    target=target,
                    target_index=index,
                    target_count=len(targets),
                    correlation_id=correlation_id,
                )
            return
        swapped_since_start = lock.acquired
        blocked_by = lock.blocked_by
    # The lock is released before waiting, so the retry never blocks the swap.
    if swapped_since_start:
        reason = "a code swap completed after this command started"
        message = _code_swap_since_start_error()
    else:
        reason = "a code swap is in progress"
        message = _code_swap_lock_error(blocked_by)
    reexec_after_code_swap(sase_cli_argv(), reason=reason)
    _exit_code_swap_lock_error(message, target=first_target, json_output=json_output)


def _normalize_targets(args: argparse.Namespace) -> list[str]:
    raw_targets = getattr(args, "target", None)
    if raw_targets is None:
        raw_targets = getattr(args, "id", "")

    if isinstance(raw_targets, (list, tuple)):
        targets = [str(target) for target in raw_targets]
    else:
        targets = [str(raw_targets)]

    return targets or [""]


def _handle_bead_work_locked(
    args: argparse.Namespace,
    *,
    timer_factory: Callable[..., Any],
    json_output: bool,
    target: str,
    target_index: int,
    target_count: int,
    correlation_id: str,
) -> None:
    artifacts_dir = getattr(args, "artifacts_dir", None)
    capacity = getattr(args, "capacity", None)
    weight = getattr(args, "weight", None)
    queue_roles = getattr(args, "queue_roles", None)
    urgency = getattr(args, "urgency", None)
    cl_name = getattr(args, "cl_name", None)
    dry_run = bool(getattr(args, "dry_run", False))
    yes = bool(getattr(args, "yes", False))
    no_push = bool(getattr(args, "no_push", False))
    yes_to_all = bool(getattr(args, "yes_to_all", False)) or json_output
    parent = getattr(args, "parent", None)
    launch_feedback = getattr(args, "launch_feedback", None)
    expect_prompt_snapshot = bool(getattr(args, "expect_prompt_snapshot", False))
    extra_waits = _wait_spec_from_args(args)

    from sase.bead.cli_work_from_plan import (
        EpicSponsorCanceledError,
        PlanFileWorkError,
        is_plan_file_target,
        work_from_plan_file,
    )
    from sase.bead.epic_launch import finish_epic_launch
    from sase.core.created_epics import resolve_creator_artifacts_dir

    if is_plan_file_target(target):
        if launch_feedback:
            if json_output:
                print(
                    json.dumps(
                        {
                            "ok": False,
                            "mode": "plan_file",
                            "error": (
                                "--launch-feedback only applies when the bead "
                                "work target is a task or flag bead"
                            ),
                        },
                        sort_keys=True,
                    )
                )
            else:
                print(
                    "Error: --launch-feedback only applies when the bead work "
                    "target is a task or flag bead",
                    file=sys.stderr,
                )
            raise SystemExit(1)
        timer = timer_factory(
            target,
            dry_run=dry_run,
            target_index=target_index,
            target_count=target_count,
            correlation_id=correlation_id,
        )
        from sase.bead.cli_work_tale import (
            TaleWorkOptions,
            find_tale,
            handle_tale_work,
        )

        if (tale := find_tale(target)) is not None:
            handle_tale_work(
                target,
                tale,
                TaleWorkOptions(
                    dry_run=dry_run,
                    confirmed=yes or yes_to_all,
                    no_push=no_push,
                    wait=extra_waits,
                    wait_text=getattr(args, "wait", None),
                    urgency=urgency,
                    inapplicable=tuple(
                        flag
                        for flag, value in (
                            ("--capacity", capacity),
                            ("--weight", weight),
                            ("--queue", queue_roles or None),
                            ("--parent", parent),
                            ("--artifacts-dir", artifacts_dir),
                            ("--cl-name", cl_name),
                        )
                        if value is not None
                    ),
                ),
                json_output=json_output,
                timer=timer,
            )
            return
        captured = io.StringIO()
        output_context = (
            contextlib.redirect_stdout(captured)
            if json_output
            else contextlib.nullcontext()
        )
        creator_artifacts_dir, creator_via = resolve_creator_artifacts_dir(
            artifacts_dir
        )
        try:
            with timer, output_context:
                result = work_from_plan_file(
                    target,
                    dry_run=dry_run,
                    yes=yes,
                    yes_to_all=yes_to_all,
                    no_push=no_push,
                    parent=parent,
                    render=not json_output,
                    expect_prompt_snapshot=expect_prompt_snapshot,
                    timer=timer,
                    extra_waits=extra_waits,
                    capacity=capacity,
                    weight=weight,
                    queue_roles=queue_roles,
                    urgency=urgency,
                    creator_artifacts_dir=creator_artifacts_dir,
                    creator_via=creator_via,
                )
        except EpicSponsorCanceledError as exc:
            finish_epic_launch(
                target,
                artifacts_dir=artifacts_dir,
                cl_name=cl_name,
                canceled_reason=str(exc),
                wait_spec=extra_waits,
                capacity=capacity,
                weight=weight,
                queue_roles=queue_roles,
                urgency=urgency,
            )
            if json_output:
                print(
                    json.dumps(
                        {
                            "ok": True,
                            "mode": "plan_file",
                            "launched": False,
                            "launch_state": "canceled",
                            "reason": str(exc),
                        },
                        sort_keys=True,
                    )
                )
            else:
                print(f"Epic not launched: {exc}")
            return
        except PlanFileWorkError as exc:
            finish_epic_launch(
                target,
                artifacts_dir=artifacts_dir,
                cl_name=cl_name,
                error=exc,
                wait_spec=extra_waits,
                capacity=capacity,
                weight=weight,
                queue_roles=queue_roles,
                urgency=urgency,
            )
            if json_output:
                payload: dict[str, object] = {
                    "ok": False,
                    "mode": "plan_file",
                    "error": str(exc),
                }
                if exc.resume_command is not None:
                    payload["resume_command"] = exc.resume_command
                if exc.validation is not None:
                    payload["diagnostics"] = [
                        {
                            "severity": diagnostic.severity.value,
                            "code": diagnostic.code,
                            "field_path": diagnostic.field_path,
                            "message": diagnostic.message,
                            "line": diagnostic.line,
                        }
                        for diagnostic in exc.validation.diagnostics
                    ]
                print(json.dumps(payload, sort_keys=True))
            else:
                print(f"Error: {exc}", file=sys.stderr)
                if exc.resume_command is not None:
                    print(
                        f"Resume with:\n  {exc.resume_command}",
                        file=sys.stderr,
                    )
            raise SystemExit(1) from exc
        except Exception as exc:
            finish_epic_launch(
                target,
                artifacts_dir=artifacts_dir,
                cl_name=cl_name,
                error=exc,
                wait_spec=extra_waits,
                capacity=capacity,
                weight=weight,
                queue_roles=queue_roles,
                urgency=urgency,
            )
            raise
        finish_epic_launch(
            target,
            artifacts_dir=artifacts_dir,
            cl_name=cl_name,
            result=result,
            wait_spec=extra_waits,
            capacity=capacity,
            weight=weight,
            queue_roles=queue_roles,
            urgency=urgency,
        )
        if json_output:
            print(json.dumps(result.to_json(), sort_keys=True))
        return

    plan_file_only_flags = [
        flag
        for flag, value in (
            ("--parent", parent),
            ("--artifacts-dir", artifacts_dir),
            ("--cl-name", cl_name),
        )
        if value is not None
    ]
    if plan_file_only_flags:
        flags = ", ".join(plan_file_only_flags)
        noun = "option" if len(plan_file_only_flags) == 1 else "options"
        _exit_bead_id_error(
            f"{flags} {noun} only applies when the bead work target is a plan file",
            target=target,
            json_output=json_output,
        )

    # Resolve through the compatibility module at call time so callers that
    # replace its launch helper continue to affect CLI dispatch.
    from sase.bead import cli_work_handler

    bead_context = _resolve_bead_id_work_context(
        target,
        dry_run=dry_run,
        json_output=json_output,
    )
    routed_target = (
        bead_context.resolved_ids[0] if bead_context.resolved_ids else target
    )
    launch_context = _owner_launch_context(bead_context)

    timer = timer_factory(
        target,
        dry_run=dry_run,
        target_index=target_index,
        target_count=target_count,
        correlation_id=correlation_id,
    )
    with timer, contextlib.ExitStack() as stack:
        with timer.stage("project_open"):
            opener = get_read_view if dry_run else get_project
            proj = stack.enter_context(opener(bead_context=bead_context))
        with timer.stage("initial_show"):
            try:
                issue = proj.show(routed_target)
                target = issue.id
                timer.add_fields(
                    bead_id=target,
                    project=bead_context.project_key or "",
                )
            except KeyError:
                _exit_bead_id_error(
                    f"issue not found: {routed_target}",
                    target=target,
                    json_output=json_output,
                )
            except ValueError as exc:
                _exit_bead_id_error(
                    str(exc),
                    target=target,
                    json_output=json_output,
                )
        if issue.issue_type != IssueType.PLAN:
            if issue.issue_type is IssueType.TASK:
                if capacity is not None or weight is not None or queue_roles:
                    flag = (
                        "--capacity"
                        if capacity is not None
                        else "--weight"
                        if weight is not None
                        else "--queue"
                    )
                    _exit_bead_id_error(
                        f"{flag} only applies to epic plan bead or plan-file "
                        f"targets (got task bead {target})",
                        target=target,
                        json_output=json_output,
                    )
                from sase.bead.cli_work_from_plan_store import epic_plan_launch_lock
                from sase.bead.launch_refusal import record_launch_refusal
                from sase.bead.task_launch import TaskLaunchBlocked

                captured = io.StringIO()
                output_context = (
                    contextlib.redirect_stdout(captured)
                    if json_output
                    else contextlib.nullcontext()
                )
                try:
                    with contextlib.ExitStack() as lock_stack:
                        with timer.stage("plan_launch_lock"):
                            lock_stack.enter_context(
                                epic_plan_launch_lock(proj.root_dir)
                            )
                        lock_stack.enter_context(output_context)
                        task_result = cli_work_handler.launch_task_bead_work(
                            proj,
                            target,
                            dry_run=dry_run,
                            yes=yes,
                            no_push=no_push,
                            yes_to_all=yes_to_all,
                            feedback=launch_feedback,
                            urgency=urgency,
                            timer=timer,
                            bead_context=launch_context,
                        )
                except TaskLaunchBlocked as exc:
                    record_launch_refusal(
                        None if dry_run else exc.refusal,
                        project=bead_context.project_key,
                        bead_id=target,
                    )
                    if json_output:
                        print(
                            json.dumps(
                                {
                                    "ok": False,
                                    "mode": "bead_id",
                                    "task_id": target,
                                    "error": str(exc),
                                },
                                sort_keys=True,
                            )
                        )
                    else:
                        print(f"Error: {exc}", file=sys.stderr)
                    raise SystemExit(2) from exc
                except cli_work_handler.TaskBeadWorkError as exc:
                    record_launch_refusal(
                        None if dry_run else exc.refusal,
                        project=bead_context.project_key,
                        bead_id=target,
                    )
                    if json_output:
                        print(
                            json.dumps(
                                {
                                    "ok": False,
                                    "mode": "bead_id",
                                    "task_id": target,
                                    "error": str(exc),
                                },
                                sort_keys=True,
                            )
                        )
                    else:
                        print(f"Error: {exc}", file=sys.stderr)
                    raise SystemExit(1) from exc
                if json_output:
                    task_payload: dict[str, object] = {
                        "ok": True,
                        "mode": "bead_id",
                        "dry_run": dry_run,
                        "task_id": task_result.task_id,
                        "agent_name": task_result.agent_name,
                        "launch_state": task_result.launch_state,
                        "launched": task_result.launched,
                        "workspace_num": task_result.workspace_num,
                    }
                    if urgency is not None:
                        task_payload["urgency"] = urgency
                    print(json.dumps(task_payload, sort_keys=True))
                return
            _exit_bead_id_error(
                "sase bead work only applies to epic plan, task, or flag beads "
                f"(got {issue.issue_type.value} for {target})",
                target=target,
                json_output=json_output,
            )
        if launch_feedback:
            _exit_bead_id_error(
                "--launch-feedback only applies when the bead work target is "
                "a task or flag bead",
                target=target,
                json_output=json_output,
            )
        if issue.tier == BeadTier.EPIC:
            from sase.bead.cli_work_from_plan_store import epic_plan_launch_lock
            from sase.bead.project_name import infer_project_name_from_cwd
            from sase.bead.recovery_submit import (
                RecoveryGuardError,
                recovery_guard_from_env,
            )

            try:
                recovery_guard = recovery_guard_from_env(
                    bead_context.project_key,
                    # A local hit names no project, so the checkout vouches.
                    checkout_project=(
                        None
                        if bead_context.project_key
                        else infer_project_name_from_cwd
                    ),
                )
            except RecoveryGuardError as exc:
                _exit_bead_id_error(
                    str(exc),
                    target=target,
                    json_output=json_output,
                )
            captured = io.StringIO()
            output_context = (
                contextlib.redirect_stdout(captured)
                if json_output
                else contextlib.nullcontext()
            )
            try:
                with contextlib.ExitStack() as lock_stack:
                    with timer.stage("plan_launch_lock"):
                        lock_stack.enter_context(epic_plan_launch_lock(proj.root_dir))
                    lock_stack.enter_context(output_context)
                    launched = cli_work_handler.launch_epic_bead_work(
                        proj,
                        target,
                        dry_run=dry_run,
                        yes=yes,
                        no_push=no_push,
                        yes_to_all=yes_to_all,
                        timer=timer,
                        extra_waits=extra_waits,
                        capacity=capacity,
                        weight=weight,
                        queue_roles=queue_roles,
                        urgency=urgency,
                        bead_context=launch_context,
                        recovery_guard=recovery_guard,
                        # A guarded recovery launches all of it or nothing.
                        leave_out_stuck=recovery_guard is None,
                    )
            except cli_work_handler.BeadWorkError as exc:
                if json_output:
                    print(
                        json.dumps(
                            {
                                "ok": False,
                                "mode": "bead_id",
                                "epic_id": target,
                                "error": str(exc),
                            },
                            sort_keys=True,
                        )
                    )
                else:
                    print(f"Error: {exc}", file=sys.stderr)
                raise SystemExit(1) from exc
            not_started = tuple(getattr(launched, "not_started", ()))
            error = None
            if not_started and not dry_run:
                from sase.bead._cli_work_handler_shared import resume_command
                from sase.bead.cli_work_leave_out import not_started_message

                error = not_started_message(
                    not_started,
                    resume_command=resume_command(
                        target,
                        capacity=capacity,
                        weight=weight,
                        queue_roles=queue_roles,
                        urgency=urgency,
                    ),
                )
            if json_output:
                from sase.bead.cli_work_from_plan_types import (
                    normalize_epic_launch_result,
                )

                phase_ids = [
                    phase.id
                    for phase in proj.get_epic_children(target)
                    if phase.issue_type is IssueType.PHASE
                ]
                launch_view = normalize_epic_launch_result(
                    launched,
                    fallback_launched_agent_names=(
                        *phase_ids,
                        f"{target}.land",
                    ),
                )
                from sase.macro.queue_directive import queue_capacity_json_fields

                success_payload: dict[str, object] = {
                    "ok": error is None,
                    "mode": "bead_id",
                    "dry_run": dry_run,
                    "epic_id": target,
                    "phase_bead_ids": phase_ids,
                    "launch_state": launch_view.launch_state,
                    "launched": launch_view.launched,
                    "launched_agent_names": list(launch_view.launched_agent_names),
                    "preserved_agent_names": list(launch_view.preserved_agent_names),
                    "workspace_num": launch_view.workspace_num,
                }
                success_payload.update(queue_capacity_json_fields(capacity))
                if weight is not None:
                    success_payload["weight"] = weight
                if queue_roles:
                    success_payload["queue_roles"] = queue_roles
                if urgency is not None:
                    success_payload["urgency"] = urgency
                if launch_view.not_started:
                    success_payload["not_started"] = [
                        {
                            "agent_name": item.agent_name,
                            "bead_id": item.bead_id,
                            "reason": item.reason,
                        }
                        for item in launch_view.not_started
                    ]
                if error is not None:
                    success_payload["error"] = error
                print(json.dumps(success_payload, sort_keys=True))
            elif error is not None:
                print(f"Error: {error}", file=sys.stderr)
            if error is not None:
                raise SystemExit(1)
            return

        tier = issue.tier.value if issue.tier else "missing tier"
        _exit_bead_id_error(
            f"sase bead work only applies to epic plan beads (got {tier} for {target})",
            target=target,
            json_output=json_output,
        )


def _resolve_bead_id_work_context(
    target: str,
    *,
    dry_run: bool,
    json_output: bool,
) -> BeadOperationContext:
    from sase.bead.operation_context import (
        BeadOperationRoutingError,
        resolve_operation_context_for_targets,
    )

    try:
        return resolve_operation_context_for_targets(
            [target],
            for_write=not dry_run,
            materialize=not dry_run,
        )
    except BeadOperationRoutingError as exc:
        _exit_bead_id_error(
            str(exc),
            target=target,
            json_output=json_output,
        )


def _owner_launch_context(
    bead_context: BeadOperationContext,
) -> BeadOperationContext | None:
    """Return a launch context only when routing selected a project owner."""
    return bead_context if bead_context.project_key else None


def _wait_spec_from_args(args: argparse.Namespace) -> PromptWaitDirective | None:
    """Parse ``--wait`` before any bead or file mutation; exit 2 on failure."""
    raw = getattr(args, "wait", None)
    if raw is None:
        return None
    from sase.wait_spec import WaitSpecError, parse_wait_spec

    try:
        return parse_wait_spec(raw)
    except WaitSpecError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        raise SystemExit(2) from exc


def _validate_queue_args(args: argparse.Namespace) -> None:
    """Validate queue overrides before any store or launch side effects."""
    from sase.bead.work_queue_flags import parse_queue_role_specs
    from sase.macro.directives import DirectiveError
    from sase.macro.queue_directive import (
        validate_queue_capacity_or_multiplier,
        validate_queue_weight,
    )
    from sase.macro.urgency_directive import require_urgency_level

    try:
        if getattr(args, "capacity", None) is not None:
            args.capacity = validate_queue_capacity_or_multiplier(args.capacity)
        if getattr(args, "weight", None) is not None:
            args.weight = validate_queue_weight(args.weight)
        if getattr(args, "queue", None):
            args.queue_roles = parse_queue_role_specs(args.queue)
        if getattr(args, "urgency", None) is not None:
            require_urgency_level(args.urgency)
    except (DirectiveError, ValueError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        raise SystemExit(2) from exc


def _code_swap_lock_error(blocked_by: str | None) -> str:
    detail = f" ({blocked_by})" if blocked_by else ""
    return (
        "sase dev update is swapping the installed source tree"
        f"{detail}. No work was started. Re-run this command once the update "
        "finishes."
    )


def _code_swap_since_start_error() -> str:
    return (
        "a code swap completed while this command was starting, so modules it "
        "had already loaded may be stale. No work was started. Re-run this "
        "command."
    )


def _exit_code_swap_lock_error(
    message: str,
    *,
    target: str,
    json_output: bool,
) -> NoReturn:
    if json_output:
        print(
            json.dumps(
                {
                    "ok": False,
                    "mode": "bead_work",
                    "target": target,
                    "error": message,
                },
                sort_keys=True,
            )
        )
    else:
        print(f"Error: {message}", file=sys.stderr)
    raise SystemExit(1)


def _exit_bead_id_error(
    message: str,
    *,
    target: str,
    json_output: bool,
) -> NoReturn:
    if json_output:
        print(
            json.dumps(
                {
                    "ok": False,
                    "mode": "bead_id",
                    "epic_id": target,
                    "error": message,
                },
                sort_keys=True,
            )
        )
    else:
        print(f"Error: {message}", file=sys.stderr)
    raise SystemExit(1)
