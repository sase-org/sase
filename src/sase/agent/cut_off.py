"""Agents that were told to exit although nobody had asked them to stop.

A machine that shuts down stops every agent with the signal that a person's kill
uses. What tells them apart is the stop request, which every deliberate stop
saves first (:mod:`sase.agent.stop_requests`). A runner that finds none was cut
off. It leaves its records and claims alone, so that the next boot can still see
what the agent was doing, and drops a small note.

If the machine did not restart, an out-of-memory kill or a manual ``kill`` ended
the agent. The stale-running sweep finds the note, and then writes the result
that the runner did not.
"""

from __future__ import annotations

import json
import logging
from collections.abc import Mapping
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal

from sase.agent._user_kill_intent import has_user_kill_intent
from sase.core.atomic_json import write_json_marker_atomic
from sase.core.paths import sase_subdir
from sase.core.process_identity import (
    identity_boot_id,
    identity_from_previous_boot,
)

if TYPE_CHECKING:
    from sase.reboot.claims import RestartClaims
    from sase.running_field import WorkspaceClaim

log = logging.getLogger(__name__)

_SCHEMA_VERSION = 1

#: What to do with the workspace claim of a dead agent: free it, first write the
#: result that its runner did not, keep it for now, or reserve it because a
#: restart can still bring the agent back.
DeadClaimAction = Literal["release", "settle", "keep", "reserve"]


@dataclass(frozen=True, slots=True)
class CutOffRun:
    """One run that was cut off, as its runner or its claim describes it."""

    project_file: str
    artifacts_dir: str
    """The turn that the runner was launched for."""
    turn_dir: str
    """The turn that it was running, which can be a later one."""
    cl_name: str = ""
    pid: int | None = None
    process_identity: str = ""
    signalled_at: float | None = None
    evidence: dict[str, Any] | None = None
    """What the kernel says about an out-of-memory kill, if there was one."""
    auto_dismiss: bool = False

    @property
    def turn_dirs(self) -> tuple[str, ...]:
        """Both turns, the running one first."""
        return tuple(dict.fromkeys((self.turn_dir, self.artifacts_dir)))


def stop_was_requested(*artifacts_dirs: str | Path | None) -> bool:
    """Return whether somebody asked for the stop of a run with these turns."""
    return any(
        has_user_kill_intent(directory) for directory in artifacts_dirs if directory
    )


def turn_has_outcome(artifacts_dir: str | Path) -> bool:
    """Return whether a turn already has its result, which then stands."""
    return (Path(artifacts_dir) / "done.json").exists()


def turn_is_gone(artifacts_dir: str | Path) -> bool:
    """Return whether somebody replaced a turn or threw it away."""
    try:
        Path(artifacts_dir).stat()
    except (FileNotFoundError, NotADirectoryError):
        return True
    except OSError:
        return False
    return False


def turn_is_over(artifacts_dir: str | Path) -> bool:
    """Return whether a turn ended or was told to, so that nothing resumes it."""
    return (
        turn_is_gone(artifacts_dir)
        or turn_has_outcome(artifacts_dir)
        or stop_was_requested(artifacts_dir)
        or bool(read_meta(artifacts_dir).get("stopped_at"))
    )


def agent_had_started(meta: Mapping[str, Any]) -> bool:
    """Return whether an agent was past its waits and its place in the queue."""
    return bool(meta.get("run_started_at"))


# --- Notes ------------------------------------------------------------------


def save_cut_off_note(run: CutOffRun) -> bool:
    """Tell the sweep about *run*. Never raises; returns whether it was saved."""
    try:
        write_json_marker_atomic(
            _note_path(run), {"schema_version": _SCHEMA_VERSION, **asdict(run)}
        )
    except Exception:  # noqa: BLE001 - the runner is exiting and must go on.
        log.warning("Could not note that %s was cut off", run.turn_dir, exc_info=True)
        return False
    return True


def cut_off_notes() -> list[CutOffRun]:
    """Return the noted runs. A note that cannot be read is skipped."""
    try:
        paths = sorted(_notes_dir().glob("*.json"))
    except OSError:
        return []
    return [run for path in paths if (run := _read_note(path)) is not None]


def has_any_cut_off_note() -> bool:
    """Return whether the sweep has a note to look at.

    Raises ``OSError`` if that cannot be told.
    """
    try:
        return any(path.suffix == ".json" for path in _notes_dir().iterdir())
    except FileNotFoundError:
        return False


