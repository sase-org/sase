#!/usr/bin/env python3
"""Background run agent runner for sase's TUI.

This script is launched by the TUI to run custom agents in the background.
It handles workspace cleanup and releases the workspace upon completion.

``main`` owns admission control -- dependency waits, code refresh, repeat-stop
detection, and runner-slot queueing -- and delegates the phases around it:
pre-wait bootstrap to ``axe.run_agent_runner_bootstrap``, post-admission
workspace preparation and execution to ``axe.run_agent_runner_launch``, the
core execution loop to ``axe.run_agent_exec``, and completion/shutdown to
``axe.run_agent_runner_finalize`` and ``axe.run_agent_runner_lifecycle``. The
run state they all share lives in ``axe.run_agent_runner_state``.
"""

import logging
import os
import signal
import sys
import time
import traceback
from collections.abc import Callable, MutableMapping
from datetime import UTC, datetime
from pathlib import Path

from sase.ace.hooks import format_duration
from sase.artifacts import convert_timestamp_to_artifacts_format, launch_artifacts_dir
from sase.axe.run_agent_exec_markers import write_done_marker_and_update_index
from sase.axe.run_agent_failing_turn import failing_turn_dir
from sase.axe.run_agent_phases import (
    record_run_started_at,
    wait_for_dependencies,
    wait_for_runner_slot,
)
from sase.axe.run_agent_repeat_stop import RepeatStopDecision, detect_repeat_stop
from sase.axe.run_agent_runtime import format_agent_run_runtime
from sase.axe.run_agent_runner_bootstrap import RunnerBootstrap, bootstrap_agent_run
from sase.axe.run_agent_runner_canceled import end_canceled_start
from sase.axe.run_agent_runner_cli import parse_runner_args
from sase.axe.run_agent_runner_errors import record_runner_error
from sase.axe.run_agent_runner_finalize import (
    record_completion_metrics,
    send_completion_notification,
    write_error_done_marker,
)
from sase.axe.run_agent_runner_launch import launch_agent_run
from sase.axe.run_agent_runner_lifecycle import (
    RunnerShutdownDeps,
    auto_dismiss_completed_agent,
    finalize_runner_shutdown,
)
from sase.axe.run_agent_runner_repeat import finalize_repeat_stop
from sase.axe.run_agent_runner_return import take_up_return
from sase.axe.run_agent_runner_refresh import (
    RUNNER_CODE_REFRESHED_ENV,
    refresh_runner_code_after_wait,
    runner_code_identity,
)
from sase.axe.run_agent_runner_setup import (
    bump_spawn_telemetry,
    expand_deferred_launch_macros,
)
from sase.axe.run_agent_runner_lean_wait import (
    consume_lean_wait_result,
    try_handoff_to_lean_waiter,
)
from sase.axe.run_agent_runner_signals import (
    is_user_kill_exit,
    release_workspace_claim,
    system_exit_code,
)
from sase.axe.run_agent_runner_scratch import cleanup_launch_scratch
from sase.axe.run_agent_runner_state import RunnerRunState
from sase.axe.run_agent_wait_progress import (
    has_unfinished_wait,
    resolved_wait_until,
    save_lean_wait_release,
)
from sase.axe.runner_artifacts import all_steps_hidden
from sase.axe.runner_kill_provenance import (
    record_kill_provenance,
    snapshot_oom_baseline,
)
from sase.axe import runner_failure_facts as _runner_failure_facts_module  # noqa: F401 - boot-imported so the failure path never imports it lazily
from sase.axe import runner_lifecycle_phase as _runner_lifecycle_phase_module  # noqa: F401 - boot-imported beside _STARTUP_CODE_IDENTITY
from sase.axe import runner_auto_restart_doorbell as _runner_doorbell_module  # noqa: F401 - boot-imported so the failure path never imports it lazily
from sase.axe.runner_auto_restart_doorbell import recovery_requests_silence
from sase.axe.runner_cut_off import RunCutOff
from sase.axe.runner_lifecycle_phase import boot_code_identity
from sase.axe.runner_reporting import write_error_report
from sase.axe.runner_signals import (
    install_sigterm_handler,
    killed_at,
    mark_killed,
    was_killed,
)
from sase.agent.cut_off import stop_was_requested, turn_has_outcome
from sase.agent.launch_swap_retry import (
    arm_code_swap_retry,
    defer_launch_for_code_swap,
)
from sase.axe.source_skew import snapshot_source_revision
from sase.core.agent_artifact_index_lifecycle import (
    update_agent_artifact_index_for_marker_mutation,
)
from sase.core.agent_output_variables import set_agent_output_variables
from sase.core.index_lookup_patience import (
    LookupPatience,
    LookupRetryEvent,
    process_lookup_patience,
    set_process_lookup_patience,
)
from sase.core.runner_slots import HOLD_ARMER_WAIT_PRIORITY
from sase.agent.launch_submission import LEGACY_NO_SUBMISSION_STAMP
from sase.env_contracts import (
    SASE_HOST_PATH_SNAPSHOT_ENV,
    SASE_LAUNCH_SUBMITTED_AT_ENV,
)
from sase.macro._directive_time import scoped_resolved_wait_until
from sase.telemetry.metrics import AGENT_KILLS
from sase.bead.claims import read_bead_claim_marker

