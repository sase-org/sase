"""Apply a planned ``sase agent restart``.

Execution is the mutating half: it snapshots a recovery bundle, stops the old
row, releases the reserved name, then relaunches the rewritten prompt from the
home directory so an untagged prompt cannot inherit the operator's current
workspace. Each step after the kill reports a status instead of raising, so a
partial restart still hands back a recovery command.
"""

from __future__ import annotations

import contextlib
import time
from pathlib import Path

from sase.agent._restart_observe import (
    ClockFn,
    RestartObserver,
    RestartStepRecord,
    elapsed_ms,
    notify_step_start,
    record_step_finish,
)
from sase.agent._restart_recovery import prepare_recovery
from sase.agent._restart_types import (
    AgentRestartOutcome,
    AgentRestartPlan,
    ProgressFn,
)
from sase.agent.running import KillResult


def execute_agent_restart(
    plan: AgentRestartPlan,
    *,
    progress: ProgressFn | None = None,
    extra_evidence: dict[str, object] | None = None,
    observer: RestartObserver | None = None,
    clock: ClockFn | None = None,
) -> AgentRestartOutcome:
    """Stop the old agent, wipe its name, and relaunch the rewritten prompt.

    ``extra_evidence`` maps recovery-bundle filenames to content and is
    written before the wipe, so an auto-restart's verdict, witnesses, and
    error report survive it. *observer* receives start events before each
    slow call returns; *clock* is an injectable monotonic clock.
    """
    from sase.agent.force_reuse_launch import apply_force_reuse_launch
    from sase.agent.clan_membership import continued_clan_tribe_env
    from sase.agent.launch_bead import relaunched_launch_bead_env
    from sase.agent.launch_cwd import launch_agents_from_cwd
    from sase.agent.running import dismiss_named_agent, kill_named_agent

    emit = progress or (lambda _step, _status, _detail: None)
    monotonic = clock or time.monotonic
    steps: list[RestartStepRecord] = []

    notify_step_start(observer, "recovery")
    recovery_started = monotonic()
    recovery_dir, recovery_command, recovery_prompt = prepare_recovery(
        plan, emit, extra_evidence=extra_evidence
    )
    recovery_elapsed = elapsed_ms(recovery_started, monotonic)
    if recovery_dir is None:
        record_step_finish(
            steps,
            observer=observer,
            name="recovery",
            outcome="warn",
            detail="could not persist a recovery bundle",
            elapsed_ms=recovery_elapsed,
        )
    else:
        record_step_finish(
            steps,
            observer=observer,
            name="recovery",
            outcome="ok",
            detail="",
            elapsed_ms=recovery_elapsed,
        )

    notify_step_start(observer, "stopped")
    stopped_started = monotonic()
    if not plan.agent.is_done:
        stop = kill_named_agent(plan.name, exact_name=True, include_dead=True)
        stop_action = "killed"
        killed = True
    else:
        stop = dismiss_named_agent(plan.name, exact_name=True)
        stop_action = "dismissed"
        killed = False
    stopped_elapsed = elapsed_ms(stopped_started, monotonic)
    if not stop.success:
        emit("stopped", "fail", stop.message)
        record_step_finish(
            steps,
            observer=observer,
            name="stopped",
            outcome="fail",
            detail=stop.message,
            elapsed_ms=stopped_elapsed,
        )
        return AgentRestartOutcome(
            status="kill_failed",
            name=plan.name,
            stop_action=stop_action,
            stop_result=stop,
            error=stop.message,
            recovery_command=recovery_command,
            recovery_dir=recovery_dir,
            recovery_prompt=recovery_prompt,
            steps=tuple(steps),
        )
    stopped_detail = _stopped_detail(stop, plan, killed=killed)
    emit("stopped", "ok", stopped_detail)
    record_step_finish(
        steps,
        observer=observer,
        name="stopped",
        outcome="ok",
        detail=stopped_detail,
        elapsed_ms=stopped_elapsed,
    )

    notify_step_start(observer, "name")
    name_started = monotonic()
    try:
        apply_force_reuse_launch(plan.force_reuse_plan)
    except Exception as exc:
        emit("name", "fail", str(exc))
        record_step_finish(
            steps,
            observer=observer,
            name="name",
            outcome="fail",
            detail=str(exc),
            elapsed_ms=elapsed_ms(name_started, monotonic),
        )
        return AgentRestartOutcome(
            status="wipe_failed",
            name=plan.name,
            stop_action=stop_action,
            stop_result=stop,
            error=str(exc),
            recovery_command=recovery_command,
            recovery_dir=recovery_dir,
            recovery_prompt=recovery_prompt,
            steps=tuple(steps),
        )
    name_detail = f"released '{plan.presented_name}' for reuse"
    emit("name", "ok", name_detail)
    record_step_finish(
        steps,
        observer=observer,
        name="name",
        outcome="ok",
        detail=name_detail,
        elapsed_ms=elapsed_ms(name_started, monotonic),
    )

    notify_step_start(observer, "launched")
    launched_started = monotonic()
    try:
        from sase.env_contracts import SASE_LAUNCH_SUBMITTED_AT_ENV

        from sase.axe.commit_expectation_stamp import (
            relaunch_commit_expectation_env,
        )
        from sase.axe.queue_weight_stamp import relaunch_queue_weight_role_env

        restart_segment_envs = [
            None
            if env is None
            else {
                key: value
                for key, value in env.items()
                if key != SASE_LAUNCH_SUBMITTED_AT_ENV
            }
            for env in plan.force_reuse_plan.segment_envs
        ]
        # A restarted agent keeps the bead it was launched for and its clan's
        # declared tribe, which a prompt that only joins does not name. A stamped
        # one (e.g. a phase relaunched by its bead-ID name) is stamped again
        # from its recorded launch identity.
        relaunch_env = {
            **relaunched_launch_bead_env(plan.meta, plan.project),
            **continued_clan_tribe_env(plan.meta),
            **relaunch_commit_expectation_env(plan.meta),
            **relaunch_queue_weight_role_env(plan.meta),
        }
        if relaunch_env:
            restart_segment_envs = [
                {**(env or {}), **relaunch_env} for env in restart_segment_envs
            ] or [dict(relaunch_env)]
        with contextlib.chdir(Path.home()):
            results = launch_agents_from_cwd(
                plan.force_reuse_plan.rewritten_prompt,
                segment_extra_env=restart_segment_envs,
                origin="generated",
            )
    except Exception as exc:
        emit("launched", "fail", str(exc))
        record_step_finish(
            steps,
            observer=observer,
            name="launched",
            outcome="fail",
            detail=str(exc),
            elapsed_ms=elapsed_ms(launched_started, monotonic),
        )
        return _partial_outcome(
            plan,
            stop_action=stop_action,
            stop=stop,
            error=str(exc),
            recovery_command=recovery_command,
            recovery_dir=recovery_dir,
            recovery_prompt=recovery_prompt,
            steps=tuple(steps),
        )
    if not results:
        emit("launched", "fail", "agent launch produced no results")
        record_step_finish(
            steps,
            observer=observer,
            name="launched",
            outcome="fail",
            detail="agent launch produced no results",
            elapsed_ms=elapsed_ms(launched_started, monotonic),
        )
        return _partial_outcome(
            plan,
            stop_action=stop_action,
            stop=stop,
            error="agent launch produced no results",
            recovery_command=recovery_command,
            recovery_dir=recovery_dir,
            recovery_prompt=recovery_prompt,
            steps=tuple(steps),
        )

    launched = results[0]
    launched_detail = _launched_detail(launched.pid, launched.workspace_num)
    emit("launched", "ok", launched_detail)
    record_step_finish(
        steps,
        observer=observer,
        name="launched",
        outcome="ok",
        detail=launched_detail,
        elapsed_ms=elapsed_ms(launched_started, monotonic),
    )
    renamed_to = _renamed_to(plan.name, getattr(launched, "agent_name", None))
    if renamed_to is not None:
        rename_detail = f"launched as '{renamed_to}', not '{plan.name}'"
        emit("name", "warn", rename_detail)
        record_step_finish(
            steps,
            observer=observer,
            name="name",
            outcome="warn",
            detail=rename_detail,
            elapsed_ms=0,
        )
    return AgentRestartOutcome(
        status="ok",
        name=plan.name,
        stop_action=stop_action,
        stop_result=stop,
        launched_pid=launched.pid,
        launched_workspace_num=launched.workspace_num,
        launched_artifacts_dir=launched.artifacts_dir or None,
        recovery_command=recovery_command,
        recovery_dir=recovery_dir,
        recovery_prompt=recovery_prompt,
        renamed_to=renamed_to,
        steps=tuple(steps),
    )


