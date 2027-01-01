"""Record a run that ends before its agent starts, without failing it."""

from __future__ import annotations

from sase.axe.capacity_queue_waits import forget_queue_wait
from sase.axe.run_agent_exec_markers import write_done_marker_and_update_index
from sase.axe.run_agent_phases import build_done_marker
from sase.axe.run_agent_runner_bootstrap import RunnerBootstrap
from sase.axe.run_agent_runner_state import RunnerRunState


def end_not_started(
    state: RunnerRunState,
    bootstrap: RunnerBootstrap,
    *,
    outcome: str,
    reason: str,
    strand_stood_down: bool = False,
) -> None:
    """End *state*'s run as *outcome* because of *reason*, and notify nobody.

    A run that only waited has touched nothing. One that continues a session
    took over its predecessor's checkout, so unsaved work there is kept.
    """
    write_done_marker_and_update_index(
        state.artifacts_dir,
        build_done_marker(
            state.cl_name,
            state.project_file,
            state.timestamp,
            state.artifacts_timestamp,
            state.workspace_num,
            state.workspace_dir,
            state.output_path,
            outcome,
            agent_name=state.agent_name,
            agent_model=state.agent_model,
            agent_llm_provider=state.agent_llm_provider,
            agent_vcs_provider=state.agent_vcs_provider,
            agent_hidden=state.agent_hidden,
            strand_stood_down=strand_stood_down,
            stop_reason=reason,
        ),
    )
    forget_queue_wait(state.artifacts_dir)
    print(f"Not started: {reason}")
    state.current_artifacts_dir = state.artifacts_dir
    state.success = True
    state.exec_outcome = outcome
    state.suppress_completion_notification = True
    state.keep_unsaved_work = (
        bootstrap.inherited_commit_finalizer_baseline and not state.is_home_mode
    )


__all__ = ["end_not_started"]