RUNNER_LOOKUP_PATIENCE_BUDGET_SECONDS = 60.0
_LOOKUP_RETRY_LOG_INTERVAL_SECONDS = 10.0

snapshot_oom_baseline()

# Editable sase installs can fast-forward while a detached runner spends hours
# waiting. Capture the imported code's checkout identity before that wait starts.
_STARTUP_CODE_IDENTITY = runner_code_identity()

# A `sase dev update` can also swap the source out from under a runner that is
# already past its wait, where re-exec is no longer an option. Record the boot
# revision so a later deferred-import failure can name the swap that caused it.
snapshot_source_revision()

# Boot code identity for update-skew witnesses: the snapshot of the code this
# process image imported (host, core, and editable plugins). A refresh
# re-exec is a new image, so it captures a new identity of its own.
_BOOT_CODE_IDENTITY, _BOOTED_AT, _BOOT_CODE_IDENTITY_MS = boot_code_identity(
    startup_commit=_STARTUP_CODE_IDENTITY
)


def _stamp_host_path_snapshot(
    env: MutableMapping[str, str] | None = None,
) -> None:
    """Record the runner's effective PATH for agent launches it later starts."""
    target = os.environ if env is None else env
    target[SASE_HOST_PATH_SNAPSHOT_ENV] = target.get("PATH", "")


def _build_run_state(argv: list[str]) -> RunnerRunState:
    """Derive the run's launch and artifact identity from argv.

    Parsing is the only operation that intentionally precedes error recording:
    malformed argv may not contain enough launch identity to locate artifacts.
    For valid argv, the artifact identity is derived up front so even a failure
    while creating/seeding the directory has a best-effort ``done.json``
    destination.
    """
    args = parse_runner_args(argv)
    project_name = (
        "home"
        if args.is_home_mode
        else os.path.basename(os.path.dirname(args.project_file))
    )
    return RunnerRunState(
        cl_name=args.cl_name,
        project_file=args.project_file,
        prompt_file=args.prompt_file,
        output_path=args.output_path,
        workflow_name=args.workflow_name,
        timestamp=args.timestamp,
        update_target=args.update_target,
        is_home_mode=args.is_home_mode,
        workspace_dir=args.workspace_dir,
        workspace_num=args.workspace_num,
        project_name=project_name,
        artifacts_timestamp=convert_timestamp_to_artifacts_format(args.timestamp),
        artifacts_dir=launch_artifacts_dir(project_name, args.timestamp),
        launch_submitted_at=(
            os.environ.get(SASE_LAUNCH_SUBMITTED_AT_ENV)
            if os.environ.get(SASE_LAUNCH_SUBMITTED_AT_ENV)
            != LEGACY_NO_SUBMISSION_STAMP
            else None
        ),
    )


def _wait_for_dependencies_phase(
    state: RunnerRunState,
    bootstrap: RunnerBootstrap,
) -> bool:
    """Block on this run's declared dependencies; return whether it blocked."""
    if (
        not bootstrap.has_dependency_wait
        and state.lean_wait_result is None
        and not has_unfinished_wait(state.artifacts_dir, state.timestamp)
    ):
        return False
    info = bootstrap.info
    result = state.lean_wait_result
    if result is not None and result.get("outcome") != "released":
        raise ValueError("a killed lean-wait result cannot enter the wait barrier")

    def handoff(mode: str, deadline_epoch: float | None, blocked_since: float) -> bool:
        return try_handoff_to_lean_waiter(
            mode,
            deadline_epoch,
            blocked_since,
            artifacts_dir=state.artifacts_dir,
            artifacts_timestamp=state.artifacts_timestamp,
            project_name=state.project_name,
            prompt_file=state.prompt_file,
            submitted_prompt=state.submitted_prompt,
            agent_name=state.agent_name,
            local_macros=info.local_macros,
            wait_beads=info.wait_beads,
        )

    blocked = wait_for_dependencies(
        info.wait_names,
        state.artifacts_dir,
        state.cl_name,
        state.timestamp,
        bootstrap.agent_meta,
        project_name=state.project_name,
        wait_identity_deps=info.wait_identity_deps,
        wait_fork_sources=info.wait_fork_sources,
        wait_beads=info.wait_beads,
        wait_hoods=info.wait_hoods,
        duration=info.wait_duration,
        wait_until=info.wait_until,
        wait_for_epics_of=getattr(info, "wait_for_epics_of", None),
        lean_wait_handoff=handoff,
        lean_wait_result=result,
    )
    state.lean_wait_result = None
    return blocked


