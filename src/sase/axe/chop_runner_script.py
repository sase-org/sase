"""Script-chop orchestration and compatibility surface for the shared runner."""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime
from pathlib import Path
from typing import Any

from sase.ace.hooks.processes import is_process_running
from sase.bead.changes.origin import bead_event_origin_env
from sase.core.time import get_timezone

from .chop_agents import build_chop_launch_env
from .chop_env import add_job_env_aliases, chop_target_env, resolve_chop_env
from .chop_lifecycle import finalize_launched_chop_runs
from .chop_policy import (
    ChopPreflight,
    evaluate_chop_preflight,
    record_chop_checkpoint_event,
)
from .chop_runner_policy import (
    record_checkpoint_best_effort,
    record_preflight_outcome,
)
from .chop_runner_context import build_oneshot_context
from .chop_runner_script_dedupe import (
    PIDLESS_SCRIPT_CHOP_STALE_FALLBACK_SECONDS,
    active_script_chop_run,
)
from .chop_runner_script_lifecycle import (
    append_structured_result_summary as _append_structured_result_summary,
    finalize_script_chop_run as _finalize,
)
from .chop_runner_script_result import process_script_chop_result
from .chop_runner_trace import NO_PYTHON_TRACEBACK, capture_traceback
from .chop_runner_types import ChopRunOutcome
from .chop_subprocess_diagnostics import capture_chop_subprocess_diagnostic
from .chop_script_runner import discover_chop_script, stream_chop_script
from .chop_swap_guard import (
    missing_script_grace_reason,
    missing_script_writer_reason,
    probe_writer,
    writer_live_reason,
)
from .chop_script_context import prepare_chop_run_context
from .config import AxeConfig, ChopConfig
from .state import (
    ChopRunEntry,
    ChopRunSource,
    chop_run_context_path,
    chop_run_log_path,
    chop_run_result_path,
    ensure_lumberjack_dirs,
    generate_chop_run_id,
    start_chop_run,
    update_chop_run_pid,
    write_chop_run,
)


