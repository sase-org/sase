"""Asking about one exact turn again, right before something is done to it."""

from __future__ import annotations

from pathlib import Path

import pytest

from sase.agent.bead_stop import find_targets, recheck_target
from sase.agent.bead_stop.targets import TurnTarget
from sase.agent.launch_bead import LAUNCH_BEAD_CLOSE_EVENT_FIELD
from sase.core.paths import sase_projects_dir
from tests._bead_cancel_helpers import (
    PROJECT,
    CancelWorld,
    cancel_world,  # noqa: F401 (registers the world fixture)
)
from tests._bead_stop_helpers import (
    RUNNING,
    LiveProcess,
    age,
    claim,
    finish,
    gate_turn,
    index_turns,
    live_process,  # noqa: F401 (registers the process fixture)
    update_meta,
    write_marker,
)


def only_target(bead_id: str) -> TurnTarget:
    [target] = find_targets(PROJECT, [bead_id]).targets
    return target


def verdict(target: TurnTarget) -> tuple[str, str | None]:
    """Return the fresh verdict on a target that is still the same turn."""
    again = recheck_target(target)
    assert again.status == "current", again.reason
    assert again.target is not None
    return again.target.verdict.kind, again.target.verdict.reason


@pytest.fixture(name="task")
def canceled_task(world: CancelWorld) -> str:
    return world.task()


@pytest.fixture(name="working")
def working_target(world: CancelWorld, process: LiveProcess, task: str) -> TurnTarget:
    """Return a turn that was at work when *task* was canceled."""
    worker = process()
    turn = world.turn(task, **worker, **RUNNING)
    claim(turn, 7, worker["pid"])
    world.cancel(task)
    return only_target(task)


def test_an_unchanged_turn_still_has_to_stop(working: TurnTarget) -> None:
    identity = working.turn.identity
    assert identity.pid and identity.process_identity
    assert identity.claim == (
        7,
        "ace(run)",
        PROJECT,
        identity.pid,
        identity.timestamp,
    )
    again = recheck_target(working)
    assert (again.status, again.target) == ("current", working)


def test_a_turn_that_began_to_finish_meanwhile_may(working: TurnTarget) -> None:
    turn = working.turn.identity.artifacts_dir
    update_meta(turn, lifecycle_phase="finalizing")
    assert verdict(working) == ("let_finish", None)
    finish(turn)
    assert verdict(working) == ("leave_alone", "settled")


def test_a_turn_that_ended_and_gave_its_claim_back_is_still_itself(
    working: TurnTarget,
) -> None:
    finish(working.turn.identity.artifacts_dir)
    (sase_projects_dir() / PROJECT / f"{PROJECT}.sase").unlink()
    assert verdict(working) == ("leave_alone", "settled")


def test_a_person_can_take_the_turn_over_first(working: TurnTarget) -> None:
    write_marker(
        working.turn.identity.artifacts_dir,
        ".sase_user_kill_pending",
        {"mode": "hijack"},
    )
    assert verdict(working) == ("leave_alone", "hijacked")


def test_a_reopened_bead_stops_nobody_until_it_is_canceled_again(
    world: CancelWorld, task: str, working: TurnTarget
) -> None:
    world.store.open(task)
    assert verdict(working) == ("not_covered", None)

    event = world.cancel(task)
    again = recheck_target(working).target
    assert again is not None and again.verdict.kind == "stop"
    assert again.verdict.close_event_id == event != working.verdict.close_event_id


def test_a_person_can_accept_the_cancel_for_a_turn(working: TurnTarget) -> None:
    update_meta(
        working.turn.identity.artifacts_dir,
        **{LAUNCH_BEAD_CLOSE_EVENT_FIELD: working.verdict.close_event_id},
    )
    assert verdict(working) == ("leave_alone", "launched_after_cancel")


def test_another_process_in_the_same_directory_is_another_occupant(
    working: TurnTarget, process: LiveProcess
) -> None:
    update_meta(working.turn.identity.artifacts_dir, **process())
    assert recheck_target(working).status == "replaced"


def test_a_recycled_pid_is_another_occupant(working: TurnTarget) -> None:
    update_meta(working.turn.identity.artifacts_dir, process_identity="boot:1")
    assert recheck_target(working).status == "replaced"


def test_a_claim_that_moved_is_another_occupant(
    working: TurnTarget, process: LiveProcess
) -> None:
    (sase_projects_dir() / PROJECT / f"{PROJECT}.sase").unlink()
    claim(working.turn.identity.artifacts_dir, 8, process()["pid"])
    assert recheck_target(working).status == "replaced"


def test_a_later_turn_in_the_same_process_takes_over(
    world: CancelWorld, task: str, working: TurnTarget
) -> None:
    identity = working.turn.identity
    world.turn(task, name="unrelated", pid=2**22 + 1)
    assert recheck_target(working).status == "current"

    later = world.turn(
        task, pid=identity.pid, process_identity=identity.process_identity, **RUNNING
    )

    assert recheck_target(working).status == "replaced"
    targets = find_targets(PROJECT, [task]).targets
    [occupant] = [target for target in targets if target.verdict.kind == "stop"]
    assert occupant.turn.identity.artifacts_dir == later


def test_a_new_turn_with_the_same_name_is_never_the_target(
    world: CancelWorld, task: str, working: TurnTarget, process: LiveProcess
) -> None:
    finish(working.turn.identity.artifacts_dir)
    world.turn(task, name=working.turn.name, **process(), **RUNNING)
    assert verdict(working) == ("leave_alone", "settled")


def test_another_gate_in_the_directory_is_another_occupant(world: CancelWorld) -> None:
    task = world.task()
    gate = gate_turn(world, task, "pending")
    world.cancel(task)
    target = only_target(task)
    assert target.turn.identity.gate_id == "gate-1"

    update_meta(gate, gate_id="gate-2")
    assert recheck_target(target).status == "replaced"


def test_an_older_clan_is_asked_about_as_a_whole_again(
    world: CancelWorld, process: LiveProcess
) -> None:
    task, other = world.task(), world.task()
    clan = {"agent_clan": "research", "agent_clan_generation": "g1"}
    witness = finish(world.turn(bead_id=task, **clan))
    age(witness, days=90)
    member = world.turn(**clan, **process(), **RUNNING)
    index_turns()
    world.cancel(task)
    targets = find_targets(PROJECT, [task]).targets
    [target] = [item for item in targets if item.turn.identity.artifacts_dir == member]
    assert target.witnesses == (witness,)

    assert verdict(target) == ("stop", None)
    update_meta(witness, bead_id=other)
    assert verdict(target) == ("not_covered", None)


@pytest.mark.parametrize("lost", ["store", "setting", "marker", "claims"])
def test_a_turn_that_cannot_be_checked_may_not_be_touched(
    world: CancelWorld, working: TurnTarget, lost: str
) -> None:
    if lost == "store":
        events = Path(working.beads_dir) / "events"
        for stream in events.rglob("*.jsonl"):
            stream.write_text("not an event\n", encoding="utf-8")
    elif lost == "setting":
        world.stops_agents(False)
    elif lost == "marker":
        meta = Path(working.turn.identity.artifacts_dir) / "agent_meta.json"
        meta.write_text("{", encoding="utf-8")
    else:
        project_file = sase_projects_dir() / PROJECT / f"{PROJECT}.sase"
        project_file.unlink()
        project_file.mkdir()

    again = recheck_target(working)

    assert (again.status, again.target) == ("unknown", None)
    assert again.reason