def _restore_killed_lean_wait_state(
    state: RunnerRunState,
    result: dict[str, object],
) -> None:
    """Restore durable runner identity and clean up after a requested kill.

    A waiter that was cut off keeps its wait, its release and its claim.
    """
    from sase.axe.agent_meta import read_live_agent_meta
    from sase.legacy_xprompt_names import SUBMITTED_PROMPT_FILENAME

    meta = read_live_agent_meta(state.artifacts_dir)
    state.agent_name = _optional_meta_string(meta, "name")
    state.agent_model = _optional_meta_string(meta, "model")
    state.agent_llm_provider = _optional_meta_string(meta, "llm_provider")
    state.agent_vcs_provider = _optional_meta_string(meta, "vcs_provider")
    state.agent_hidden = meta.get("hidden") is True
    state.held_bead_claim = read_bead_claim_marker(state.artifacts_dir)
    try:
        prompt = (Path(state.artifacts_dir) / SUBMITTED_PROMPT_FILENAME).read_text(
            encoding="utf-8"
        )
    except OSError:
        prompt = ""
    state.prompt = prompt
    state.submitted_prompt = prompt

    killed_at_value = result.get("killed_at")
    mark_killed(
        at=(
            float(killed_at_value)
            if isinstance(killed_at_value, (int, float))
            and not isinstance(killed_at_value, bool)
            else None
        )
    )
    os.environ.pop(RUNNER_CODE_REFRESHED_ENV, None)
    print("Lean waiter returned to runner (outcome=killed)", flush=True)
    if not stop_was_requested(state.artifacts_dir):
        return

    markers_changed = False
    for filename in ("waiting.json", "ready.json"):
        try:
            os.unlink(Path(state.artifacts_dir) / filename)
            markers_changed = True
        except OSError:
            pass
    if markers_changed:
        try:
            update_agent_artifact_index_for_marker_mutation(state.artifacts_dir)
        except Exception as exc:
            print(
                "Warning: Failed to refresh the artifact index after lean-wait "
                f"kill cleanup: {exc}",
                file=sys.stderr,
            )

    try:
        release_workspace_claim(
            state.project_file,
            state.workspace_num,
            workflow_name=state.workflow_name,
            cl_name=state.cl_name,
            is_home_mode=state.is_home_mode,
            workspace_dir=state.workspace_dir,
            artifacts_dir=state.artifacts_dir,
        )
    except Exception as exc:
        print(
            f"Warning: Failed to release the workspace claim after lean-wait kill: {exc}",
            file=sys.stderr,
        )


def _optional_meta_string(meta: dict[str, object], key: str) -> str | None:
    """Read a non-empty string from durable agent metadata."""
    value = meta.get(key)
    return value if isinstance(value, str) and value else None


def _finalize_repeat_stop_slot(
    state: RunnerRunState,
    decision: RepeatStopDecision,
) -> None:
    """Close this repeat slot as a successful skipped STOP slot."""
    finalize_repeat_stop(
        decision=decision,
        artifacts_dir=state.artifacts_dir,
        cl_name=state.cl_name,
        project_file=state.project_file,
        timestamp=state.timestamp,
        artifacts_timestamp=state.artifacts_timestamp,
        workspace_num=state.workspace_num,
        workspace_dir=state.workspace_dir,
        output_path=state.output_path,
        agent_name=state.agent_name,
        agent_model=state.agent_model,
        agent_llm_provider=state.agent_llm_provider,
        agent_vcs_provider=state.agent_vcs_provider,
        agent_hidden=state.agent_hidden,
        set_output_variables=set_agent_output_variables,
        write_done_marker=write_done_marker_and_update_index,
    )
    state.current_artifacts_dir = state.artifacts_dir
    state.success = True
    state.exec_outcome = "completed"
    state.suppress_completion_notification = True


