"""Collect what the core has to know about a turn, and ask it for a verdict.

The rules live in the core. This module only reads: the turn's own files, its
workspace claim, the hijacks, the local bead store and the process table. It
starts nothing, writes nothing and never uses the network.

A fact that cannot be read is ``None`` or ``unknown``, and the core then leaves
the agent to the user. The ordinary launch guards are more forgiving, because
somebody is there who asked for the launch.
"""

from __future__ import annotations

import logging
from collections.abc import Container, Iterable, Mapping, Sequence
from dataclasses import dataclass, replace
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal

from sase.core.machine_restart_facade import (
    advance_restart,
    judge_after_restart,
    judge_before_restart,
    judge_restart_hold,
)
from sase.core.process_identity import process_identity_token
from sase.reboot.commands import command_facts
from sase.reboot.records import (
    TurnRecords,
    UnreadableRecord,
    first_text,
    read_record,
    read_turn_records,
)
from sase.reboot.state import RebootState, Turn

if TYPE_CHECKING:
    from sase.procs.models import Proc
    from sase.running_field import WorkspaceClaim

_log = logging.getLogger(__name__)

_Json = dict[str, Any]

#: The phases of a runner before and after it got its place among the running
#: agents. A turn in none of them tells nothing.
_WAITING_PHASES = frozenset({"booting", "waiting"})
_WORKING_PHASES = frozenset(
    {"preparing", "provider_running", "provider_done", "finalizing", "handoff"}
)


@dataclass(frozen=True, slots=True)
class JudgedTurn:
    """What the core says about one turn, from the facts as they are now."""

    turn: Turn
    """The turn, with the process that was cut off last."""
    name: str | None
    verdict: _Json

    @property
    def decision(self) -> _Json:
        """The event that puts the verdict in the restart record."""
        return {"event": "agent_decided", "verdict": self.verdict, "name": self.name}


def turn_of_process(records: Sequence[TurnRecords]) -> Turn:
    """Return the turn that a process was running, from all the turns it ran.

    *records* are in the order in which it ran them.
    """
    from sase.bead.epic_rearm import epic_slot_identity
    from sase.core.agent_artifact_paths import parse_agent_artifact_path
    from sase.core.paths import sase_projects_dir
    from sase.workflows.utils import get_project_file_path

    launched, running = records[0], records[-1]
    place = parse_agent_artifact_path(
        running.directory, projects_root=sase_projects_dir().resolve()
    )
    epic = epic_slot_identity(running.meta)
    return Turn(
        turn_dir=running.directory,
        artifacts_dir=launched.directory,
        project_file="" if place is None else get_project_file_path(place.project_name),
        pid=running.pid,
        process_identity=running.process_identity,
        bead_id=_launch_bead(running, launched)["bead"],
        epic_id=None if epic is None else epic[0],
    )


def judge_live_turns(
    state: RebootState,
    processes: Iterable[Sequence[TurnRecords]],
    claims: dict[str, list[WorkspaceClaim] | None],
    procs: Mapping[str, Proc],
) -> list[JudgedTurn]:
    """Judge a single live inventory, with its launch and claim observations."""
    reader = _Reader(state, claims=claims, live_procs=procs)
    looks = []
    for group in processes:
        running = group[-1]
        turn = turn_of_process(group)
        if running.is_question:
            facts = {
                "key": turn.turn_dir,
                "work": "question",
                "remote": running.is_remote,
            }
            looks.append(_Look(turn, running.text("name"), facts, {}))
            continue
        look = reader.look_at(turn, running=running, launched=group[0])
        if look.facts["liveness"] != "dead" and not look.facts["finished"]:
            looks.append(look)
    _add_canceled_beads(looks, local_only=True)
    verdicts = judge_before_restart([look.facts for look in looks])
    return [
        JudgedTurn(look.turn, look.name, verdict)
        for look, verdict in zip(looks, verdicts, strict=True)
    ]


