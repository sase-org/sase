"""End a run before it starts because a person canceled its bead."""

from __future__ import annotations

from sase.agent.bead_cancel import CANCELED_START_OUTCOME, canceled_start
from sase.axe.run_agent_exec_markers import write_done_marker_and_update_index
from sase.axe.run_agent_phases import build_done_marker
from sase.axe.run_agent_runner_bootstrap import RunnerBootstrap
from sase.axe.run_agent_runner_state import RunnerRunState


def end_canceled_start(state: RunnerRunState, bootstrap: RunnerBootstrap) -> bool:
    """End *state*'s run as stopped if its bead was canceled; return whether it was.

    A run that only waited has touched nothing. One that continues a session
    took over its predecessor's checkout, so unsaved work there is kept.
    """
    canceled = canceled_start(state.artifacts_dir)
    if canceled is None:
        return False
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
            CANCELED_START_OUTCOME,
            agent_name=state.agent_name,
            agent_model=state.agent_model,
            agent_llm_provider=state.agent_llm_provider,
            agent_vcs_provider=state.agent_vcs_provider,
            agent_hidden=state.agent_hidden,
            stop_reason=canceled.reason,
        ),
    )
    print(f"Not started: {canceled.reason}")
    state.current_artifacts_dir = state.artifacts_dir
    state.success = True
    state.exec_outcome = CANCELED_START_OUTCOME
    state.suppress_completion_notification = True
    state.keep_unsaved_work = (
        bootstrap.inherited_commit_finalizer_baseline and not state.is_home_mode
    )
    return True


__all__ = ["end_canceled_start"]