def _bump_spawn_telemetry(state: RunnerRunState) -> None:
    """Count this run as an active spawn once it has been admitted."""
    bump_spawn_telemetry(
        agent_llm_provider=state.agent_llm_provider,
        project_name=state.project_name,
        is_home_mode=state.is_home_mode,
        workflow_name=state.workflow_name,
        timestamp=state.timestamp,
    )


def _admit_and_launch(state: RunnerRunState, bootstrap: RunnerBootstrap) -> None:
    """Claim a runner slot for this run and hand off to the launch phase."""
    if end_canceled_start(state, bootstrap):
        return
    # Fork resolution reads mutable parent transcripts. Keep it behind
    # dependency admission, but run it before runner-slot admission or any real
    # workspace claim/preparation.
    state.authored_local_request = state.prompt
    state.launch_continuation_segments.clear()
    state.prompt = expand_deferred_launch_macros(
        state.prompt,
        state.artifacts_dir,
        extra_macros=bootstrap.info.local_macros or None,
        continuation_segments=state.launch_continuation_segments,
    )

    hold = getattr(bootstrap.info, "hold", None)
    slot_wait_started_at = time.time()
    state.run_started_at = wait_for_runner_slot(
        state.artifacts_dir,
        state.cl_name,
        state.timestamp,
        bootstrap.agent_meta,
        wait_runners=bootstrap.info.wait_runners,
        queue_capacity_multiplier=bootstrap.info.queue_capacity_multiplier,
        wait_priority=bootstrap.info.wait_priority,
        wait_priority_implied=(
            HOLD_ARMER_WAIT_PRIORITY
            if hold is not None and bootstrap.info.wait_priority is None
            else None
        ),
        queue_weight=bootstrap.info.queue_weight,
        queue_weight_explicit=bootstrap.info.queue_weight_explicit,
        claim=lambda: record_run_started_at(
            state.artifacts_dir,
            bootstrap.agent_meta,
            slot_wait_started_at=slot_wait_started_at,
        ),
    )

    # The queue can hold a run for hours, so ask again now that it is over.
    if end_canceled_start(state, bootstrap):
        return
    state.active_agent_started = True
    _bump_spawn_telemetry(state)
    launch_agent_run(state, bootstrap)


def _run_agent(state: RunnerRunState) -> None:
    """Bootstrap, wait for admission, then either stop or launch the agent."""
    with scoped_resolved_wait_until(resolved_wait_until(state.artifacts_dir)):
        bootstrap = bootstrap_agent_run(state)
    if state.is_return and stop_was_requested(state.artifacts_dir):
        # The turn did not name this process yet, so the stop could not reach it.
        raise SystemExit(128 + signal.SIGTERM)
    # The launch reads the prompt once more, after the time it waits for.
    with scoped_resolved_wait_until(bootstrap.info.wait_until):
        _run_bootstrapped_agent(state, bootstrap)


def _run_bootstrapped_agent(state: RunnerRunState, bootstrap: RunnerBootstrap) -> None:
    """Wait for admission, then either stop or launch the agent."""
    blocking_wait_occurred = _wait_for_dependencies_phase(state, bootstrap)

    # Re-exec before repeat-stop detection, runner-slot claiming, or any
    # workspace mutation. The refreshed main pass intentionally resolves
    # macros again so post-wait work uses the current definitions.
    refresh_runner_code_after_wait(
        _STARTUP_CODE_IDENTITY,
        blocking_wait_occurred=blocking_wait_occurred,
        killed=was_killed(),
        prompt_file=state.prompt_file,
        submitted_prompt=state.submitted_prompt,
        agent_name=state.agent_name,
        artifacts_dir=state.artifacts_dir,
        local_macros=bootstrap.info.local_macros,
        is_killed=was_killed,
    )
    if was_killed():
        raise SystemExit(128 + signal.SIGTERM)

    repeat_stop: RepeatStopDecision | None = None
    if bootstrap.has_dependency_wait:
        repeat_stop = detect_repeat_stop()

    if repeat_stop is not None:
        state.active_agent_started = True
        _bump_spawn_telemetry(state)
        _finalize_repeat_stop_slot(state, repeat_stop)
    else:
        _admit_and_launch(state, bootstrap)


