"""Execute planned editable-install dev updates."""

from __future__ import annotations

import time
from collections.abc import Callable
from dataclasses import replace

from sase.dev_update.code_swap_lock import (
    CodeSwapReadersWaitResult,
    CodeSwapWait,
    code_swap_writer_lock,
    wait_for_code_swap_readers,
)
from sase.dev_update.command import (
    DEV_UPDATE_COMMAND_TIMEOUT_SECONDS as DEV_UPDATE_COMMAND_TIMEOUT_SECONDS,
    run_dev_update_command as run_dev_update_command,
)
from sase.dev_update.models import (
    DevCommandRunner,
    DevExecutedCommand,
    DevRustPrebuildResult,
    DevUpdatePlan,
    DevUpdateResult,
)
from sase.dev_update.outcomes import failed_result, skipped_outcomes, success_outcomes
from sase.dev_update.progress import (
    MERGE_STEP_ID,
    MERGE_STEP_TITLE,
    NULL_PROGRESS,
    merge_child_id,
    merge_child_title,
    reconcile_step_id,
    reconcile_step_title,
    root_display_names,
)
from sase.dev_update.reconcile import run_reconcile_steps
from sase.dev_update.roots import (
    fetch_actionable_roots,
    merge_actionable_roots,
    preflight_actionable_roots,
)
from sase.update_progress import StepSpec, UpdateProgress

__all__ = [
    "DEV_UPDATE_COMMAND_TIMEOUT_SECONDS",
    "execute_dev_update",
    "run_dev_update_command",
]


def execute_dev_update(
    plan: DevUpdatePlan,
    *,
    run: DevCommandRunner,
    clock: Callable[[], float] = time.monotonic,
    progress: UpdateProgress = NULL_PROGRESS,
    wait: CodeSwapWait | None = None,
) -> DevUpdateResult:
    """Execute ``plan`` with a fully injected subprocess runner."""
    start = clock()
    commands: list[DevExecutedCommand] = []
    rust_prebuild = DevRustPrebuildResult()

    def finish(result: DevUpdateResult) -> DevUpdateResult:
        return replace(result, duration_seconds=max(0.0, clock() - start))

    # Reconcile steps can exist without actionable checkouts (for example a
    # dev install restoring the editable sase-core-rs build over a published
    # wheel), so an empty root set alone does not make the plan a no-op.
    if not plan.actionable_roots and not plan.reconcile_steps:
        return finish(
            DevUpdateResult(
                changed=False,
                outcomes=skipped_outcomes(plan),
                commands=(),
                rust_prebuild=rust_prebuild,
            )
        )

    missing_tools_failure = _fail_missing_tools(plan, progress)
    if missing_tools_failure is not None:
        return finish(
            failed_result(
                plan,
                missing_tools_failure,
                commands,
                changed=False,
                rust_prebuild=rust_prebuild,
            )
        )

    deadline: float | None = None
    if wait is not None:
        deadline = clock() + wait.timeout_seconds
        readers: CodeSwapReadersWaitResult = wait_for_code_swap_readers(
            wait, deadline=deadline
        )
        if not readers.cleared:
            if readers.cancelled:
                reason = _code_swap_cancelled_reason(readers.blocked_by)
            else:
                reason = _code_swap_timeout_reason(
                    readers.blocked_by, wait.timeout_seconds
                )
            return finish(
                failed_result(
                    plan,
                    reason,
                    commands,
                    changed=False,
                    rust_prebuild=rust_prebuild,
                )
            )

    _declare_plan_steps(progress, plan)
    progress.start(MERGE_STEP_ID)

    fetch_failure = fetch_actionable_roots(
        plan.actionable_roots, run, commands, clock, progress
    )
    if fetch_failure is not None:
        progress.finish(MERGE_STEP_ID, "failed", detail=fetch_failure)
        return finish(
            failed_result(
                plan,
                fetch_failure,
                commands,
                changed=False,
                rust_prebuild=rust_prebuild,
            )
        )

    preflight_failure = preflight_actionable_roots(
        plan.actionable_roots, run, commands, clock, progress
    )
    if preflight_failure is not None:
        progress.finish(MERGE_STEP_ID, "failed", detail=preflight_failure)
        return finish(
            failed_result(
                plan,
                preflight_failure,
                commands,
                changed=False,
                rust_prebuild=rust_prebuild,
            )
        )

    with code_swap_writer_lock(wait=wait, deadline=deadline) as lock:
        if not lock.acquired:
            if wait is None or lock.wait_stop not in ("timeout", "cancelled"):
                reason = _code_swap_deferred_reason(lock.blocked_by)
            elif lock.wait_stop == "cancelled":
                reason = _code_swap_cancelled_reason(lock.blocked_by)
            else:
                timeout = wait.timeout_seconds if wait is not None else 0.0
                reason = _code_swap_timeout_reason(lock.blocked_by, timeout)
            # Finishing the parent marks its still-running children skipped,
            # and the deferral itself is a warning, not a failure.
            progress.finish(MERGE_STEP_ID, "warned", detail=reason)
            return finish(
                failed_result(
                    plan,
                    reason,
                    commands,
                    changed=False,
                    rust_prebuild=rust_prebuild,
                )
            )
        if wait is not None and lock.waited:
            revalidate = preflight_actionable_roots(
                plan.actionable_roots, run, commands, clock, progress
            )
            if revalidate is not None:
                progress.finish(MERGE_STEP_ID, "failed", detail=revalidate)
                return finish(
                    failed_result(
                        plan,
                        revalidate,
                        commands,
                        changed=False,
                        rust_prebuild=rust_prebuild,
                    )
                )

        (
            merge_failure,
            merged_any,
            root_diffstats,
            root_commits,
        ) = merge_actionable_roots(
            plan.actionable_roots, run, commands, clock, progress
        )
        if merge_failure is not None:
            progress.finish(MERGE_STEP_ID, "failed", detail=merge_failure)
            return finish(
                failed_result(
                    plan,
                    merge_failure,
                    commands,
                    changed=merged_any,
                    rust_prebuild=rust_prebuild,
                )
            )
        progress.finish(MERGE_STEP_ID, "done")

        reconcile_failure, rust_prebuild, core_bindings_verified = run_reconcile_steps(
            plan.reconcile_steps, run, commands, clock, progress
        )
        if reconcile_failure is not None:
            return finish(
                replace(
                    failed_result(
                        plan,
                        reconcile_failure,
                        commands,
                        changed=merged_any or bool(commands),
                        rust_prebuild=rust_prebuild,
                    ),
                    core_bindings_verified=core_bindings_verified,
                )
            )

        return finish(
            DevUpdateResult(
                changed=True,
                outcomes=success_outcomes(plan, root_diffstats, root_commits),
                commands=tuple(commands),
                rust_prebuild=rust_prebuild,
                core_bindings_verified=core_bindings_verified,
            )
        )


