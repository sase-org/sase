"""Write the result of agents that were cut off while the machine stayed up.

The runner of such an agent left its records alone (:mod:`sase.agent.cut_off`).
If the machine did not restart, nothing will bring the agent back, so this sweep
ends it as killed from outside. The caller releases the workspace claim, and the
``bead_claim_checks`` job the bead.
"""

from __future__ import annotations

import time
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any

from sase.agent.cut_off import (
    CutOffRun,
    agent_had_started,
    cut_off_notes,
    forget_cut_off_note,
    has_cut_off_note,
    judge_dead_claim,
    read_meta,
    stop_was_requested,
    turn_has_outcome,
)
from sase.core.cut_off import CUT_OFF_GRACE_SECONDS
from sase.core.process_identity import (
    identity_from_previous_boot,
    process_identity_matches,
)
from sase.running_field import WorkspaceClaim

from ..hooks.processes import is_process_running

if TYPE_CHECKING:
    from sase.reboot.claims import RestartClaims

LogFn = Callable[[str, str | None], None]


def settle_noted_runs(restart: RestartClaims, log_fn: LogFn | None = None) -> None:
    """Settle every noted run that no restart can bring back."""
    for run in cut_off_notes():
        try:
            if _still_undecided(run, restart):
                continue
            if _can_be_settled(run):
                _settle(run, log_fn)
            forget_cut_off_note(run)
        except Exception as exc:  # noqa: BLE001 - one run must not stop the sweep.
            if log_fn:
                log_fn(f"Could not settle cut-off agent {run.turn_dir}: {exc}", "red")


def reserved_for_restart(
    project_file: str,
    claim: WorkspaceClaim,
    restart: RestartClaims,
    log_fn: LogFn | None = None,
) -> bool:
    """Return whether a restart can still bring the agent of a dead claim back."""
    try:
        return judge_dead_claim(project_file, claim, restart)[1] == "reserve"
    except Exception as exc:  # noqa: BLE001 - the next sweep asks again.
        if log_fn:
            log_fn(
                "Could not tell whether the agent in workspace "
                f"#{claim.workspace_num} comes back: {exc}",
                "red",
            )
        return True


def keep_dead_claim(
    project_file: str,
    claim: WorkspaceClaim,
    restart: RestartClaims,
    log_fn: LogFn | None = None,
) -> bool:
    """Return whether the claim of a dead agent has to stay for now.

    An agent that died without a word gets its result here first.
    """
    try:
        run, action = judge_dead_claim(project_file, claim, restart)
        if action != "settle" or run is None:
            return action in ("keep", "reserve")
        if has_cut_off_note(run):
            # The machine may still be going down.
            return True
        _settle(run, log_fn)
        return False
    except Exception as exc:  # noqa: BLE001 - the next sweep tries again.
        if log_fn:
            log_fn(
                f"Could not settle the agent in workspace #{claim.workspace_num}: "
                f"{exc}",
                "red",
            )
        return True


def _still_undecided(run: CutOffRun, restart: RestartClaims) -> bool:
    """Return whether it is too early to say what becomes of *run*.

    Its runner may still be exiting, the machine may be going down, or the
    recovery after a restart may not have looked at it yet.
    """
    if (
        run.pid is not None
        and is_process_running(run.pid)
        and process_identity_matches(run.pid, run.process_identity)
    ):
        return True
    if identity_from_previous_boot(run.process_identity):
        return restart.owner(run.turn_dir, run.process_identity) == "restart"
    age = time.time() - (run.signalled_at or 0.0)
    return 0 <= age < CUT_OFF_GRACE_SECONDS


def _can_be_settled(run: CutOffRun) -> bool:
    """Return whether the sweep owes *run* a result."""
    if not Path(run.turn_dir).is_dir() or turn_has_outcome(run.turn_dir):
        return False
    if stop_was_requested(*run.turn_dirs):
        return False
    identity = read_meta(run.turn_dir).get("process_identity")
    if run.process_identity and identity and identity != run.process_identity:
        # A restart brought the agent back, and the note is about the process
        # before that.
        return False
    # An agent that was still waiting when the machine went down can start
    # again, so it is left to the recovery after the restart.
    return agent_had_started(
        read_meta(run.artifacts_dir)
    ) or not identity_from_previous_boot(run.process_identity)


