"""Read one turn as it is now, with what its machine knows about it.

This joins the turn's own files with its workspace claim, the hijacks and the
process table. :mod:`sase.reboot.facts` asks the core about what it finds.
"""

from __future__ import annotations

import logging
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, replace
from pathlib import Path
from typing import TYPE_CHECKING, Any

from sase.core.process_identity import process_identity_token
from sase.reboot._turn_files import (
    finalizer_phase,
    finished,
    launch_bead,
    recorded_stops,
    saved_start,
    started,
    turn_phase,
)
from sase.reboot.commands import command_facts
from sase.reboot.records import TurnRecords, UnreadableRecord, read_turn_records
from sase.reboot.state import RebootState, Turn

if TYPE_CHECKING:
    from sase.procs.models import Proc
    from sase.running_field import WorkspaceClaim

_log = logging.getLogger(__name__)

_Json = dict[str, Any]


def pause_hijack_id(restart_id: str, key: str) -> str:
    """The reservation ID survives a crash before the hold reaches the restart."""
    from sase.agent.hijack.ledger import target_key_for

    return "reboot-" + target_key_for(restart_id, key)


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
class Look:
    turn: Turn
    name: str | None
    facts: _Json
    bead: Mapping[str, str | None]
    hold: tuple[_Json, str] | None = None


class Reader:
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
    ) -> Look:
        from sase.agent.cut_off import turn_is_gone

        running = running or read_turn_records(turn.turn_dir)
        if (gate := _look_at_gate(turn, running)) is not None:
            return gate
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
        if self._live_procs is not None and running.is_settling_command:
            return self._look_at_settling_command(
                turn, running, row, stop, hijacked, is_gone=is_gone
            )
        has_started = started(running, launched)
        start_saved, launch_undone = saved_start(launched)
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
                    may_start=not running.ended and not has_started,
                )
            ),
            # A hijack also leaves a result, which only says that it happened.
            "finished": is_gone or finished(running, hijacked, pause),
            "boot_id": running.boot_id,
            "stop_requested": True if launch_undone else stop,
            "pause": _pause(row, hijacked),
            "left_to_user": row.get("state") in {"held", "needs_you"}
            or (
                carried is not None and carried.agent["state"] in {"held", "needs_you"}
            ),
            "started": has_started,
            "start_saved": start_saved,
            "own_workspace": self._own_workspace(turn),
            "turn_phase": turn_phase(running, launched),
            "finalizer_phase": finalizer_phase(running),
        }
        return Look(
            turn=self._with_newest_process(turn, running),
            name=running.text("name") or launched.text("name"),
            facts=facts,
            bead=launch_bead(running, launched),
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
    ) -> Look:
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
        return Look(
            turn=self._with_newest_process(turn, running),
            name=running.text("name"),
            facts=facts,
            bead=launch_bead(running, running),
        )

    def _look_at_settling_command(
        self,
        turn: Turn,
        running: TurnRecords,
        row: Mapping[str, Any],
        stop: bool | None,
        hijacked: bool | None,
        *,
        is_gone: bool,
    ) -> Look:
        facts = {
            "key": turn.turn_dir,
            "work": "agent",
            "remote": running.is_remote,
            "liveness": "dead" if is_gone else self._supervisor_liveness(running),
            "finished": is_gone or running.ended,
            "boot_id": running.boot_id,
            "stop_requested": stop,
            "pause": _pause(row, hijacked),
            "left_to_user": row.get("state") in {"held", "needs_you"},
            "started": True,
            "turn_phase": "finalizing",
        }
        return Look(
            turn=self._with_newest_process(turn, running),
            name=running.text("name"),
            facts=facts,
            bead=launch_bead(running, running),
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
            stopped, hijacked = recorded_stops(Path(records), own)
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


def _look_at_gate(turn: Turn, running: TurnRecords) -> Look | None:
    """Look at an approval or a question that is open or over.

    Neither has a process to lose. One that is being carried out does, and whoever
    does that is not known here.
    """
    if running.is_question:
        facts: _Json = {"work": "question"}
    elif running.is_gate and running.ended:
        facts = {"work": "agent", "liveness": "dead", "finished": True}
    else:
        return None
    facts |= {"key": turn.turn_dir, "remote": running.is_remote}
    return Look(turn, running.text("name"), facts, {})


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


def _any(answers: Iterable[bool | None]) -> bool | None:
    """Return whether one of *answers* is yes, or ``None`` if that is unknown."""
    seen = set(answers)
    if True in seen:
        return True
    return None if None in seen else False