def _fail_missing_tools(plan: DevUpdatePlan, progress: UpdateProgress) -> str | None:
    """Fail the first step whose tools are missing, before anything runs.

    Reconcile steps run after the checkouts move, so discovering the problem
    there would leave new Python code next to a stale Rust extension.
    """
    for index, step in enumerate(plan.reconcile_steps):
        if not step.missing_tools:
            continue
        reason = step.reason or f"missing tools: {', '.join(step.missing_tools)}"
        _declare_plan_steps(progress, plan)
        progress.start(reconcile_step_id(index))
        progress.finish(reconcile_step_id(index), "failed", detail=reason)
        return reason
    return None


def _declare_plan_steps(progress: UpdateProgress, plan: DevUpdatePlan) -> None:
    """Declare the merge tree and reconcile rows up front.

    A no-op on the null sink. Declaring before the first fetch is what
    makes the pending rows visible while slow subprocesses run.
    """
    display_names = root_display_names(
        tuple(root.git_root for root in plan.actionable_roots)
    )
    progress.declare(
        (
            StepSpec(MERGE_STEP_ID, MERGE_STEP_TITLE),
            *(
                StepSpec(
                    merge_child_id(root.git_root),
                    merge_child_title(display_names[root.git_root]),
                    parent_id=MERGE_STEP_ID,
                )
                for root in plan.actionable_roots
            ),
            *(
                StepSpec(reconcile_step_id(index), reconcile_step_title(step))
                for index, step in enumerate(plan.reconcile_steps)
            ),
        )
    )


def _code_swap_deferred_reason(blocked_by: str | None) -> str:
    detail = blocked_by or "a running sase process"
    return (
        f"deferred: {detail} is running against this checkout; "
        "re-run `sase update` when it finishes"
    )


def _format_wait_duration(seconds: float) -> str:
    if seconds >= 3600 and seconds % 3600 == 0:
        return f"{int(seconds // 3600)}h"
    if seconds >= 60 and seconds % 60 == 0:
        return f"{int(seconds // 60)}m"
    if seconds >= 60:
        return f"{seconds / 60:g}m"
    return f"{seconds:g}s"


def _code_swap_timeout_reason(blocked_by: str | None, timeout_seconds: float) -> str:
    holder = blocked_by or "a running sase process"
    return (
        f"deferred: {holder} was still running against this checkout "
        f"after waiting {_format_wait_duration(timeout_seconds)}; "
        "re-run the update when it finishes"
    )


def _code_swap_cancelled_reason(blocked_by: str | None) -> str:
    holder = blocked_by or "a running sase process"
    return f"deferred: update cancelled while waiting for {holder}"