def _partial_outcome(
    plan: AgentRestartPlan,
    *,
    stop_action: str,
    stop: KillResult,
    error: str,
    recovery_command: str | None,
    recovery_dir: str | None,
    recovery_prompt: str | None,
    steps: tuple[RestartStepRecord, ...] = (),
) -> AgentRestartOutcome:
    return AgentRestartOutcome(
        status="partial",
        name=plan.name,
        stop_action=stop_action,
        stop_result=stop,
        error=error,
        recovery_command=recovery_command,
        recovery_dir=recovery_dir,
        recovery_prompt=recovery_prompt,
        steps=steps,
    )


def _renamed_to(expected: str, launched_name: object) -> str | None:
    if not isinstance(launched_name, str) or not launched_name:
        return None
    return launched_name if launched_name != expected else None


def _stopped_detail(stop: KillResult, plan: AgentRestartPlan, *, killed: bool) -> str:
    bits: list[str] = []
    if killed and stop.pid is not None:
        bits.append(f"killed PID {stop.pid}")
    elif killed:
        bits.append(stop.message)
    else:
        bits.append("dismissed completed row")
    if plan.preview.workspace_num is not None:
        bits.append(f"workspace #{plan.preview.workspace_num} released")
    return " · ".join(bits)


def _launched_detail(pid: int, workspace_num: int) -> str:
    if workspace_num:
        return f"PID {pid} · workspace #{workspace_num}"
    return f"PID {pid}"