def _record_completion(state: RunnerRunState) -> None:
    """Record duration/runtime metrics and print the run's closing summary."""
    completion_time = datetime.now(UTC)
    end_time = completion_time.timestamp()
    state.duration = format_duration(int(end_time - state.start_time))

    record_completion_metrics(
        success=state.success,
        duration_seconds=end_time - state.start_time,
        agent_llm_provider=state.agent_llm_provider,
        agent_model=state.agent_model,
        workflow_name=state.workflow_name,
        project_name=state.project_name,
        cl_name=state.cl_name,
        workspace_num=state.workspace_num,
        artifacts_dir=state.artifacts_dir,
        current_artifacts_dir=state.current_artifacts_dir,
        prompt=state.prompt,
        active_agent_started=state.active_agent_started,
        completion_time=completion_time,
    )
    state.runtime = format_agent_run_runtime(
        launch_timestamp_suffix=state.artifacts_timestamp,
        run_started_at=state.run_started_at,
        completion_time=completion_time,
    )

    print()
    print(f"Agent completed with status: {'SUCCESS' if state.success else 'FAILED'}")
    print(f"Duration: {state.duration}")


def _silence_notification_for_pending_recovery(state: RunnerRunState) -> None:
    """Silence the failure notification when a recovery is pending.

    The failure path already dropped the doorbell before this runs; the
    scheduler job and the episode row own the user-visible story, so the
    raw failure notification stays silent. Best effort: a missing or
    unreadable marker keeps the loud default.
    """
    try:
        done_path = os.path.join(state.current_artifacts_dir, "done.json")
        if recovery_requests_silence(done_path):
            state.force_silent_notification = True
    except Exception:
        pass


def _defer_start_across_code_swap() -> None:
    """Restart this runner fresh when it starts while a code swap is live.

    Its module imports may already be torn. This runs before the runner reads
    its prompt, claims anything, or writes a marker, so re-exec'ing the same
    argv once the writer finishes is a clean restart, not a duplicate launch.
    A swap that lands later is the auto-restart healer's job.
    """
    arm_code_swap_retry()
    defer_launch_for_code_swap([sys.executable, *sys.argv])


def _runner_lookup_retry_logger(
    *, monotonic: Callable[[], float] = time.monotonic
) -> Callable[[LookupRetryEvent], None]:
    """Build a rate-limited stderr reporter for runner lookup retries."""
    last_progress_log_at: float | None = None

    def report(event: LookupRetryEvent) -> None:
        nonlocal last_progress_log_at
        if event.recovered:
            line = f"Lookup {event.lookup} recovered after {event.seconds_waited:.1f}s"
        elif event.gave_up:
            line = (
                f"Lookup {event.lookup} still busy after "
                f"{event.seconds_waited:.1f}s; giving up"
            )
        else:
            now = monotonic()
            if event.attempt != 1 and (
                last_progress_log_at is not None
                and now - last_progress_log_at < _LOOKUP_RETRY_LOG_INTERVAL_SECONDS
            ):
                return
            line = (
                f"Lookup {event.lookup} busy; attempt {event.attempt}, "
                f"waited {event.seconds_waited:.1f}s, retrying in "
                f"{event.next_delay_seconds:.2f}s"
            )
            if event.last_diagnostic:
                detail = " ".join(event.last_diagnostic.split())[:160]
                line += f" ({detail})"
            last_progress_log_at = now
        print(line, file=sys.stderr, flush=True)

    return report


