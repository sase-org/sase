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
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal

from sase.core.machine_restart_facade import (
    advance_restart,
    judge_after_restart,
    judge_before_restart,
    judge_restart_hold,
)
from sase.reboot._facts_reader import (
    Look,
    Reader,
    liveness_in_this_boot,
    pause_hijack_id,
    read_claims,
)
from sase.reboot._turn_files import launch_bead
from sase.reboot.records import TurnRecords
from sase.reboot.state import RebootState, Turn

if TYPE_CHECKING:
    from sase.procs.models import Proc
    from sase.running_field import WorkspaceClaim

_log = logging.getLogger(__name__)

_Json = dict[str, Any]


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
        bead_id=launch_bead(running, launched)["bead"],
        epic_id=None if epic is None else epic[0],
    )


def judge_live_turns(
    state: RebootState,
    processes: Iterable[Sequence[TurnRecords]],
    claims: dict[str, list[WorkspaceClaim] | None],
    procs: Mapping[str, Proc],
) -> list[JudgedTurn]:
    """Judge a single live inventory, with its launch and claim observations."""
    reader = Reader(state, claims=claims, live_procs=procs)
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
            looks.append(Look(turn, running.text("name"), facts, {}))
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
    reader = Reader(state)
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


def pause_facts(state: RebootState, turn: Turn, hijack_id: str | None) -> _Json:
    """Read stop and cancellation facts, excluding this exact pause's own effects.

    A pausing row isn't evidence of a competing stop. A personal hijack, even
    of a different member of the same session, still is.
    """
    reader = Reader(state, own_pause=hijack_id)
    look = reader.look_at(turn)
    _add_canceled_beads([look])
    return look.facts


def _add_canceled_beads(looks: Iterable[Look], *, local_only: bool = False) -> None:
    """Say of each look whether a person canceled its bead."""
    from sase.agent.bead_cancel import cancel_stops_agents

    asks = cancel_stops_agents()
    by_project: dict[str, dict[str, Look]] = {}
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