def run_script_chop_once(
    *,
    lumberjack_name: str,
    chop: ChopConfig,
    axe_config: AxeConfig,
    chop_timeout_default: int | None,
    wait_runners_default: int | None,
    context_file: str | None,
    source: ChopRunSource,
    started_by: str | None,
    dry_run: bool = False,
    chop_verbose: bool = False,
    force: bool = False,
    discover_chop_script_fn: Callable[
        [str, list[str]], Path | None
    ] = discover_chop_script,
    code_swap_writer_holder_fn: Callable[[], str | None] | None = None,
    stream_chop_script_fn: Callable[..., Any] = stream_chop_script,
    build_context_fn: Callable[[str, AxeConfig], str] = build_oneshot_context,
    is_process_running_fn: Callable[[int], bool] = is_process_running,
    launch_agent_from_cwd_fn: Callable[..., Any] | None = None,
    launch_agents_from_cwd_fn: Callable[..., Any] | None = None,
    pause_requested_fn: Callable[[], bool] | None = None,
) -> ChopRunOutcome:
    resolved_timeout = chop.timeout or chop_timeout_default
    recovery_results = _recover_batches_before_guards(
        lumberjack_name,
        chop.name,
        launch_agent_from_cwd_fn=launch_agent_from_cwd_fn,
        launch_agents_from_cwd_fn=launch_agents_from_cwd_fn,
        pause_requested_fn=pause_requested_fn,
        dry_run=dry_run,
    )
    recovery_hold = next(
        (
            result
            for result in recovery_results
            if result.kind == "blocked" or result.blocked or result.paused
        ),
        None,
    )
    if recovery_hold is not None:
        detail = recovery_hold.reason or "; ".join(
            str(item.get("reason") or item.get("status") or item.get("agent_name"))
            for item in recovery_hold.blocked
        )
        return ChopRunOutcome(
            lumberjack_name=lumberjack_name,
            chop_name=chop.name,
            status="skipped",
            run_id=(recovery_hold.batch_id if recovery_hold.batch_id != "*" else None),
            reason=f"pending batch recovery is held: {detail or 'unknown reason'}",
            skip_reason="inhibited",
            dry_run=dry_run,
            advances_cadence=False,
        )
    if not dry_run:
        from .standing_launch import AgentLaunchers, continue_standing_launch

        continued = continue_standing_launch(
            lumberjack_name,
            chop,
            AgentLaunchers(
                one=launch_agent_from_cwd_fn,
                many=launch_agents_from_cwd_fn,
                pause_requested=pause_requested_fn,
                chop_verbose=chop_verbose,
            ),
        )
        if continued is not None:
            return continued
    finalize_launched_chop_runs(lumberjack_name, [chop.name])
    live = active_script_chop_run(
        lumberjack_name,
        chop.name,
        pidless_stale_after_seconds=resolved_timeout,
        is_process_running_fn=is_process_running_fn,
    )
    # Never overlap the script process itself.  A launched action is different:
    # declarative guards must still get a chance to explain why a later tick is
    # inhibited, and ``--force`` is allowed to bypass that action-level dedupe.
    if live is not None and live.status == "running":
        return ChopRunOutcome(
            lumberjack_name=lumberjack_name,
            chop_name=chop.name,
            status="already_running",
            run_id=live.run_id,
        )

    started_at = datetime.now(get_timezone())
    run_id = generate_chop_run_id(started_at)

    state_dir = ensure_lumberjack_dirs(lumberjack_name)
    if context_file is None:
        try:
            context_file = build_context_fn(lumberjack_name, axe_config)
        except Exception as exc:
            preflight = ChopPreflight(
                outcome="check_error",
                reason=f"could not build job policy context: {exc}",
            )
            return record_preflight_outcome(
                lumberjack_name=lumberjack_name,
                chop_name=chop.name,
                run_id=run_id,
                started_at=started_at,
                source=source,
                started_by=started_by,
                preflight=preflight,
                chop_verbose=chop_verbose,
            )

    preflight = evaluate_chop_preflight(
        lumberjack_name=lumberjack_name,
        chop=chop,
        context_file=context_file,
        scheduled=source == "scheduled",
        force=force,
        now=started_at,
    )
    if preflight.outcome != "fire":
        return record_preflight_outcome(
            lumberjack_name=lumberjack_name,
            chop_name=chop.name,
            run_id=run_id,
            started_at=started_at,
            source=source,
            started_by=started_by,
            preflight=preflight,
            chop_verbose=chop_verbose,
        )
    if live is not None and not force:
        return ChopRunOutcome(
            lumberjack_name=lumberjack_name,
            chop_name=chop.name,
            status="already_running",
            run_id=live.run_id,
        )
    try:
        record_chop_checkpoint_event(
            lumberjack_name,
            chop.name,
            preflight,
            "observed",
            now=started_at,
        )
    except Exception as exc:
        return record_preflight_outcome(
            lumberjack_name=lumberjack_name,
            chop_name=chop.name,
            run_id=run_id,
            started_at=started_at,
            source=source,
            started_by=started_by,
            preflight=ChopPreflight(
                outcome="check_error",
                reason=f"could not persist job checkpoint observation: {exc}",
            ),
            chop_verbose=chop_verbose,
        )

    script_name = chop.script_name
    script = discover_chop_script_fn(script_name, axe_config.chop_script_dirs)
    # Never start a job mid-swap: its script, modules, or binding may be torn.
    swap_holder = probe_writer(code_swap_writer_holder_fn)
    deferral: str | None = None
    if swap_holder is not None:
        deferral = (
            writer_live_reason(chop.name, swap_holder)
            if script is not None
            else missing_script_writer_reason(script_name, swap_holder)
        )
    elif script is None:
        deferral = missing_script_grace_reason(script_name)
    if deferral is not None:
        return _record_swap_deferral(
            lumberjack_name=lumberjack_name,
            chop_name=chop.name,
            run_id=run_id,
            started_at=started_at,
            source=source,
            started_by=started_by,
            preflight=preflight,
            reason=deferral,
            chop_verbose=chop_verbose,
        )
    if script is None:
        error = RuntimeError(f"Job script not found: {script_name} (job: {chop.name})")
        finished_at = datetime.now(get_timezone())
        duration_ms = max(0, int((finished_at - started_at).total_seconds() * 1000))
        try:
            write_chop_run(
                ChopRunEntry(
                    run_id=run_id,
                    lumberjack_name=lumberjack_name,
                    chop_name=chop.name,
                    started_at=started_at.isoformat(),
                    finished_at=finished_at.isoformat(),
                    duration_ms=duration_ms,
                    status="missing_script",
                    error=str(error),
                    traceback=NO_PYTHON_TRACEBACK,
                    source=source,
                    started_by=started_by,
                )
            )
        except OSError:
            pass
        record_checkpoint_best_effort(
            lumberjack_name,
            chop.name,
            preflight,
            "action_failed",
        )
        return ChopRunOutcome(
            lumberjack_name=lumberjack_name,
            chop_name=chop.name,
            status="missing_script",
            run_id=run_id,
            error=error,
            traceback=NO_PYTHON_TRACEBACK,
        )

    try:
        env = resolve_chop_env(chop.env)
        env.update(chop_target_env(chop.target_key, chop.target))
    except Exception as exc:
        outcome = record_preflight_outcome(
            lumberjack_name=lumberjack_name,
            chop_name=chop.name,
            run_id=run_id,
            started_at=started_at,
            source=source,
            started_by=started_by,
            preflight=ChopPreflight(
                outcome="check_error",
                reason=f"could not resolve job environment: {exc}",
            ),
            chop_verbose=chop_verbose,
        )
        record_checkpoint_best_effort(
            lumberjack_name,
            chop.name,
            preflight,
            "action_failed",
            run_id=run_id,
        )
        return outcome
    env.update(
        build_chop_launch_env(
            lumberjack_name=lumberjack_name,
            chop_name=chop.name,
            prompt=None,
            run_id=run_id,
        )
    )
    if chop_verbose or axe_config.verbose_lumberjack_diagnostics:
        env["SASE_CHOP_VERBOSE"] = "1"
    add_job_env_aliases(env)

    start_entry = ChopRunEntry(
        run_id=run_id,
        lumberjack_name=lumberjack_name,
        chop_name=chop.name,
        started_at=started_at.isoformat(),
        finished_at=None,
        duration_ms=0,
        status="running",
        source=source,
        started_by=started_by,
    )
    try:
        start_chop_run(start_entry)
    except OSError:
        pass
    try:
        record_chop_checkpoint_event(
            lumberjack_name,
            chop.name,
            preflight,
            "action_accepted",
        )
    except Exception as exc:
        tb = capture_traceback()
        _finalize(
            lumberjack_name=lumberjack_name,
            chop_name=chop.name,
            run_id=run_id,
            started_at=started_at,
            status="check_error",
            error=exc,
            tb=tb,
            preflight=preflight,
            checkpoint_event="action_failed",
        )
        return ChopRunOutcome(
            lumberjack_name=lumberjack_name,
            chop_name=chop.name,
            status="check_error",
            run_id=run_id,
            error=exc,
            traceback=tb,
            dry_run=dry_run,
            chop_verbose=chop_verbose,
        )

    log_path = chop_run_log_path(lumberjack_name, chop.name, run_id)
    result_path = chop_run_result_path(lumberjack_name, chop.name, run_id)
    run_context_path = chop_run_context_path(lumberjack_name, chop.name, run_id)
    env["SASE_CHOP_RESULT_FILE"] = str(result_path)
    env["SASE_CHOP_SOURCE"] = source
    env["SASE_CHOP_DRY_RUN"] = "1" if dry_run else "0"
    env.update(bead_event_origin_env("host"))
    add_job_env_aliases(env)
    try:
        set_aside: list[str] | None = None
        if chop.standing is not None and not chop.runs.observe:
            from .standing_store import set_aside_items

            set_aside = set_aside_items(chop.target, chop.standing, chop.runs)
        context_file = prepare_chop_run_context(
            context_file,
            result_file=str(result_path),
            destination=str(run_context_path),
            source=source,
            dry_run=dry_run,
            target=chop.target,
            vars=chop.vars,
            set_aside=set_aside,
        )
    except Exception as e:
        tb = capture_traceback()
        _finalize(
            lumberjack_name=lumberjack_name,
            chop_name=chop.name,
            run_id=run_id,
            started_at=started_at,
            status="check_error",
            error=e,
            tb=tb,
            preflight=preflight,
        )
        return ChopRunOutcome(
            lumberjack_name=lumberjack_name,
            chop_name=chop.name,
            status="check_error",
            run_id=run_id,
            error=e,
            traceback=tb,
            dry_run=dry_run,
            chop_verbose=chop_verbose,
        )

    def _record_pid(pid: int) -> None:
        try:
            update_chop_run_pid(lumberjack_name, chop.name, run_id, pid)
        except OSError:
            pass

    try:
        result = stream_chop_script_fn(
            script,
            context_file,
            log_path=log_path,
            timeout=resolved_timeout,
            env=env,
            cwd=str(state_dir),
            on_pid=_record_pid,
        )
    except Exception as e:
        tb = capture_traceback()
        _finalize(
            lumberjack_name=lumberjack_name,
            chop_name=chop.name,
            run_id=run_id,
            started_at=started_at,
            status="failure",
            exit_code=None,
            error=e,
            tb=tb,
            preflight=preflight,
        )
        return ChopRunOutcome(
            lumberjack_name=lumberjack_name,
            chop_name=chop.name,
            status="failure",
            run_id=run_id,
            error=e,
            traceback=tb,
        )

    if result.timed_out:
        error = RuntimeError(f"timed out after {resolved_timeout}s")
        subprocess_diagnostic = capture_chop_subprocess_diagnostic(
            lumberjack_name=lumberjack_name,
            chop_name=chop.name,
            run_id=run_id,
            exit_code=result.returncode,
        )
        _finalize(
            lumberjack_name=lumberjack_name,
            chop_name=chop.name,
            run_id=run_id,
            started_at=started_at,
            status="timeout",
            exit_code=result.returncode,
            error=error,
            tb=NO_PYTHON_TRACEBACK,
            subprocess_diagnostic=subprocess_diagnostic,
            output_bytes=result.output_bytes,
            preflight=preflight,
        )
        return ChopRunOutcome(
            lumberjack_name=lumberjack_name,
            chop_name=chop.name,
            status="timeout",
            run_id=run_id,
            exit_code=result.returncode,
            output_bytes=result.output_bytes,
            error=error,
            traceback=NO_PYTHON_TRACEBACK,
            subprocess_diagnostic=subprocess_diagnostic,
            dry_run=dry_run,
            chop_verbose=chop_verbose,
        )

    return process_script_chop_result(
        lumberjack_name=lumberjack_name,
        chop=chop,
        run_id=run_id,
        started_at=started_at,
        result_path=result_path,
        result=result,
        dry_run=dry_run,
        chop_verbose=chop_verbose,
        preflight=preflight,
        wait_runners_default=wait_runners_default,
        source=source,
        launch_agent_from_cwd_fn=launch_agent_from_cwd_fn,
        launch_agents_from_cwd_fn=launch_agents_from_cwd_fn,
        pause_requested_fn=pause_requested_fn,
        code_swap_writer_holder_fn=code_swap_writer_holder_fn,
    )


