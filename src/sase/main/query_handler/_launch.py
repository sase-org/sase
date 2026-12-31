"""Launch ``sase run`` prompts as detached background agents.

This module owns the launch flow. Its helpers live in the sibling
``_launch_*`` modules: history provenance, the direct typed path, the
``%hold`` confirmation, failed-result reporting, and VCS macro MRU recording.
"""

import gc
import json
import os
import sys
from collections.abc import Callable, Iterator
from contextlib import ExitStack, contextmanager

from sase.agent.launch_project_scope import launch_notices, launch_project_scope
from sase.agent.launch_swap_retry import (
    defer_launch_for_code_swap,
    reexec_after_code_swap,
    retry_launch_after_code_swap,
    sase_cli_argv,
)
from sase.agent.launch_timing import LaunchTimingRecorder, active_launch_stage
from sase.agent.launcher import launch_agents_from_cwd
from sase.agent.start_refusal import StartRefusedError
from sase.core.code_swap_epoch import code_swap_lock_handed_off, code_swap_since_boot

from ._launch_direct_typed import dispatch_direct_typed_launch_if_active
from ._launch_history import (
    MONITOR_ID_ENV,
    TOOL_RUN_ID_ENV,
    expand_history_text_best_effort,
    payload_history_text,
    sase_run_history_origin,
)
from ._launch_hold_confirm import confirm_hold_arm
from ._launch_results import emit_failed_launch_result
from ._launch_vcs_mru import record_launched_vcs_macro_usage

__all__ = [
    "MONITOR_ID_ENV",
    "TOOL_RUN_ID_ENV",
    "launch_query",
]


def launch_query(query: str) -> None:
    """Launch *query* as detached background agent process(es).

    Replicates the TUI ``@`` keybinding behaviour without TUI dependencies.
    The spawned agent appears in the TUI Agents tab.

    For multi-prompt queries (containing ``---`` separators), all segments
    are launched sequentially before this function returns.

    A launch that starts during a code swap, or that already outlived one,
    waits for the swap and reruns in a fresh process before it records or
    reserves anything. A launch that then fails with swap-skew fallout
    retries once the same way (see :mod:`sase.agent.launch_swap_retry`).

    A host-owned launch that the guarded-exec bootstrap handed its code-swap
    lock keeps that lock until the launch ends, and never passes it on to the
    agents it spawns.
    """
    if code_swap_lock_handed_off():
        _launch_query_with_handed_off_lock(query)
        return
    defer_launch_for_code_swap(sase_cli_argv())
    _launch_query(query, release_swap_lock=lambda: None)


def _launch_query_with_handed_off_lock(query: str) -> None:
    """Launch *query* under the lock the guarded-exec bootstrap handed over.

    Adopting the lock consumes the handoff marker and restores close-on-exec,
    so it must happen before any agent is spawned: a detached runner that
    inherits the descriptor blocks every code swap until it exits.
    """
    from sase.dev_update.code_swap_lock import code_swap_reader_lock
    from sase.ops.names import RUN_LAUNCH

    with ExitStack() as held:
        # The fixed command keeps the prompt out of the holder record.
        lock = held.enter_context(
            code_swap_reader_lock(op=RUN_LAUNCH, command=("sase", "run"))
        )
        if lock.acquired and not code_swap_since_boot():
            _launch_query(query, release_swap_lock=held.close)
            return
    # The lock is released before waiting, so the retry never blocks the swap.
    if lock.acquired:
        reason = "a code swap completed after this command started"
        advice = "Re-run this command."
    else:
        reason = "a code swap is in progress"
        if lock.blocked_by:
            reason = f"{reason}: {lock.blocked_by}"
        advice = "Re-run this command once the swap finishes."
    reexec_after_code_swap(sase_cli_argv(), reason=reason)
    emit_failed_launch_result(f"{reason}. No agent was started. {advice}")
    sys.exit(1)


@contextmanager
def _collector_paused() -> Iterator[None]:
    """Keep the garbage collector off for one launch.

    This process ends with the launch. It reads registries and archives of
    several hundred thousand objects that are all still in use, and the
    collector would walk them again and again for nearly half of the time.
    """
    was_enabled = gc.isenabled()
    gc.disable()
    try:
        yield
    finally:
        if was_enabled:
            gc.enable()


@launch_project_scope()
def _launch_query(query: str, *, release_swap_lock: Callable[[], None]) -> None:
    """Launch *query* and record how long each stage took."""
    with (
        _collector_paused(),
        LaunchTimingRecorder("run_launch", durable=True) as timer,
    ):
        try:
            _run_launch(query, release_swap_lock=release_swap_lock)
        except SystemExit as exc:
            # Every path ends in ``sys.exit``, a successful launch included.
            timer.finish(outcome="error" if exc.code else "ok")
            raise