def judge_turns(
    state: RebootState,
    turns: Iterable[Turn],
    carried_on: Container[str] = (),
    doubts: Mapping[str, Literal["liveness", "start_saved"]] | None = None,
) -> list[JudgedTurn]:
    """Read *turns* as they are now and return the core's verdict on each.

    *carried_on* are the directories of turns whose process went on with a later
    one, so that they are over. *doubts* names the fact about a turn that the
    caller found to be unclear, whatever its files say. Nothing is saved. Ask
    again right before a launch, because a person can stop, cancel or take over
    an agent at any time, or switch off that agents come back.
    """
    from sase.config import (
        get_reboot_continue_after_unplanned,
        get_reboot_recover_agents,
    )

    if state.record is None:
        raise ValueError("this machine has no restart record")
    reader = _Reader(state)
    looks = [reader.look_at(turn) for turn in turns]
    for look in looks:
        if look.turn.turn_dir in carried_on:
            look.facts["finished"] = True
        if doubt := (doubts or {}).get(look.turn.turn_dir):
            look.facts[doubt] = "unknown" if doubt == "liveness" else None
    _add_canceled_beads(looks)
    off = not get_reboot_recover_agents()
    opt_in = get_reboot_continue_after_unplanned()
    verdicts = judge_after_restart(
        [look.facts for look in looks],
        current_boot_id=state.boot.boot_id,
        ended_boot_ids=state.ended_boot_ids,
        repeated=state.record["repeated"],
        recovery_off=off,
        continue_after_unplanned=opt_in,
    )
    judged = []
    for look, verdict in zip(looks, verdicts, strict=True):
        key = look.turn.turn_dir
        if look.hold and look.facts["finished"] is False and key not in (doubts or {}):
            # Only the core can join a ledger revision to consent. The ordinary
            # verdict above stays conservative if it refuses the observation.
            from sase.reboot._pause_stop import verified_hold_observation

            record = state.record
            if key not in record["agents"] and key in state.carried:
                event = {
                    "event": "agent_carried",
                    "key": key,
                    "agent": state.carried[key].agent,
                }
                record = advance_restart(record, [event], at=record["updated_at"])
            observation = verified_hold_observation(look.turn, look.facts, *look.hold)
            observation.update(recovery_off=off, continue_after_unplanned=opt_in)
            decision = judge_restart_hold(record, observation)
            verdict = decision["verdict"] or verdict
        judged.append(JudgedTurn(look.turn, look.name, verdict))
    return judged


def pause_hijack_id(restart_id: str, key: str) -> str:
    """The reservation ID survives a crash before the hold reaches the restart."""
    from sase.agent.hijack.ledger import target_key_for

    return "reboot-" + target_key_for(restart_id, key)


def pause_facts(state: RebootState, turn: Turn, hijack_id: str | None) -> _Json:
    """Read stop and cancellation facts, excluding this exact pause's own effects.

    A pausing row isn't evidence of a competing stop. A personal hijack, even
    of a different member of the same session, still is.
    """
    reader = _Reader(state, own_pause=hijack_id)
    look = reader.look_at(turn)
    _add_canceled_beads([look])
    return look.facts


def read_claims(project_file: str) -> list[WorkspaceClaim]:
    """Return the workspace claims in *project_file*.

    Raises ``OSError`` or ``ValueError`` if they cannot be read.
    """
    from sase.core.agent_launch_claims import list_workspace_claims_from_content

    try:
        content = Path(project_file).read_text(encoding="utf-8")
    except FileNotFoundError:
        return []
    return list_workspace_claims_from_content(content)


@dataclass(frozen=True, slots=True)
class _Look:
    turn: Turn
    name: str | None
    facts: _Json
    bead: Mapping[str, str | None]
    hold: tuple[_Json, str] | None = None