def _record_swap_deferral(
    *,
    lumberjack_name: str,
    chop_name: str,
    run_id: str,
    started_at: datetime,
    source: ChopRunSource,
    started_by: str | None,
    preflight: ChopPreflight,
    reason: str,
    chop_verbose: bool,
) -> ChopRunOutcome:
    """Record a job that a code swap kept from starting as an inhibited retry."""
    finished_at = datetime.now(get_timezone())
    duration_ms = max(0, int((finished_at - started_at).total_seconds() * 1000))
    try:
        write_chop_run(
            ChopRunEntry(
                run_id=run_id,
                lumberjack_name=lumberjack_name,
                chop_name=chop_name,
                started_at=started_at.isoformat(),
                finished_at=finished_at.isoformat(),
                duration_ms=duration_ms,
                status="skipped",
                source=source,
                started_by=started_by,
                reason=reason,
            ),
            output=reason,
        )
    except OSError:
        pass
    record_checkpoint_best_effort(
        lumberjack_name, chop_name, preflight, "action_failed"
    )
    return ChopRunOutcome(
        lumberjack_name=lumberjack_name,
        chop_name=chop_name,
        status="skipped",
        run_id=run_id,
        reason=reason,
        advances_cadence=False,
        skip_reason="inhibited",
        chop_verbose=chop_verbose,
    )


