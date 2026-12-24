"""Record that a turn is over because its bead was canceled.

A runner that still gets to it writes this down itself. One that was waiting,
or had to be killed, leaves nothing behind that says why it is gone.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from sase.agent.bead_cancel import CANCELED_START_OUTCOME
from sase.agent.bead_stop.turn_facts import ProjectMarkers, TurnFacts, read_turn


def surviving_processes(turn: TurnFacts) -> tuple[int, ...]:
    """Return what still runs of *turn*. Only an empty answer proves it dead."""
    from sase.agent.user_kill import surviving_agent_processes

    pid = turn.identity.pid
    if pid is None:
        return ()
    found = surviving_agent_processes(pid, artifacts_dir=turn.identity.artifacts_dir)
    return tuple(sorted({*found, pid})) if turn.alive else found


def record_stopped(turn: TurnFacts, markers: ProjectMarkers) -> None:
    """Record *turn* as stopped and take its wait and its running marker away.

    Call it only once :func:`surviving_processes` proved the turn dead. An
    outcome that is already there stays: the turn got to its end by itself, or
    the runner recorded the stop. Repeating this changes nothing. Raises
    ``OSError`` when something could not be written; the stop then still counts
    as unfinished.
    """
    from sase.agent._user_kill_intent import confirm_bead_cancel_intent
    from sase.axe.run_agent_exec_markers import write_done_marker_and_update_index
    from sase.axe.run_agent_wait_markers import remove_withdrawn_wait
    from sase.core.agent_artifact_index_lifecycle import (
        update_agent_artifact_index_for_marker_mutation,
    )
    from sase.core.runner_slots import notify_runner_slot_state_changed

    if turn.stop is None:
        return
    turn_dir = turn.identity.artifacts_dir
    for ended in (turn, _first_turn_of_process(turn, markers)):
        directory = ended.identity.artifacts_dir
        if not (Path(directory) / "done.json").exists():
            write_done_marker_and_update_index(
                directory,
                _stopped_marker(ended, markers.project_file, turn.stop.reason),
            )
    remove_withdrawn_wait(turn_dir)
    confirm_bead_cancel_intent(turn_dir)
    # Last, because an old turn's process is recorded nowhere else.
    running = Path(turn_dir) / "running.json"
    if running.exists():
        running.unlink(missing_ok=True)
        update_agent_artifact_index_for_marker_mutation(turn_dir)
    # The place in the runner queue, or the slot itself, is free now.
    notify_runner_slot_state_changed()


def _first_turn_of_process(turn: TurnFacts, markers: ProjectMarkers) -> TurnFacts:
    """Return the turn that *turn*'s process began with, often *turn* itself.

    Agent lists show a session under its first turn, so that one needs the
    outcome too. A runner writes both.
    """
    first = turn
    seen = {turn.identity.timestamp}
    while turn.identity.pid is not None:
        timestamp = first.meta.get("parent_timestamp")
        if not isinstance(timestamp, str) or timestamp in seen:
            return first
        seen.add(timestamp)
        earlier = _turn_at(timestamp, markers)
        if (
            earlier is None
            or earlier.identity.pid != turn.identity.pid
            or earlier.identity.process_identity != turn.identity.process_identity
        ):
            return first
        first = earlier
    return first


def _turn_at(timestamp: str, markers: ProjectMarkers) -> TurnFacts | None:
    from sase.core.agent_artifact_paths import (
        ACE_RUN_WORKFLOW_DIR,
        resolve_agent_artifact_timestamp_path,
    )

    path = resolve_agent_artifact_timestamp_path(
        markers.project, ACE_RUN_WORKFLOW_DIR, timestamp
    )
    return read_turn(path, markers) if path.is_dir() else None


def _stopped_marker(turn: TurnFacts, project_file: str, reason: str) -> dict[str, Any]:
    from sase.axe.run_agent_markers import build_done_marker

    meta, timestamp = turn.meta, turn.identity.timestamp
    workspace_num = meta.get("workspace_num")
    return build_done_marker(
        str(meta.get("patch_name") or meta.get("cl_name") or ""),
        project_file,
        timestamp,
        timestamp,
        workspace_num if isinstance(workspace_num, int) else 0,
        str(meta.get("workspace_dir") or ""),
        str(meta.get("output_path") or ""),
        CANCELED_START_OUTCOME,
        agent_name=turn.name,
        agent_model=meta.get("model"),
        agent_llm_provider=meta.get("llm_provider"),
        agent_exec_llm_provider=meta.get("exec_llm_provider"),
        agent_vcs_provider=meta.get("vcs_provider"),
        agent_hidden=meta.get("hidden") is True,
        kill_source="user",
        stop_reason=reason,
    )


__all__ = ["record_stopped", "surviving_processes"]