def _settle(run: CutOffRun, log_fn: LogFn | None) -> None:
    """End *run* as killed from outside. Repeating this changes nothing."""
    from sase.axe.run_agent_exec_markers import write_done_marker_and_update_index
    from sase.axe.run_agent_markers import record_stop_time
    from sase.axe.run_agent_runner_lifecycle import auto_dismiss_completed_agent
    from sase.axe.run_agent_wait_markers import remove_finished_wait
    from sase.core.agent_artifact_index_lifecycle import (
        update_agent_artifact_index_for_marker_mutation,
    )
    from sase.core.runner_slots import notify_runner_slot_state_changed
    from sase.llm_provider.retry_config import RetryState

    ended_at = run.signalled_at or time.time()
    response_path = _save_chat(run)
    for directory in run.turn_dirs:
        remove_finished_wait(directory)
        RetryState.delete_from(directory)
        (Path(directory) / "running.json").unlink(missing_ok=True)
        update_agent_artifact_index_for_marker_mutation(directory)
    # Until the result is there, a later sweep does all of this again. The agent
    # list reads it from the first turn, so that one gets it too.
    for directory in run.turn_dirs:
        if not turn_has_outcome(directory):
            write_done_marker_and_update_index(
                directory, _killed_marker(run, directory, ended_at, response_path)
            )
    record_stop_time(
        *run.turn_dirs, stopped_at=datetime.fromtimestamp(ended_at, UTC).isoformat()
    )
    _settle_follow_ups(run)
    if run.auto_dismiss:
        auto_dismiss_completed_agent(run.cl_name, Path(run.artifacts_dir).name)
    # The place in the runner queue, or the slot itself, is free now.
    notify_runner_slot_state_changed()
    if log_fn:
        name = read_meta(run.turn_dir).get("name") or Path(run.turn_dir).name
        log_fn(f"Agent {name} was killed from outside; recorded its end", "cyan")


def _killed_marker(
    run: CutOffRun, directory: str, ended_at: float, response_path: str | None
) -> dict[str, Any]:
    from sase.axe.run_agent_markers import build_done_marker

    meta, timestamp = read_meta(directory), Path(directory).name
    workspace_num = meta.get("workspace_num")
    return build_done_marker(
        str(meta.get("cl_name") or meta.get("patch_name") or run.cl_name),
        run.project_file,
        timestamp,
        timestamp,
        workspace_num if isinstance(workspace_num, int) else 0,
        str(meta.get("workspace_dir") or ""),
        str(meta.get("output_path") or ""),
        "killed",
        agent_name=meta.get("name"),
        agent_model=meta.get("model"),
        agent_llm_provider=meta.get("llm_provider"),
        agent_exec_llm_provider=meta.get("exec_llm_provider"),
        agent_vcs_provider=meta.get("vcs_provider"),
        agent_hidden=meta.get("hidden") is True,
        response_path=response_path,
        finished_at=ended_at,
        kill_source="external",
        kill_evidence=run.evidence,
    )


def _save_chat(run: CutOffRun) -> str | None:
    """Save what an agent that was working had said and done, as far as known."""
    meta = read_meta(run.turn_dir)
    if not agent_had_started(meta):
        return None
    try:
        from sase.history.chat import save_chat_history
        from sase.history.chat_extras import format_extra_sections
        from sase.legacy_xprompt_names import SUBMITTED_PROMPT_FILENAME

        prompt = Path(run.turn_dir, SUBMITTED_PROMPT_FILENAME)
        return save_chat_history(
            prompt=prompt.read_text(encoding="utf-8") if prompt.exists() else "",
            response="",
            workflow="ace-run",
            agent=meta.get("name"),
            timestamp=Path(run.turn_dir).name,
            extra_sections=format_extra_sections(run.turn_dir),
            branch_or_workspace=run.cl_name or None,
            metadata_agent=meta.get("name"),
            metadata_model=meta.get("model"),
            metadata_llm_provider=meta.get("llm_provider"),
        )
    except Exception:  # noqa: BLE001 - the result matters more than the chat.
        return None


def _settle_follow_ups(run: CutOffRun) -> None:
    """Tell those who wait for the end of the run. Best effort, like a runner."""
    try:
        from sase.agent.hijack.runner_boundaries import moot_runner_latch_at_run_end

        moot_runner_latch_at_run_end(run.turn_dir, "killed")
    except Exception:  # noqa: BLE001 - see the docstring.
        pass
    try:
        from sase.finalizers.commit_expectation_settlement import (
            settle_agent_turn_commit_expectation,
        )

        settle_agent_turn_commit_expectation(
            run.turn_dir, loop_outcome="killed", extra_turn_dirs=run.turn_dirs[1:]
        )
    except Exception:  # noqa: BLE001 - see the docstring.
        pass


__all__ = ["keep_dead_claim", "reserved_for_restart", "settle_noted_runs"]
