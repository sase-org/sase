"""The scan accounts for every agent that a restart cut off, exactly once.

The files, the artifact index, the store and the core's rules are real. Only the
boots and the clock are the test's.
"""

from __future__ import annotations

import os
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

import pytest

from sase.core import machine_restart_facade as facade
from sase.reboot import scan as scan_module
from sase.reboot import search as search_module
from sase.reboot.errors import RebootStateMoved, RebootStoreError
from sase.reboot.facts import judge_turns, turn_of_process
from sase.reboot.records import read_turn_records
from sase.reboot.scan import ScanResult
from tests._reboot_helpers import (
    PID,
    PROJECT,
    Agents,
    Machine,
    build_index,
    change_json,
    project_file_of,
    write_json,
)
from tests.workspace_provider.test_rescue._helpers import init_repo

STARTS = ("pending", "not_started")
WAS_WORKING = ("held", "working")


@pytest.fixture
def machine(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Machine:
    monkeypatch.setenv("SASE_HOME", str(tmp_path / ".sase"))
    # There is no bead store here. tests/test_reboot_facts.py has one.
    monkeypatch.setattr("sase.agent.bead_cancel.cancel_stops_agents", lambda: False)
    machine = Machine(monkeypatch)
    machine.restart("a")
    machine.now += 3600
    return machine


@pytest.fixture
def agents(machine: Machine, tmp_path: Path) -> Agents:
    agents = Agents(machine, tmp_path)
    init_repo(agents.workspace)
    return agents


def _start_launch(machine: Machine, key: Path, launch_id: str) -> None:
    machine.advance(
        {"event": "agent_starting", "key": str(key), "launch_id": launch_id}
    )


# --- Who is found -----------------------------------------------------------


@pytest.mark.parametrize("index", ["fresh", "none", "old", "broken"])
def test_every_interrupted_agent_is_found_once(
    machine: Machine, agents: Agents, index: str
) -> None:
    waiting = agents.waiting("waiting", epic_bead_id="proj-7")
    if index == "old":
        # It never hears of the others.
        build_index()
    agents.agent(
        "queued",
        files={"waiting.json": {"slot_requested_at": "2027-01-15T12:00:00+00:00"}},
        lifecycle_phase="waiting",
        wait_completed_at="2027-01-15T11:00:00+00:00",
        workspace=13,
    )
    agents.waiting("released", workspace=0)
    write_json(agents.waiting("released-too", workspace=0) / "ready.json", {})
    agents.agent("admitted-next", lifecycle_phase="waiting", workspace=14)
    agents.waiting("at-home", project="home", workspace=None)
    agents.working("working", workspace=15)
    agents.working("committing", workspace=16, lifecycle_phase="finalizing")
    agents.working("homeless", project="home", workspace=None)
    if index == "fresh":
        build_index()
    elif index == "broken":
        from sase.core.agent_scan_facade import default_agent_artifact_index_path

        default_agent_artifact_index_path().write_bytes(b"not a database")

    machine.boot("b")
    result = machine.scan()

    assert (result.complete, result.decided, result.unfinished) == (True, 9, ())
    assert machine.outcomes() == {
        "waiting": STARTS,
        "queued": STARTS,
        "released": STARTS,
        "released-too": STARTS,
        "admitted-next": STARTS,
        "at-home": STARTS,
        "working": WAS_WORKING,
        "committing": ("held", "finishing"),
        "homeless": ("needs_you", "no_workspace"),
    }
    state = machine.state()
    assert state.unhandled_boot_ids == () and state.scan_position == {}
    turn = state.turns[str(waiting)]
    assert turn.artifacts_dir == turn.turn_dir == str(waiting)
    assert (turn.project_file, turn.epic_id) == (
        str(project_file_of(waiting)),
        "proj-7",
    )
    assert (turn.pid, turn.process_identity) == (PID, "a:1001")
    # Nothing is left to do for a second pass.
    again = machine.scan()
    assert (again.complete, again.decided) == (True, 0)
    assert machine.state() == state


def test_agents_that_this_restart_did_not_cut_off_are_not_listed(
    machine: Machine, agents: Agents
) -> None:
    agents.waiting("old-casualty", process_identity="long-ago:5")
    agents.waiting("elsewhere", process_identity="x:5", imported_source_owner="me.mac")
    write_json(agents.working("finished") / "done.json", {"outcome": "completed"})
    agents.working("exited", stopped_at="2027-01-15T12:00:00+00:00")
    agents.working("gate", agent_session_role="gate", turn_kind="gate")
    agents.working("command", agent_session_role="monitor", process_identity=None)
    machine.boot("b")
    # Both of these ran after the restart. One of them already ended.
    agents.waiting("this-boot", pid=2**22 + 1)
    write_json(agents.agent("launching-now") / "agent_meta.json", {})

    result = machine.scan()

    assert (result.complete, result.decided) == (True, 0)
    assert machine.rows() == {}
    assert machine.state().unhandled_boot_ids == ()


def test_the_first_boot_recovers_nobody(machine: Machine, agents: Agents) -> None:
    agents.waiting("waiting")
    machine.store.path.unlink()

    result = machine.scan()

    assert (result.complete, result.decided) == (True, 0)
    assert machine.state().record is None


def test_a_boot_that_the_service_never_saw_stays_down(
    machine: Machine, agents: Agents
) -> None:
    agents.waiting("seen")
    machine.boot("unseen")
    agents.waiting("unseen", workspace=13)
    machine.boot("c")

    assert machine.scan().complete
    assert machine.outcomes() == {"seen": STARTS}


@pytest.mark.parametrize("launch_ended", [False, True])
@pytest.mark.parametrize("index", [True, False])
def test_a_later_turn_of_the_same_process_counts_as_the_running_one(
    machine: Machine, agents: Agents, launch_ended: bool, index: bool
) -> None:
    launched = agents.working("root", lifecycle_phase="handoff")
    process = read_turn_records(launched).process_identity
    follow_up = {
        "process_identity": process,
        "parent_timestamp": launched.name,
        "launched": False,
    }
    agents.working("root--plan", lifecycle_phase="handoff", **follow_up)
    running = agents.working("root--code", **follow_up)
    if launch_ended:
        write_json(launched / "done.json", {"outcome": "completed"})
    if index:
        build_index()
    machine.boot("b")

    assert machine.scan().complete

    assert machine.outcomes() == {"root--code": WAS_WORKING}
    [turn] = machine.state().turns.values()
    assert (turn.turn_dir, turn.artifacts_dir) == (str(running), str(launched))


def test_a_process_whose_last_turn_ended_was_not_cut_off(
    machine: Machine, agents: Agents
) -> None:
    launched = agents.working("root", lifecycle_phase="handoff")
    last = agents.working(
        "root--code",
        process_identity=read_turn_records(launched).process_identity,
        parent_timestamp=launched.name,
        launched=False,
    )
    write_json(last / "done.json", {"outcome": "completed"})
    build_index()
    machine.boot("b")

    assert machine.scan().complete
    assert machine.outcomes() == {"root--code": ("left_alone", "finished")}


def test_a_power_cut_leaves_agents_that_only_the_user_can_judge(
    machine: Machine, agents: Agents
) -> None:
    damaged = agents.waiting("damaged")
    (damaged / "agent_meta.json").write_text("", encoding="utf-8")
    # Its runner was created and never got to say anything.
    silent = agents.agent("silent", workspace=13)
    (silent / "agent_meta.json").unlink()
    for directory in (damaged, silent):
        agents.touch(directory)
    machine.boot("b")

    assert machine.scan().complete
    assert machine.outcomes() == {
        str(damaged): ("needs_you", "missing_fact"),
        str(silent): ("needs_you", "missing_fact"),
    }


def test_a_note_leads_to_an_agent_without_a_claim_or_an_index(
    machine: Machine, agents: Agents, monkeypatch: pytest.MonkeyPatch
) -> None:
    from sase.agent.cut_off import CutOffRun, save_cut_off_note

    turn = agents.waiting("noted", workspace=None)
    note = CutOffRun(str(project_file_of(turn)), str(turn), str(turn), pid=PID)
    assert save_cut_off_note(note)
    monkeypatch.setattr(search_module, "_dirs_on_disk", list)
    machine.boot("b")

    assert machine.scan().complete
    assert machine.outcomes() == {"noted": STARTS}


# --- Interruptions ----------------------------------------------------------


def test_a_scan_without_time_goes_on_until_everybody_is_decided(
    machine: Machine, agents: Agents, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(search_module, "_ROWS_AT_ONCE", 2)
    monkeypatch.setattr(scan_module, "_TURNS_AT_ONCE", 2)
    names = [f"w{number}" for number in range(7)]
    for number, name in enumerate(names):
        agents.waiting(name, workspace=20 + number)
        if number == 3:
            build_index()
    machine.boot("b")

    results: list[ScanResult] = []
    while not (results and results[-1].complete):
        results.append(machine.scan(seconds=0))
        assert len(results) < 30
        state = machine.state()
        assert (state.unhandled_boot_ids == ()) == results[-1].complete
        assert bool(results[-1].unfinished) != results[-1].complete

    assert len(results) > 5
    assert sum(result.decided for result in results) == len(names)
    assert machine.outcomes() == dict.fromkeys(names, STARTS)


def test_a_crash_between_two_writes_decides_nobody_twice(
    machine: Machine, agents: Agents, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(scan_module, "_TURNS_AT_ONCE", 1)
    for number in range(4):
        agents.waiting(f"w{number}", workspace=20 + number)
    machine.restart("b")
    really_replace = os.replace
    writes = 0

    def die(source: Path, target: Path) -> None:
        nonlocal writes
        if Path(target) == machine.store.path:
            writes += 1
            if writes == 4:
                raise SystemExit("power cut")
        really_replace(source, target)

    with monkeypatch.context() as patch:
        patch.setattr("os.replace", die)
        with pytest.raises(SystemExit):
            machine.scan()
    before = machine.rows()
    assert len(before) == 2 and machine.state().unhandled_boot_ids == ("a",)

    result = machine.scan()
    assert (result.complete, result.decided) == (True, 2)
    after = machine.rows()
    assert len(after) == 4 and all(after[name] == before[name] for name in before)


def test_scans_that_run_together_decide_once(machine: Machine, agents: Agents) -> None:
    for number in range(5):
        agents.waiting(f"w{number}", workspace=20 + number)
    machine.boot("b")

    def scan(_: int) -> int:
        try:
            return machine.scan().decided
        except RebootStateMoved:
            return 0

    with ThreadPoolExecutor(6) as pool:
        decided = sum(pool.map(scan, range(6)))
    assert machine.scan().complete
    assert decided <= 5 and len(machine.rows()) == 5
    record = machine.state().record
    # One revision for each decision, after the one that opened the record.
    assert record is not None and record["revision"] == 1 + 5


def test_what_cannot_be_looked_at_keeps_the_boot_open(
    machine: Machine, agents: Agents
) -> None:
    project_file = project_file_of(agents.waiting("waiting"))
    at_home = agents.waiting("at-home", project="home", workspace=None)
    claims = project_file.read_bytes()
    project_file.unlink()
    project_file.mkdir()
    machine.boot("b")

    result = machine.scan()

    assert not result.complete
    assert result.unfinished[0].startswith(
        f"cannot look at the workspace claims of {PROJECT}: "
    )
    assert machine.state().unhandled_boot_ids == ("a",)
    outcomes = {"waiting": ("needs_you", "missing_fact"), "at-home": STARTS}
    assert machine.outcomes() == outcomes

    # A later look must not touch an agent that is already on its way.
    _start_launch(machine, at_home, "launch-1")
    rows = machine.rows()
    assert rows["at-home"]["state"] == "starting"
    assert not machine.scan().complete
    assert machine.rows() == rows

    project_file.rmdir()
    project_file.write_bytes(claims)
    result = machine.scan()
    assert (result.complete, result.decided) == (True, 0)
    assert machine.rows() == rows
    assert machine.state().unhandled_boot_ids == ()


def test_a_store_that_is_of_no_use_decides_nothing(
    machine: Machine, agents: Agents
) -> None:
    agents.waiting("waiting")
    machine.store.path.write_text("{", encoding="utf-8")
    machine.boot("b")
    with pytest.raises(RebootStoreError):
        machine.scan()
    assert machine.store.path.read_text(encoding="utf-8") == "{"


# --- Restarts that follow each other ----------------------------------------


def test_agents_that_wait_for_their_return_are_judged_again(
    machine: Machine, agents: Agents
) -> None:
    waiting = agents.waiting("waiting")
    agents.working("working", workspace=13)
    stopped = agents.waiting("stopped-since", workspace=14)
    machine.boot("b")
    assert machine.scan().complete
    from sase.agent._user_kill_intent import write_user_kill_intent

    write_user_kill_intent(stopped, pid=PID, source="user")
    machine.boot("c")

    assert machine.scan().complete

    assert machine.outcomes() == {
        "waiting": STARTS,
        # Nobody has continued it, so it stays on hold.
        "working": WAS_WORKING,
        "stopped-since": ("left_alone", "stop_requested"),
    }
    assert machine.state().turns[str(waiting)].process_identity == "a:1001"
    assert machine.state().carried == {}


def test_an_agent_on_hold_is_never_started_by_the_next_restart(
    machine: Machine, agents: Agents
) -> None:
    agents.waiting("waiting")
    machine.boot("b")
    assert machine.scan().complete
    # Too soon after a recovery, so everything is held once.
    agents.waiting("waiting-too", workspace=13)
    machine.boot("c", after=60)
    assert machine.scan().complete
    held = ("held", "repeated_restart")
    assert machine.outcomes() == {"waiting": held, "waiting-too": held}

    machine.boot("d")
    assert machine.scan().complete
    left = ("held", "left_to_user")
    assert machine.outcomes() == {"waiting": left, "waiting-too": left}
    assert machine.rows()["waiting"]["how"] == "start"


def test_an_interrupted_launch_is_not_decided_before_it_is_understood(
    machine: Machine, agents: Agents
) -> None:
    unclear = agents.waiting("unclear")
    took_over = agents.waiting("took-over", workspace=13)
    machine.boot("b")
    assert machine.scan().complete
    _start_launch(machine, unclear, "launch-1")
    _start_launch(machine, took_over, "launch-2")
    # This runner came up and waited again. Only the note of that is missing.
    change_json(
        took_over / "agent_meta.json", lambda meta: meta.update(process_identity="b:9")
    )
    agents.touch(took_over)
    machine.boot("c")

    result = machine.scan()

    assert result.unfinished == (
        "unclear was being started again when the machine went down",
    )
    assert machine.state().unhandled_boot_ids == ("b",)
    assert machine.outcomes() == {"took-over": STARTS}
    assert machine.state().turns[str(took_over)].process_identity == "b:9"
    assert machine.state().carried[str(unclear)].agent["launch_id"] == "launch-1"
    # It does not search again for that.
    assert machine.state().scan_position["stage"] == "done"


@pytest.mark.parametrize("went_on", [False, True])
def test_agents_that_a_planned_restart_listed_are_decided(
    machine: Machine, agents: Agents, went_on: bool
) -> None:
    waiting = agents.waiting("waiting")
    listed = agents.working("root", workspace=13)
    turns = [turn_of_process([read_turn_records(path)]) for path in (waiting, listed)]
    record = facade.begin_planned_restart(
        restart_id="planned", host="athena", boot_id="a", at=machine.now, previous=None
    )
    with machine.store.change(None) as change:
        change.begin_restart(record)
    facts: list[dict[str, Any]] = [
        {"key": turn.turn_dir, "work": "agent", "remote": False} for turn in turns
    ]
    events = [
        {"event": "agent_listed", "verdict": verdict, "name": name}
        for verdict, name in zip(
            facade.judge_before_restart(facts), ("waiting", "root"), strict=True
        )
    ]
    with machine.store.change("planned") as change:
        change.advance(events, turns=turns)
    if went_on:
        agents.working(
            "root--code",
            workspace=13,
            process_identity=turns[1].process_identity,
            parent_timestamp=listed.name,
            launched=False,
        )
    machine.boot("b")

    assert machine.scan().complete

    root = ("left_alone", "finished") if went_on else WAS_WORKING
    expected = {"waiting": STARTS, "root": root}
    if went_on:
        expected["root--code"] = WAS_WORKING
    assert machine.outcomes() == expected


def test_a_verdict_can_be_asked_for_again_before_a_launch(
    machine: Machine, agents: Agents
) -> None:
    waiting = agents.waiting("waiting")
    machine.boot("b")
    assert machine.scan().complete
    state = machine.state()
    saved = machine.store.path.read_bytes()

    [judged] = judge_turns(state, state.turns.values())
    assert (judged.name, judged.verdict["verdict"]) == ("waiting", "start")
    write_json(waiting / "done.json", {"outcome": "killed"})
    [judged] = judge_turns(state, state.turns.values())
    assert judged.verdict["verdict"] == "unchanged"
    assert machine.store.path.read_bytes() == saved