def main() -> None:
    """Run agent workflow and release workspace on completion."""
    _defer_start_across_code_swap()
    is_return = take_up_return(sys.argv)
    # Entry-owned: an import-time install replaces SIGTERM in every importer.
    install_sigterm_handler("agent", soft=True)
    pthread_sigmask = getattr(signal, "pthread_sigmask", None)
    if callable(pthread_sigmask):
        pthread_sigmask(signal.SIG_UNBLOCK, {signal.SIGTERM})
    _stamp_host_path_snapshot()
    # The runner's stdout shares one output file with stderr. Line-buffer
    # stdout from the start so the file interleaves both streams in order
    # instead of flushing all of stdout at exit.
    reconfigure = getattr(sys.stdout, "reconfigure", None)
    if callable(reconfigure):
        try:
            reconfigure(line_buffering=True)
        except (ValueError, OSError):
            pass
    from sase.feature_flags import install_process_feature_flags

    install_process_feature_flags()
    runner_lookup_patience = LookupPatience(
        budget_seconds=RUNNER_LOOKUP_PATIENCE_BUDGET_SECONDS,
        on_retry=_runner_lookup_retry_logger(),
    )
    set_process_lookup_patience(runner_lookup_patience)
    state = _build_run_state(sys.argv)
    state.is_return = is_return
    try:
        from sase.agent.auto_restart.gate import auto_restart_automatic_enabled

        state.auto_restart_enabled = bool(auto_restart_automatic_enabled())
    except Exception:
        state.auto_restart_enabled = False

    try:
        try:
            lean_wait_result = consume_lean_wait_result(state.artifacts_dir)
            if lean_wait_result is not None:
                if lean_wait_result.get("outcome") == "killed" or was_killed():
                    _restore_killed_lean_wait_state(state, lean_wait_result)
                    raise SystemExit(128 + signal.SIGTERM)
                state.lean_wait_result = lean_wait_result
                save_lean_wait_release(
                    state.artifacts_dir, state.timestamp, lean_wait_result
                )
            with process_lookup_patience(runner_lookup_patience):
                _run_agent(state)
        except Exception as e:
            state.current_artifacts_dir = (
                failing_turn_dir(e) or state.current_artifacts_dir
            )
            artifacts_dir = state.current_artifacts_dir or state.artifacts_dir
            if was_killed() and (
                stop_was_requested(artifacts_dir, state.artifacts_dir)
                or not turn_has_outcome(artifacts_dir)
            ):
                state.success = False
                print(
                    "Runner raised an exception while handling a kill; "
                    "treating it as a kill",
                    file=sys.stderr,
                )
                traceback.print_exception(e, file=sys.stderr)
                _record_kill(state)
                raise SystemExit(128 + signal.SIGTERM) from e

            state.success = False
            state.error_summary, state.error_traceback_str = record_runner_error(
                e,
                context=state.error_context(),
                write_error_done_marker=write_error_done_marker,
                agent_kills=AGENT_KILLS,
                message_prefix="Error running agent",
                auto_restart_enabled=state.auto_restart_enabled,
                killed=was_killed(),
            )
            _silence_notification_for_pending_recovery(state)
        except SystemExit as e:
            if is_user_kill_exit(e):
                if isinstance(e, RunCutOff):
                    state.current_artifacts_dir = e.turn_dir
                _record_kill(state)
                raise

            state.success = False
            state.error_summary, state.error_traceback_str = record_runner_error(
                e,
                context=state.error_context(),
                write_error_done_marker=write_error_done_marker,
                agent_kills=AGENT_KILLS,
                message_prefix="Agent exited before completion",
                error_summary=f"{type(e).__qualname__}: {system_exit_code(e)}",
                auto_restart_enabled=state.auto_restart_enabled,
                killed=was_killed(),
            )
            _silence_notification_for_pending_recovery(state)

        _record_completion(state)

    finally:
        # Sweep first: workspace release in finalize_runner_shutdown and
        # scratch cleanup both see a scope without leftovers.
        try:
            from sase.agent.scope_sweep import sweep_own_agent_scope

            sweep_own_agent_scope(context="exit")
        except Exception:  # noqa: BLE001 - the sweep must never break shutdown.
            logging.getLogger(__name__).exception(
                "Agent scope sweep before shutdown failed"
            )
        try:
            finalize_runner_shutdown(
                context=state.shutdown_context(),
                state=state.shutdown_state(),
                deps=RunnerShutdownDeps(
                    update_artifact_index=update_agent_artifact_index_for_marker_mutation,
                    was_killed=was_killed,
                    all_steps_hidden=all_steps_hidden,
                    write_error_report=write_error_report,
                    write_error_done_marker=write_error_done_marker,
                    send_completion_notification=send_completion_notification,
                    auto_dismiss_completed_agent=auto_dismiss_completed_agent,
                ),
            )
        finally:
            cleanup_launch_scratch(
                exec_outcome=state.exec_outcome,
                artifacts_dir=state.current_artifacts_dir or state.artifacts_dir,
            )

    sys.exit(0 if state.success else 1)


def _record_kill(state: RunnerRunState) -> None:
    """Record the outcome and provenance of a kill before leaving the runner."""
    artifacts_dir = state.current_artifacts_dir or state.artifacts_dir
    from sase.agent._user_kill_intent import has_hijack_intent

    state.exec_outcome = "hijacked" if has_hijack_intent(artifacts_dir) else "killed"
    state.suppress_completion_notification = True
    state.kill_evidence = record_kill_provenance(
        artifacts_dir,
        None,
        kill_time=killed_at(),
    ).evidence


if __name__ == "__main__":
    main()