def _run_launch(query: str, *, release_swap_lock: Callable[[], None]) -> None:
    """Launch *query*; the caller already ruled out an overlapping code swap.

    *release_swap_lock* drops the caller's code-swap lock, if it holds one. It
    runs before a failed launch may wait for a swap, because waiting for a
    writer while holding the lock that writer needs would deadlock.
    """
    from sase.ops.cli import load_request
    from sase.ops.names import RUN_LAUNCH

    request = load_request(RUN_LAUNCH)
    payload = dict(request.payload)
    if isinstance(payload.get("prompt"), str) and payload["prompt"]:
        query = payload["prompt"]
    allow_force_reuse = bool(payload.get("allow_force_reuse"))
    # The payload origin is downgrade-only; the payload text is the
    # submitter's canonical text when it rewrote the prompt before `sase run`.
    resolved_origin = sase_run_history_origin(payload)
    history_text = payload_history_text(payload)
    from sase.agent.prompt_inputs import missing_required_input_names

    missing_inputs = missing_required_input_names(query)
    if missing_inputs:
        from sase.output import print_status
        from sase.ops.commands.run import emit_run_launch_result

        names = ", ".join(missing_inputs)
        message = (
            f"Prompt declares required input(s) without defaults: {names}. "
            "Interactive input collection is only available in `sase tui`; "
            "add a default to each input or launch from the TUI."
        )
        print_status(message, "error")
        emit_run_launch_result(success=False, message=message)
        sys.exit(1)

    from sase.output import print_status
    from sase.macro.unresolved import (
        format_unresolved_reference_warning,
        format_unresolved_references_toast,
        scan_query_for_unresolved_references,
    )

    unresolved_names = scan_query_for_unresolved_references(query)
    for name in unresolved_names:
        print_status(format_unresolved_reference_warning(name), "warning")

    if not confirm_hold_arm(query):
        message = "Hold not armed; launch cancelled."
        emit_failed_launch_result(message)
        sys.exit(1)

    from sase.agent.launch_request import (
        LaunchRequestError,
        StagedLaunchRequestCreationResult,
        create_launch_approval_request_from_prompt,
        maybe_handoff_launch_approval_from_agent,
        running_agent_context_requires_launch_approval,
    )

    if running_agent_context_requires_launch_approval():
        try:
            approval_request = create_launch_approval_request_from_prompt(
                query,
                reason="Running agent requested a detached launch.",
                source_surface="agent_skill",
                command="sase run",
            )
        except LaunchRequestError as exc:
            print(f"Error: {exc}", file=sys.stderr)
            sys.exit(1)
        if isinstance(approval_request, StagedLaunchRequestCreationResult):
            from sase.gate_turn.entry import emit_staged_descriptor

            emit_staged_descriptor(
                kind=approval_request.kind,
                request_id=approval_request.request_id,
                staged_id=approval_request.staged_id,
                workspace_mode=approval_request.workspace_mode,
            )
        else:
            print(json.dumps(approval_request.to_dict(), sort_keys=True))
            sys.stdout.flush()
            maybe_handoff_launch_approval_from_agent(approval_request)
        sys.exit(0)

    from sase.dispatch.launch import (
        RemoteDispatchLaunchError,
        maybe_dispatch_launch,
    )

    try:
        dispatch_result = maybe_dispatch_launch(
            query,
            payload=payload,
            unresolved_names=tuple(unresolved_names),
        )
    except RemoteDispatchLaunchError as exc:
        from sase.history.prompt import record_failed_launch_prompt

        # The forwarded prompt is recorded verbatim: remote dispatch sends it
        # before project-tag expansion, which happens on the target machine.
        record_failed_launch_prompt(
            history_text if history_text is not None else query,
            origin=resolved_origin,
        )
        emit_failed_launch_result(str(exc))
        sys.exit(1)
    if dispatch_result is not None:
        from sase.history.prompt import add_or_update_prompt
        from sase.ops.commands.run import emit_run_launch_result

        add_or_update_prompt(
            history_text if history_text is not None else query,
            allow_short=True,
            origin=resolved_origin,
        )
        print(dispatch_result.message)
        emit_run_launch_result(
            success=True,
            message=dispatch_result.message,
            payload=dispatch_result.payload,
        )
        sys.exit(0)

    # The provenance surface rides into each child's agent_meta.json
    # alongside the origin: ACE prompt-bar launches arrive with
    # allow_force_reuse, plain human shells do not.
    provenance_surface = str(payload.get("source_surface") or "") or (
        "ace" if allow_force_reuse else "cli"
    )
    # Project tags resolve against this machine's projects: remote-dispatch
    # already returned above with the prompt forwarded verbatim, so validate
    # and expand here, before force-reuse, typed dispatch, MRU, and spawn.
    if "+" in query or "#" in query:
        from sase.agent.launch_configured import remember_launch_targets
        from sase.history.prompt import record_failed_launch_prompt
        from sase.ops.commands.run import emit_run_launch_result
        from sase.project_tags import (
            ProjectTagError,
            expand_project_tags,
            validate_project_tags_for_launch,
        )

        try:
            remember_launch_targets(query)
            if "+" in query:
                validate_project_tags_for_launch(query)
                try:
                    query = expand_project_tags(query)
                except ProjectTagError:
                    raise
                except Exception:  # noqa: BLE001 - tags stay literal when catalog is cold.
                    pass
        except ProjectTagError as exc:
            message = str(exc)
            record_failed_launch_prompt(
                history_text if history_text is not None else query,
                origin=resolved_origin,
            )
            print(f"Error: {message}", file=sys.stderr)
            emit_run_launch_result(success=False, message=message)
            sys.exit(1)

    # The payload text gets the same project-tag expansion the query gets;
    # best-effort, so a cold catalog keeps the literal text.
    if history_text is not None:
        history_text = expand_history_text_best_effort(history_text)

    # The launcher sees the force-reuse rewritten prompt below; history keeps
    # what the human submitted (after project-tag expansion).
    history_query = query
    segment_extra_env: list[dict[str, str] | None] | None = None
    force_reuse_applied = False
    if allow_force_reuse:
        from sase.agent.force_reuse_launch import (
            apply_force_reuse_launch,
            plan_force_reuse_launch,
        )
        from sase.history.prompt import record_failed_launch_prompt
        from sase.ops.commands.run import emit_run_launch_result

        try:
            with active_launch_stage("force_reuse_plan"):
                force_reuse_plan = plan_force_reuse_launch(query)
        except Exception as exc:
            message = str(exc)
            record_failed_launch_prompt(
                history_text if history_text is not None else query,
                origin=resolved_origin,
            )
            print(f"Error: {message}", file=sys.stderr)
            emit_run_launch_result(success=False, message=message)
            sys.exit(1)
        if force_reuse_plan is not None:
            from sase.agent.relaunch_bead import with_relaunched_launch_beads

            segment_extra_env = with_relaunched_launch_beads(
                query, force_reuse_plan.segment_envs
            )
            try:
                with active_launch_stage("wipe"):
                    apply_force_reuse_launch(force_reuse_plan)
            except Exception as exc:
                message = f"Agent name reuse failed: {exc}"
                record_failed_launch_prompt(
                    history_text if history_text is not None else query,
                    origin=resolved_origin,
                )
                print(f"Error: {message}", file=sys.stderr)
                emit_run_launch_result(success=False, message=message)
                sys.exit(1)
            query = force_reuse_plan.rewritten_prompt
            force_reuse_applied = True

    if "%if" in query or "%proc" in query:
        with active_launch_stage("typed_launch"):
            dispatch_direct_typed_launch_if_active(
                query,
                payload=payload,
                allow_force_reuse=allow_force_reuse,
                unresolved_names=tuple(unresolved_names),
                history_query=(
                    history_text if history_text is not None else history_query
                ),
                history_origin=resolved_origin,
                provenance_surface=provenance_surface,
            )

    launch_units = None
    if not force_reuse_applied and payload.get("launch_units") is not None:
        from sase.agent.launch_guard import (
            LaunchUnitsPayloadError,
            parse_launch_units_payload,
        )
        from sase.ops.commands.run import emit_run_launch_result

        try:
            launch_units = parse_launch_units_payload(payload.get("launch_units"))
        except LaunchUnitsPayloadError as exc:
            message = str(exc)
            print(f"Error: {message}", file=sys.stderr)
            emit_run_launch_result(success=False, message=message)
            sys.exit(1)

    if allow_force_reuse and not force_reuse_applied:
        # A TUI retry starts under a new name, so it has no force-reuse plan.
        from sase.agent.relaunch_bead import with_relaunched_launch_beads

        segment_extra_env = with_relaunched_launch_beads(
            query, launch_units=launch_units
        )

    # The launcher records the submitter's canonical text: the payload text
    # when the submitter rewrote the prompt first, else the pre-rewrite
    # query when force-reuse rewrote it, else the query itself.
    launch_history_text = history_text
    if launch_history_text is None and force_reuse_applied:
        launch_history_text = history_query
    from sase.agent.launch_executor_workspace import (
        PINNED_WORKSPACE_FALLBACK_POOL,
        SASE_AGENT_PINNED_WORKSPACE_FALLBACK,
        is_pinned_workspace_fallback_requested,
    )

    from sase.agent.launch_bead import handed_over_launch_bead_env

    # Spawning drops both from the ambient environment, so pass them on.
    handed_over_env = handed_over_launch_bead_env(os.environ)
    if is_pinned_workspace_fallback_requested(os.environ):
        handed_over_env[SASE_AGENT_PINNED_WORKSPACE_FALLBACK] = (
            PINNED_WORKSPACE_FALLBACK_POOL
        )
    try:
        with active_launch_stage("launch"):
            if launch_units is not None:
                results = launch_agents_from_cwd(
                    query,
                    extra_env=handed_over_env or None,
                    segment_extra_env=segment_extra_env,
                    launch_units=launch_units,
                    origin=resolved_origin,
                    history_text=launch_history_text,
                    source_surface=provenance_surface,
                )
            elif segment_extra_env is not None:
                results = launch_agents_from_cwd(
                    query,
                    extra_env=handed_over_env or None,
                    segment_extra_env=segment_extra_env,
                    origin=resolved_origin,
                    history_text=launch_history_text,
                    source_surface=provenance_surface,
                )
            else:
                results = launch_agents_from_cwd(
                    query,
                    extra_env=handed_over_env or None,
                    origin=resolved_origin,
                    history_text=launch_history_text,
                    source_surface=provenance_surface,
                )
    except RuntimeError as e:
        from sase.agent.multi_prompt_launcher import MultiPromptPartialLaunchError

        if isinstance(e, MultiPromptPartialLaunchError):
            from sase.agent.partial_launch import roll_back_partial_launch

            message = roll_back_partial_launch(e)
            emit_failed_launch_result(message)
            sys.exit(1)
        release_swap_lock()
        if not force_reuse_applied:
            retry_launch_after_code_swap(e, sase_cli_argv())
        emit_failed_launch_result(str(e))
        sys.exit(1)
    except StartRefusedError as e:
        emit_failed_launch_result(str(e))
        sys.exit(1)
    except Exception as e:
        release_swap_lock()
        if not force_reuse_applied:
            retry_launch_after_code_swap(e, sase_cli_argv())
        emit_failed_launch_result(_exception_summary(e))
        raise

    if not results:
        from sase.ops.commands.run import emit_run_launch_result

        print("Error: agent launch produced no results", file=sys.stderr)
        emit_run_launch_result(
            success=False, message="agent launch produced no results"
        )
        sys.exit(1)

    from sase.ops.commands.run import emit_run_launch_result

    for result in results:
        print(f"Agent started (PID {result.pid})")
    record_launched_vcs_macro_usage(query)
    result_payload: dict[str, object] = {
        "count": len(results),
        "pids": [result.pid for result in results],
        "results": [_serialize_launch_result(item) for item in results],
        "request_agents_refresh": True,
        "schedule_agents_refresh": True,
    }
    warnings = launch_notices()
    if unresolved_names:
        warnings.insert(0, format_unresolved_references_toast(unresolved_names))
    if warnings:
        result_payload["warning_messages"] = warnings
    emit_run_launch_result(
        success=True,
        message=f"Started {len(results)} agent(s)",
        payload=result_payload,
    )
    sys.exit(0)


def _serialize_launch_result(result: object) -> dict[str, object]:
    return {
        "agent_name": getattr(result, "agent_name", None),
        "artifacts_dir": getattr(result, "artifacts_dir", ""),
        "cl_name": getattr(result, "cl_name", ""),
        "output_path": getattr(result, "output_path", ""),
        "pid": getattr(result, "pid", 0),
        "project_file": getattr(result, "project_file", ""),
        "project_name": getattr(result, "project_name", ""),
        "timestamp": getattr(result, "timestamp", ""),
        "workflow_name": getattr(result, "workflow_name", ""),
        "workspace_dir": getattr(result, "workspace_dir", ""),
        "workspace_num": getattr(result, "workspace_num", 0),
    }


def _exception_summary(exc: BaseException) -> str:
    """Return a concise exception type and message for typed launch failures."""
    detail = str(exc)
    if detail:
        return f"{type(exc).__name__}: {detail}"
    return type(exc).__name__