def _recover_batches_before_guards(
    lumberjack_name: str,
    chop_name: str,
    *,
    launch_agent_from_cwd_fn: Callable[..., Any] | None,
    launch_agents_from_cwd_fn: Callable[..., Any] | None,
    pause_requested_fn: Callable[[], bool] | None,
    dry_run: bool,
) -> list[Any]:
    """Reconcile pending batches before lifecycle cleanup or new work.

    Manual encounters reuse the same entry point as routine ticks so an
    unfinished batch resumes under its original run ID instead of being
    inhibited by its own partial clan.
    """
    try:
        from .chop_batch_recovery import recover_pending_chop_batches
    except Exception as exc:
        from ._chop_batch_recovery_shared import ChopBatchRecoveryResult

        return [
            ChopBatchRecoveryResult(
                routine=lumberjack_name,
                job=chop_name,
                batch_id="*",
                kind="blocked",
                reason=f"cannot load chop batch recovery: {exc}",
            )
        ]
    try:
        return recover_pending_chop_batches(
            lumberjack_name,
            chop_name,
            launch_agents_from_cwd_fn=launch_agents_from_cwd_fn,
            launch_agent_from_cwd_fn=launch_agent_from_cwd_fn,
            pause_requested_fn=pause_requested_fn,
            dry_run=dry_run,
        )
    except Exception as exc:
        from ._chop_batch_recovery_shared import ChopBatchRecoveryResult

        return [
            ChopBatchRecoveryResult(
                routine=lumberjack_name,
                job=chop_name,
                batch_id="*",
                kind="blocked",
                reason=f"chop batch recovery failed: {exc}",
            )
        ]


_active_script_chop_run = active_script_chop_run
_run_script_chop_once = run_script_chop_once
