"""What a turn's own files say about how it stands.

They tell whether somebody stopped it, how far it got and which bead it was
launched for. Like everything behind :mod:`sase.reboot.facts`, this only reads,
and says ``None`` where a file leaves the answer open.
"""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path
from typing import Any

from sase.reboot.records import (
    TurnRecords,
    UnreadableRecord,
    first_text,
    read_record,
)

_Json = dict[str, Any]

#: The phases of a runner before and after it got its place among the running
#: agents. A turn in none of them tells nothing.
_WAITING_PHASES = frozenset({"booting", "waiting"})
_WORKING_PHASES = frozenset(
    {"preparing", "provider_running", "provider_done", "finalizing", "handoff"}
)


# --- Whoever stopped it -----------------------------------------------------


def recorded_stops(
    directory: Path, own_pause: str | None = None
) -> tuple[bool | None, bool | None]:
    """Return whether a turn's files say it was stopped, and whether hijacked."""
    from sase.agent._user_kill_intent import user_kill_intent_path

    stopped: bool | None = False
    hijacked: bool | None = False
    try:
        request = read_record(user_kill_intent_path(directory))
    except UnreadableRecord:
        # Somebody asked for something. It is not known what.
        stopped = hijacked = None
    else:
        hijacked = request.get("mode") == "hijack"
        stopped = bool(request) and not hijacked
        if own_pause and request.get("hijack_id") == own_pause:
            hijacked = False
    try:
        wait = read_record(directory / "waiting.json")
        result = read_record(directory / "done.json")
    except UnreadableRecord:
        # Both have a fact of their own that says so.
        return stopped, hijacked
    if wait.get("cancelled_by_hijack") is True:
        if not own_pause or wait.get("hijack_id") != own_pause:
            hijacked = True
    if result.get("outcome") == "hijacked":
        recovery = result.get("recovery")
        if (
            not own_pause
            or not isinstance(recovery, dict)
            or recovery.get("hijack_id") != own_pause
        ):
            hijacked = True
    elif wait.get("cancelled_by_hijack") is not True and _is_withdrawn(wait):
        stopped = True
    return stopped, hijacked


def _is_withdrawn(wait: Mapping[str, Any]) -> bool:
    from sase.axe.run_agent_wait_ready import wait_is_withdrawn

    return wait_is_withdrawn(wait)


def finished(
    running: TurnRecords, hijacked: bool | None, pause: _Json | None
) -> bool | None:
    if pause and running.ended:
        try:
            outcome = read_record(Path(running.directory, "done.json")).get("outcome")
        except UnreadableRecord:
            return None
        return bool(outcome and outcome != "hijacked")
    return False if hijacked else running.ended


# --- How far it got ---------------------------------------------------------


def started(running: TurnRecords, launched: TurnRecords) -> bool | None:
    """Return whether the agent got past its waits and its place in the queue.

    ``False`` needs a sign that it was still before that. Silence is no sign.
    """
    if running.directory != launched.directory:
        # The process already went on to its next turn.
        return True
    if running.meta is None:
        return None
    phases = running.meta.get("lifecycle_phases")
    history = phases if isinstance(phases, list) else []
    passed = {p.get("phase") for p in history if isinstance(p, dict)}
    phase = running.text("lifecycle_phase")
    if (
        running.meta.get("run_started_at")
        or phase in _WORKING_PHASES
        or passed & _WORKING_PHASES
        or _is_between_attempts(running.directory)
        or _is_finishing(running)
    ):
        return True
    if (
        phase in _WAITING_PHASES
        or running.meta.get("wait_completed_at")
        or _has_saved_wait(running.directory)
    ):
        return False
    return None


def _is_between_attempts(directory: str) -> bool:
    """Return whether the model failed and the runner was about to try again."""
    from sase.llm_provider.retry_config import RETRY_STATE_FILENAME

    return Path(directory, RETRY_STATE_FILENAME).exists()


def _is_finishing(records: TurnRecords) -> bool:
    from sase.turns.finish_boundary import is_finishing

    return is_finishing(
        records.directory, records.pid, records.process_identity or None
    )


def _has_saved_wait(directory: str) -> bool:
    from sase.axe.run_agent_wait_progress import load_saved_wait

    name = Path(directory).name
    # A launch writes its time without the century.
    return load_saved_wait(directory, f"{name[2:8]}_{name[8:]}") is not None


def saved_start(launched: TurnRecords) -> tuple[bool | None, bool]:
    """Return whether the runner can be started again as it was, and whether
    its launch was taken back.

    ``False`` is for agents from before SASE saved that. If something is there
    and does not fit, or the wait cannot be read, nobody can tell.
    """
    from sase.agent.runner_start_read import RunnerStartRead, read_runner_start

    start: RunnerStartRead = read_runner_start(launched.directory)
    if start.status == "legacy":
        return False, False
    try:
        read_record(Path(launched.directory, "waiting.json"))
    except UnreadableRecord:
        return None, start.status == "undone"
    return True if start.status == "ready" else None, start.status == "undone"


def turn_phase(running: TurnRecords, launched: TurnRecords) -> str | None:
    if _is_finishing(running) or _is_finishing(launched):
        return "finalizing"
    return running.text("lifecycle_phase")


def finalizer_phase(running: TurnRecords) -> str | None:
    status = (running.meta or {}).get("finalizer_status")
    return first_text(status, "phase") if isinstance(status, Mapping) else None


# --- Its bead ---------------------------------------------------------------


def launch_bead(running: TurnRecords, launched: TurnRecords) -> dict[str, str | None]:
    """Return what the turn recorded about the bead it was launched for.

    ``bead`` is that bead. The rest is what the cancel rule asks for.
    """
    from sase.bead.epic_rearm import epic_slot_identity

    def fact(*fields: str) -> str | None:
        return running.text(*fields) or launched.text(*fields)

    epic = epic_slot_identity(running.meta)
    launched_for = fact("launch_bead_id")
    bead = fact("bead_id", "phase_bead_id") or (None if epic is None else epic[0])
    return {
        "bead": launched_for or bead,
        "launch_bead_id": launched_for,
        "launch_bead_close_event": fact("launch_bead_close_event"),
        "bead_id": bead,
        "epic_bead_id": fact("epic_bead_id"),
    }