def has_cut_off_note(run: CutOffRun) -> bool:
    """Return whether *run* is still noted."""
    return _note_path(run).exists()


def forget_cut_off_note(run: CutOffRun) -> None:
    """Drop the note about *run*. Raises ``OSError`` if it cannot be removed."""
    _note_path(run).unlink(missing_ok=True)


def _notes_dir() -> Path:
    return sase_subdir("axe") / "cut_off_runs"


def _note_path(run: CutOffRun) -> Path:
    project = Path(run.project_file).parent.name or "project"
    return _notes_dir() / f"{project}__{Path(run.artifacts_dir).name}.json"


def _read_note(path: Path) -> CutOffRun | None:
    payload = read_meta(path.parent, path.name)
    fields = {
        name: payload[name]
        for name in CutOffRun.__dataclass_fields__
        if payload.get(name) is not None
    }
    try:
        run = CutOffRun(**fields)
    except TypeError:
        return None
    # Anything else in the directory is not a note about a run.
    return run if _note_path(run) == path else None


# --- Dead claims ------------------------------------------------------------


def judge_dead_claim(
    project_file: str, claim: WorkspaceClaim, restart: RestartClaims
) -> tuple[CutOffRun | None, DeadClaimAction]:
    """Say what the claim of a dead agent needs, and whose run it is.

    An agent that a restart can still bring back needs its claim at the same
    place. So does one that was waiting when a machine without an account of its
    restarts went down. One that was already working loses it, as always.
    """
    directory = _turn_of_claim(project_file, claim)
    if directory is None or turn_is_over(directory):
        return None, "release"
    run = _dead_claim_run(project_file, claim, directory)
    # A launch under way changes the owner of the claim before the turn says so.
    owner = restart.owner(directory, "" if run is None else run.process_identity)
    if owner in ("restart", "user"):
        return run, "reserve"
    if run is None or identity_boot_id(run.process_identity) is None:
        return run, "release"
    if identity_from_previous_boot(run.process_identity):
        can_start = owner is None and not agent_had_started(read_meta(directory))
        return run, "keep" if can_start else "release"
    return run, _action_in_this_boot(run)


def _turn_of_claim(project_file: str, claim: WorkspaceClaim) -> Path | None:
    """Return the turn that a claim was made for, if it names one."""
    from sase.core.agent_artifact_paths import (
        ACE_RUN_WORKFLOW_DIR,
        resolve_agent_artifact_timestamp_path,
    )

    if not claim.artifacts_timestamp:
        return None
    return resolve_agent_artifact_timestamp_path(
        Path(project_file).parent.name, ACE_RUN_WORKFLOW_DIR, claim.artifacts_timestamp
    )


def _dead_claim_run(
    project_file: str, claim: WorkspaceClaim, directory: Path
) -> CutOffRun | None:
    """Return the run in *directory*, if the process of *claim* was running it."""
    meta = read_meta(directory)
    if not meta or meta.get("pid") != claim.pid or meta.get("monitor_id"):
        return None
    identity = meta.get("process_identity")
    return CutOffRun(
        project_file=project_file,
        artifacts_dir=str(directory),
        turn_dir=str(directory),
        cl_name=claim.cl_name or "",
        pid=claim.pid,
        process_identity=identity if isinstance(identity, str) else "",
    )


def _action_in_this_boot(run: CutOffRun) -> DeadClaimAction:
    meta = read_meta(run.artifacts_dir)
    if not agent_had_started(meta) and not has_cut_off_note(run):
        from sase.bead.epic_rearm import SLOT_ROLE_OTHER, epic_slot_identity

        slot = epic_slot_identity(meta)
        if slot is not None and slot[1] != SLOT_ROLE_OTHER:
            # The epic_rearm job reports this crash, and needs the wait for it.
            return "release"
    return "settle"


def read_meta(directory: Path | str, name: str = "agent_meta.json") -> dict[str, Any]:
    """Return a turn's metadata, or nothing if it cannot be read."""
    try:
        payload = json.loads((Path(directory) / name).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return payload if isinstance(payload, dict) else {}


__all__ = [
    "CutOffRun",
    "agent_had_started",
    "cut_off_notes",
    "forget_cut_off_note",
    "has_any_cut_off_note",
    "has_cut_off_note",
    "judge_dead_claim",
    "read_meta",
    "save_cut_off_note",
    "stop_was_requested",
    "turn_has_outcome",
    "turn_is_gone",
    "turn_is_over",
]