class _Reader:
    """Reads turns, and what they share only once."""

    def __init__(
        self,
        state: RebootState,
        *,
        own_pause: str | None = None,
        claims: dict[str, list[WorkspaceClaim] | None] | None = None,
        live_procs: Mapping[str, Proc] | None = None,
    ) -> None:
        self._own_pause = own_pause
        self._state = state
        self._claims = {} if claims is None else claims
        self._live_procs = live_procs
        self._hijacks = _read_hijacks()

    def look_at(
        self,
        turn: Turn,
        *,
        running: TurnRecords | None = None,
        launched: TurnRecords | None = None,
    ) -> _Look:
        from sase.agent.cut_off import turn_is_gone

        running = running or read_turn_records(turn.turn_dir)
        is_gone = turn_is_gone(turn.turn_dir)
        if launched is None:
            launched = (
                running
                if turn.artifacts_dir == turn.turn_dir
                else read_turn_records(turn.artifacts_dir)
            )
        row = {} if self._own_pause else self._state.agent_row(turn.turn_dir)
        pause = self._reboot_pause(turn, row)
        own = pause["hijack_id"] if pause else self._own_pause
        stop, hijacked = self._stops(turn, running, launched, own)
        if running.is_command:
            return self._look_at_command(turn, running, row, stop, hijacked)
        started = _started(running, launched)
        start_saved, launch_undone = _saved_start(launched)
        hold = None
        if pause and pause["state"] == "held" and hijacked is False:
            from sase.reboot._pause_stop import check_paused_member

            try:
                hold = pause, check_paused_member(turn, pause, allow_promotion=True)
            except (OSError, ValueError, UnreadableRecord):
                _log.warning("Cannot verify the pause of %s", turn.turn_dir)
        carried = self._state.carried.get(turn.turn_dir)
        facts = {
            "key": turn.turn_dir,
            "work": "unknown" if running.has_other_owner else "agent",
            "remote": running.is_remote,
            "liveness": (
                "dead"
                if is_gone
                else self._liveness(
                    turn,
                    running,
                    hijacked=hijacked is True,
                    may_start=not running.ended and not started,
                )
            ),
            # A hijack also leaves a result, which only says that it happened.
            "finished": is_gone or _finished(running, hijacked, pause),
            "boot_id": running.boot_id,
            "stop_requested": True if launch_undone else stop,
            "pause": _pause(row, hijacked),
            "left_to_user": row.get("state") in {"held", "needs_you"}
            or (
                carried is not None and carried.agent["state"] in {"held", "needs_you"}
            ),
            "started": started,
            "start_saved": start_saved,
            "own_workspace": self._own_workspace(turn),
            "turn_phase": _turn_phase(running, launched),
            "finalizer_phase": _finalizer_phase(running),
        }
        return _Look(
            turn=self._with_newest_process(turn, running),
            name=running.text("name") or launched.text("name"),
            facts=facts,
            bead=_launch_bead(running, launched),
            hold=hold,
        )

    def _reboot_pause(self, turn: Turn, row: Mapping[str, Any]) -> _Json | None:
        """Match only the saved member, including a transfer still in progress."""
        from sase.agent.hijack.core import agent_hijack_provenance

        hold = row.get("hold") or {}
        origin = hold.get("restart_id") or row.get("pause_restart_id")
        if not origin or self._state.turns.get(turn.turn_dir) != turn:
            return None
        expected = hold.get("hijack_id") or pause_hijack_id(origin, turn.turn_dir)
        for record in self._hijacks or ():
            if (
                record.get("hijack_id") == expected
                and record.get("artifacts_dir") == turn.turn_dir
                and record.get("project_file") == turn.project_file
                and agent_hijack_provenance(record)["restart_id"] == origin
            ):
                return record
        return None

    def _look_at_command(
        self,
        turn: Turn,
        running: TurnRecords,
        row: Mapping[str, Any],
        stop: bool | None,
        hijacked: bool | None,
    ) -> _Look:
        from sase.agent.cut_off import turn_is_gone

        facts = command_facts(
            running, Path(turn.project_file).parent.name, live_procs=self._live_procs
        )
        is_gone = turn_is_gone(turn.turn_dir)
        facts |= {
            "key": turn.turn_dir,
            "remote": running.is_remote,
            "liveness": self._supervisor_liveness(running),
            "finished": is_gone or _any([running.ended, facts["finished"]]),
            "boot_id": running.boot_id,
            "stop_requested": _any([stop, facts["stop_requested"]]),
            "pause": _pause(row, hijacked),
            "left_to_user": row.get("state") in {"held", "needs_you"},
        }
        return _Look(
            turn=self._with_newest_process(turn, running),
            name=running.text("name"),
            facts=facts,
            bead=_launch_bead(running, running),
        )

    def _supervisor_liveness(self, running: TurnRecords) -> str:
        if running.boot_id is None:
            return "unknown"
        if running.boot_id != self._state.boot.boot_id:
            return "dead"
        if running.pid is None:
            return "unknown"
        return liveness_in_this_boot(running.pid, running.process_identity)

    def _with_newest_process(self, turn: Turn, running: TurnRecords) -> Turn:
        """Return *turn* with the process that an ended boot cut off last.

        A process of this boot replaced that one, and is not who to recover.
        The claim is the one from when the turn was first looked at.
        """
        if turn.claim is None:
            turn = replace(turn, claim=self._claim_row(turn))
        if running.boot_id in (None, self._state.boot.boot_id):
            return turn
        return replace(turn, pid=running.pid, process_identity=running.process_identity)

    # --- Its process and claim ----------------------------------------------

    def _liveness(
        self, turn: Turn, running: TurnRecords, *, hijacked: bool, may_start: bool
    ) -> str:
        pid, boot_id = running.pid, running.boot_id
        if pid is None or boot_id is None:
            return "unknown"
        if boot_id == self._state.boot.boot_id:
            return liveness_in_this_boot(pid, running.process_identity)
        row = self._claim_row(turn)
        claim = self._claim(turn)
        taken_over = row is None or (claim is not None and claim.pid != pid)
        if may_start and turn.claim is not None:
            # A start needs the very claim that the restart found. Somebody may
            # have released or pinned it since.
            taken_over = taken_over or row != turn.claim
        if taken_over and not hijacked:
            # A new owner changes the claim before it writes to the turn.
            return "unknown"
        return "dead"

    def _claim_row(self, turn: Turn) -> str | None:
        """Return the row of the claim, empty without one, or ``None`` if there is
        no telling which it is."""
        if self._project_claims(turn) is None:
            return None
        rows = [claim.to_line().strip() for claim in self._claims_of(turn)]
        return None if len(rows) > 1 else "".join(rows)

    def _own_workspace(self, turn: Turn) -> bool | None:
        if self._project_claims(turn) is None:
            return None
        claim = self._claim(turn)
        if (
            self._live_procs is not None
            and claim is not None
            and (
                claim.pinned or claim.pid != turn.pid or len(self._claims_of(turn)) != 1
            )
        ):
            return None
        return claim is not None and claim.workspace_num > 0

    def _claim(self, turn: Turn) -> WorkspaceClaim | None:
        """Return the claim of the launch, which later turns of it keep."""
        return next(iter(self._claims_of(turn)), None)

    def _claims_of(self, turn: Turn) -> list[WorkspaceClaim]:
        # Agents that wait without a workspace share slot 0. The time of the
        # launch tells them apart.
        timestamp = Path(turn.artifacts_dir).name
        return [
            claim
            for claim in self._project_claims(turn) or ()
            if claim.artifacts_timestamp == timestamp
        ]

    def _project_claims(self, turn: Turn) -> list[WorkspaceClaim] | None:
        project_file = turn.project_file
        if project_file not in self._claims:
            try:
                self._claims[project_file] = read_claims(project_file)
            except (OSError, ValueError):
                _log.warning("Cannot read the claims in %s", project_file)
                self._claims[project_file] = None
        return self._claims[project_file]

    # --- Whoever stopped it -------------------------------------------------

    def _stops(
        self, turn: Turn, running: TurnRecords, launched: TurnRecords, own: str | None
    ) -> tuple[bool | None, bool | None]:
        """Return whether somebody stopped the turn, and whether by a hijack."""
        stops: list[bool | None] = [False]
        hijacks = [self._is_in_custody(turn, running, own)]
        for records in dict.fromkeys((running.directory, launched.directory)):
            stopped, hijacked = _recorded_stops(Path(records), own)
            stops.append(stopped)
            hijacks.append(hijacked)
        return _any(stops), _any(hijacks)

    def _is_in_custody(
        self, turn: Turn, running: TurnRecords, own: str | None
    ) -> bool | None:
        """Return whether a hijack holds the turn or its session."""
        if self._hijacks is None:
            return None
        session = running.text("agent_session", "name")
        directories = {turn.turn_dir, turn.artifacts_dir}
        return any(
            str(Path(str(record.get("artifacts_dir") or "/")).resolve()) in directories
            or (
                session is not None
                and record.get("origin") != "reboot"
                and record.get("session") == session
                and record.get("project_file") == turn.project_file
            )
            for record in self._hijacks
            if record.get("hijack_id") != own
        )


