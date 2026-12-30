"""Admission phase of the runner: dependency waits, code refresh, runner slots.

Takes a bootstrapped run up to the point where it may start, then either closes
its repeat slot or hands it to the launch phase.
"""

from __future__ import annotations

import logging
import os
import signal
import time
from dataclasses import asdict
from pathlib import Path

from sase.axe.agent_meta import overlay_live_auto_keys, read_live_agent_meta
from sase.axe.queue_weight_stamp import late_role_weight_fields
from sase.axe.run_agent_directives_flow import select_runner_model
from sase.axe.run_agent_exec_markers import write_done_marker_and_update_index
from sase.axe.run_agent_helpers_artifacts import update_meta_fields
from sase.axe.run_agent_phases import (
    record_run_started_at,
    wait_for_dependencies,
    wait_for_runner_slot,
)
from sase.axe.run_agent_repeat_stop import RepeatStopDecision, detect_repeat_stop
from sase.axe.run_agent_runner_bootstrap import RunnerBootstrap
from sase.axe.run_agent_runner_canceled import end_canceled_start
from sase.axe.run_agent_runner_launch import launch_agent_run
from sase.axe.run_agent_runner_lean_wait import try_handoff_to_lean_waiter
from sase.axe.run_agent_runner_refresh import refresh_runner_code_after_wait
from sase.axe.run_agent_runner_repeat import finalize_repeat_stop
from sase.axe.run_agent_runner_setup import (
    bump_spawn_telemetry,
    expand_deferred_launch_macros,
    write_agent_meta,
)
from sase.axe.run_agent_runner_state import RunnerRunState
from sase.axe.run_agent_runner_strand import end_unneeded_recovery
from sase.axe.run_agent_wait_markers import read_json_dict
from sase.axe.run_agent_wait_progress import has_unfinished_wait
from sase.axe.runner_signals import was_killed
from sase.core.agent_output_variables import set_agent_output_variables
from sase.core.runner_slots import (
    HOLD_ARMER_WAIT_PRIORITY,
    QUEUE_WEIGHT_ROLE_CANDIDATE_KEY,
)


def admit_bootstrapped_agent(
    state: RunnerRunState,
    bootstrap: RunnerBootstrap,
    *,
    startup_code_identity: str | None,
) -> None:
    """Wait for admission, then either stop or launch the agent.

    ``startup_code_identity`` is the checkout identity that the runner captured
    when it started, before any wait.
    """
    blocking_wait_occurred = _wait_for_dependencies_phase(state, bootstrap)

    # Re-exec before repeat-stop detection, runner-slot claiming, or any
    # workspace mutation. The refreshed main pass intentionally resolves
    # macros again so post-wait work uses the current definitions.
    refresh_runner_code_after_wait(
        startup_code_identity,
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


def _finalize_paced_model(state: RunnerRunState, bootstrap: RunnerBootstrap) -> None:
    """Publish one admitted model before telemetry, retry setup and launch."""
    meta = bootstrap.agent_meta
    reservation = meta.get("model_alias_reservation")
    if not isinstance(reservation, dict) or reservation.get("provisional") is not True:
        return

    try:
        from sase.macro.directives import PromptDirectives

        directives = PromptDirectives(**reservation["directives"])
        selection = select_runner_model(
            directives,
            model_alias_overrides=directives.model_alias_overrides,
            provisional=False,
        )
        # Stage removals too: an override can replace the alias, and the new
        # provider may have no effort setting. Keep the preview on failure.
        updated = dict(meta)
        for key, value in asdict(selection).items():
            if value is None or value == []:
                updated.pop(key, None)
            else:
                updated[key] = value
        overlay_live_auto_keys(state.artifacts_dir, updated)
        write_agent_meta(state.artifacts_dir, updated)
    except Exception:
        logging.getLogger(__name__).warning(
            "Could not finalize paced model at admission, keeping preview",
            exc_info=True,
        )
        return

    meta.clear()
    meta.update(updated)
    state.agent_model = selection.model
    state.agent_llm_provider = selection.llm_provider


def _admission_queue_weight(
    state: RunnerRunState, bootstrap: RunnerBootstrap
) -> tuple[float, bool]:
    """Return the weight for the first slot request.

    A phase is stamped at launch but can wait for days. When its role had no
    weight then, read the setting again. A slot request that is already on
    record keeps the weight it was made with.
    """
    info = bootstrap.info
    authored = (info.queue_weight, info.queue_weight_explicit)
    if not bootstrap.agent_meta.get(QUEUE_WEIGHT_ROLE_CANDIDATE_KEY):
        return authored
    marker = read_json_dict(Path(state.artifacts_dir) / "waiting.json") or {}
    live = read_live_agent_meta(state.artifacts_dir)
    if marker.get("slot_requested_at") or live.get("queue_weight_explicit") is True:
        return authored
    fields = late_role_weight_fields(
        bootstrap.agent_meta,
        own_claim_key=os.path.basename(state.artifacts_dir.rstrip("/")),
    )
    if fields is None:
        return authored
    bootstrap.agent_meta.pop(QUEUE_WEIGHT_ROLE_CANDIDATE_KEY, None)
    bootstrap.agent_meta.update(fields)
    update_meta_fields(
        state.artifacts_dir, fields, remove_keys=(QUEUE_WEIGHT_ROLE_CANDIDATE_KEY,)
    )
    return fields["queue_weight"], fields["queue_weight_explicit"]


def _admit_and_launch(state: RunnerRunState, bootstrap: RunnerBootstrap) -> None:
    """Claim a runner slot for this run and hand off to the launch phase."""
    if end_canceled_start(state, bootstrap) or end_unneeded_recovery(state, bootstrap):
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

    queue_weight, queue_weight_explicit = _admission_queue_weight(state, bootstrap)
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
        queue_weight=queue_weight,
        queue_weight_explicit=queue_weight_explicit,
        claim=lambda: record_run_started_at(
            state.artifacts_dir,
            bootstrap.agent_meta,
            slot_wait_started_at=slot_wait_started_at,
        ),
    )

    # The queue can hold a run for hours, so ask again now that it is over.
    if end_canceled_start(state, bootstrap) or end_unneeded_recovery(state, bootstrap):
        return
    _finalize_paced_model(state, bootstrap)
    state.active_agent_started = True
    _bump_spawn_telemetry(state)
    launch_agent_run(state, bootstrap)