def _read_hijacks() -> list[_Json] | None:
    from sase.agent.hijack.custody import ACTIVE_CUSTODY_STATES
    from sase.agent.hijack.ledger import require_active_records

    try:
        records = require_active_records()
    except (OSError, ValueError):
        _log.warning("Cannot read which agents are hijacked")
        return None
    return [
        record for record in records if record.get("state") in ACTIVE_CUSTODY_STATES
    ]


def _recorded_stops(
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


def _finished(
    running: TurnRecords, hijacked: bool | None, pause: _Json | None
) -> bool | None:
    if pause and running.ended:
        try:
            outcome = read_record(Path(running.directory, "done.json")).get("outcome")
        except UnreadableRecord:
            return None
        return bool(outcome and outcome != "hijacked")
    return False if hijacked else running.ended


def _pause(row: Mapping[str, Any], hijacked: bool | None) -> str:
    if hijacked:
        return "person"
    if hijacked is None or row.get("hold"):
        # Whoever pauses agents for a restart has to say what became of it.
        return "unknown"
    return "not_paused"


def liveness_in_this_boot(pid: int, process_identity: str) -> str:
    """Check that the PID still belongs to this process in the current boot."""
    from sase.agent.process_tree import process_is_running

    if not process_is_running(pid):
        return "dead"
    token = process_identity_token(pid)
    if not token:
        return "unknown"
    return "alive" if token == process_identity else "dead"


# --- How far it got ---------------------------------------------------------


def _started(running: TurnRecords, launched: TurnRecords) -> bool | None:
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


def _saved_start(launched: TurnRecords) -> tuple[bool | None, bool]:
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


def _turn_phase(running: TurnRecords, launched: TurnRecords) -> str | None:
    if _is_finishing(running) or _is_finishing(launched):
        return "finalizing"
    return running.text("lifecycle_phase")


def _finalizer_phase(running: TurnRecords) -> str | None:
    status = (running.meta or {}).get("finalizer_status")
    return first_text(status, "phase") if isinstance(status, Mapping) else None


# --- Its bead ---------------------------------------------------------------


def _launch_bead(running: TurnRecords, launched: TurnRecords) -> dict[str, str | None]:
    """Return what the turn recorded about the bead it was launched for.

    ``bead`` is that bead. The rest is what the cancel rule asks for.
    """
    from sase.bead.epic_rearm import epic_slot_identity

    def fact(*fields: str) -> str | None:
        return running.text(*fields) or launched.text(*fields)

    epic = epic_slot_identity(running.meta)
    launch_bead = fact("launch_bead_id")
    bead = fact("bead_id", "phase_bead_id") or (None if epic is None else epic[0])
    return {
        "bead": launch_bead or bead,
        "launch_bead_id": launch_bead,
        "launch_bead_close_event": fact("launch_bead_close_event"),
        "bead_id": bead,
        "epic_bead_id": fact("epic_bead_id"),
    }


def _add_canceled_beads(looks: Iterable[_Look], *, local_only: bool = False) -> None:
    """Say of each look whether a person canceled its bead."""
    from sase.agent.bead_cancel import cancel_stops_agents

    asks = cancel_stops_agents()
    by_project: dict[str, dict[str, _Look]] = {}
    for look in looks:
        look.facts["bead_canceled"] = False
        if asks and look.bead.get("bead"):
            project = Path(look.turn.project_file).parent.name
            by_project.setdefault(project, {})[look.turn.turn_dir] = look
    for project, asked in by_project.items():
        launches = {k: v.bead for k, v in asked.items()}
        if local_only:
            answers = _canceled_beads(project, launches, local_only=True)
        else:
            answers = _canceled_beads(project, launches)
        for key, look in asked.items():
            look.facts["bead_canceled"] = answers.get(key)


def _canceled_beads(
    project: str,
    launches: Mapping[str, Mapping[str, str | None]],
    *,
    local_only: bool = False,
) -> dict[str, bool | None]:
    """Return whether a cancel covers each launch. A missing one is unknown.

    This asks the local bead store only, so that it also works offline.
    """
    from sase.agent.bead_cancel import bead_cancel_facts, covering_cancels
    from sase.bead.store_locator import canonical_beads_dir_for_project
    from sase.bead.workspace import local_beads_dir_for_project

    try:
        locate = (
            local_beads_dir_for_project
            if local_only
            else canonical_beads_dir_for_project
        )
        beads_dir = locate(project)
        if beads_dir is None or not beads_dir.is_dir():
            return {}
        canceled = covering_cancels(beads_dir, launches)
        # The rule does not mind a bead that the store has never heard of.
        wanted = sorted({str(facts["bead"]) for facts in launches.values()})
        known = {fact["issue_id"] for fact in bead_cancel_facts(beads_dir, wanted)}
    except Exception:  # noqa: BLE001 - whatever went wrong, the answer is unknown.
        _log.warning("Cannot read the beads for a restart")
        return {}
    return {
        key: key in canceled
        for key, facts in launches.items()
        if key in canceled or facts["bead"] in known
    }


def _any(answers: Iterable[bool | None]) -> bool | None:
    """Return whether one of *answers* is yes, or ``None`` if that is unknown."""
    seen = set(answers)
    if True in seen:
        return True
    return None if None in seen else False


__all__ = [
    "JudgedTurn",
    "judge_live_turns",
    "judge_turns",
    "liveness_in_this_boot",
    "pause_facts",
    "pause_hijack_id",
    "read_claims",
    "turn_of_process",
]
