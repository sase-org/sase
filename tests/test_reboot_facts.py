"""Each piece of evidence about a cut-off agent leads to the right verdict.

The bead store, the hijack ledger, the start files and the core's rules are
real. Whatever cannot be read must leave the agent to the user.
"""

from __future__ import annotations

import os
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from sase.agent._user_kill_intent import user_kill_intent_path, write_user_kill_intent
from sase.agent.hijack.ledger import (
    create_record,
    hijack_record_path,
    new_requested_record,
)
from sase.agent.runner_start import RUNNER_START_FILENAME, undo_runner_start
from sase.bead.changes.origin import BeadEventOrigin
from sase.core.process_identity import process_identity_token
from sase.reboot.facts import judge_turns, turn_of_process
from sase.reboot.records import read_turn_records
from tests._bead_cancel_helpers import (
    CancelWorld,
    cancel_world,  # noqa: F401 (registers the world fixture)
)
from tests._reboot_helpers import (
    PID,
    Agents,
    Machine,
    change_json,
    project_file_of,
    write_json,
)

Damage = Callable[[Path], object]

START = ("start", "not_started", None)
STOPPED = ("stay_stopped", "stop_requested", None)
HIJACKED = ("stay_stopped", "paused_by_person", None)
CANCELED = ("stay_stopped", "bead_canceled", None)
WORKING = ("hold", "working", None)
FINISHING = ("hold", "finishing", None)


def missing(fact: str) -> tuple[str, str, str]:
    return ("needs_user", "missing_fact", fact)


@pytest.fixture
def machine(world: CancelWorld, monkeypatch: pytest.MonkeyPatch) -> Machine:  # noqa: F811
    machine = Machine(monkeypatch)
    machine.restart("a")
    machine.now += 3600
    return machine


@pytest.fixture
def agents(machine: Machine, tmp_path: Path) -> Agents:
    return Agents(machine, tmp_path)


def _verdict(machine: Machine, *turns: Path) -> tuple[str, str, str | None]:
    """Judge the turns of one process, in the order in which it ran them."""
    turn = turn_of_process([read_turn_records(path) for path in turns])
    [judged] = judge_turns(machine.state(), [turn])
    verdict = judged.verdict
    return verdict["verdict"], verdict["reason"], verdict["missing_fact"]


def _damaged(name: str) -> Damage:
    return lambda turn: (turn / name).write_text("", encoding="utf-8")


def _meta(**changes: Any) -> Damage:
    def change(turn: Path) -> None:
        change_json(turn / "agent_meta.json", lambda meta: meta.update(changes))

    return change


def _wait(**changes: Any) -> Damage:
    def change(turn: Path) -> None:
        change_json(turn / "waiting.json", lambda wait: wait.update(changes))

    return change


def _drop_claims(turn: Path) -> None:
    project_file_of(turn).write_text("NAME: proj\n", encoding="utf-8")


def _break_claims(turn: Path) -> None:
    project_file_of(turn).write_bytes(b"\xff\xfe")


# --- An agent that waited ---------------------------------------------------


def _ask_to_stop(turn: Path) -> None:
    write_user_kill_intent(turn, pid=PID, source="user")


def _ask_to_hijack(turn: Path) -> None:
    write_user_kill_intent(turn, pid=PID, source="user", mode="hijack", hijack_id="h")


def _was_hijacked(turn: Path) -> None:
    write_json(turn / "done.json", {"outcome": "hijacked"})


def _was_retrying(turn: Path) -> None:
    write_json(turn / "retry_state.json", {"status": "waiting", "retry_count": 1})


def _forget_the_wait(turn: Path) -> None:
    (turn / "waiting.json").unlink()
    _meta(lifecycle_phase=None)(turn)


def _forget_how_to_start(turn: Path) -> None:
    (turn / RUNNER_START_FILENAME).unlink()


def _change_the_prompt(turn: Path) -> None:
    (turn / "submitted_prompt.md").write_text("Do something else", encoding="utf-8")


@pytest.mark.parametrize(
    ("damage", "expected"),
    [
        pytest.param(lambda turn: None, START, id="untouched"),
        pytest.param(_meta(lifecycle_phase=None), START, id="only the wait shows it"),
        pytest.param(_ask_to_stop, STOPPED, id="stopped"),
        pytest.param(undo_runner_start, STOPPED, id="launch undone"),
        pytest.param(_wait(withdrawn_by_bead_cancel="x"), STOPPED, id="withdrawn"),
        pytest.param(
            lambda turn: user_kill_intent_path(turn).write_text(""),
            missing("pause"),
            id="stop unreadable",
        ),
        pytest.param(_ask_to_hijack, HIJACKED, id="hijack begun"),
        pytest.param(_was_hijacked, HIJACKED, id="hijacked"),
        pytest.param(_wait(cancelled_by_hijack=True), HIJACKED, id="wait hijacked"),
        pytest.param(_was_retrying, WORKING, id="between attempts"),
        pytest.param(_meta(run_started_at="2027"), WORKING, id="admitted"),
        pytest.param(
            _meta(lifecycle_phases=[{"phase": "provider_running"}]),
            WORKING,
            id="worked before",
        ),
        pytest.param(_forget_the_wait, missing("started"), id="no sign of a wait"),
        pytest.param(_damaged("waiting.json"), missing("start_saved"), id="wait lost"),
        pytest.param(_forget_how_to_start, missing("start_saved"), id="start lost"),
        pytest.param(_change_the_prompt, missing("start_saved"), id="other prompt"),
        pytest.param(
            _meta(runner_start_id="other"), missing("start_saved"), id="other launch"
        ),
        pytest.param(_damaged("agent_meta.json"), missing("remote"), id="all lost"),
        pytest.param(_meta(process_identity=None), missing("liveness"), id="nobody"),
        pytest.param(_break_claims, missing("liveness"), id="claims unreadable"),
        pytest.param(
            _meta(imported_source_owner="me.mac"),
            ("unchanged", "remote", None),
            id="elsewhere",
        ),
        pytest.param(
            _meta(process_identity="long-ago:5"),
            ("stay_stopped", "earlier_restart", None),
            id="old casualty",
        ),
        pytest.param(
            _meta(stopped_at="2027"), ("unchanged", "finished", None), id="exited"
        ),
    ],
)
def test_evidence_about_a_waiting_agent(
    machine: Machine,
    agents: Agents,
    damage: Damage,
    expected: tuple[str, str, str | None],
) -> None:
    turn = agents.waiting("waiting")
    damage(turn)
    machine.restart("b")

    assert _verdict(machine, turn) == expected


def test_an_agent_from_before_start_files_is_named_as_such(
    machine: Machine, agents: Agents
) -> None:
    turn = agents.waiting("legacy", saved_start=False)
    machine.restart("b")
    assert _verdict(machine, turn) == ("needs_user", "no_saved_start", None)


def test_a_file_that_may_not_be_read_is_not_a_missing_one(
    machine: Machine, agents: Agents
) -> None:
    turn = agents.waiting("waiting", saved_start=False)
    (turn / RUNNER_START_FILENAME).mkdir()
    machine.restart("b")
    assert _verdict(machine, turn) == missing("start_saved")


# --- An agent that worked ---------------------------------------------------


def _is_finishing(turn: Path) -> None:
    write_json(
        turn / ".sase_turn_finishing.json",
        {"pid": PID, "process_identity": read_turn_records(turn).process_identity},
    )


@pytest.mark.parametrize(
    ("damage", "expected"),
    [
        pytest.param(lambda turn: None, WORKING, id="working"),
        pytest.param(_is_finishing, FINISHING, id="finishing"),
        pytest.param(
            _meta(finalizer_status={"phase": "executing"}), FINISHING, id="committing"
        ),
        pytest.param(_meta(lifecycle_phase=None), missing("turn_phase"), id="no phase"),
        pytest.param(
            _drop_claims, ("needs_user", "no_workspace", None), id="workspace lost"
        ),
        pytest.param(_break_claims, missing("liveness"), id="claims unreadable"),
        pytest.param(_ask_to_stop, STOPPED, id="stopped"),
    ],
)
def test_evidence_about_a_working_agent(
    machine: Machine,
    agents: Agents,
    damage: Damage,
    expected: tuple[str, str, str | None],
) -> None:
    turn = agents.working("working")
    damage(turn)
    machine.restart("b")

    assert _verdict(machine, turn) == expected


def test_a_stop_of_the_first_turn_covers_the_later_ones(
    machine: Machine, agents: Agents
) -> None:
    launched = agents.working("root")
    later = agents.working("root--code", launched=False)
    _ask_to_stop(launched)
    machine.restart("b")
    assert _verdict(machine, launched, later) == STOPPED


# --- Its owner --------------------------------------------------------------


def test_a_live_process_keeps_its_agent(machine: Machine, agents: Agents) -> None:
    turn = agents.waiting("waiting")
    machine.restart("b")
    pid = os.getpid()
    _meta(pid=pid, process_identity=process_identity_token(pid))(turn)
    assert _verdict(machine, turn) == ("unchanged", "still_running", None)
    # The same PID, for a process that is not this one.
    _meta(process_identity="b:1")(turn)
    assert _verdict(machine, turn) == ("unchanged", "ended_this_boot", None)
    # Before the restart, that PID belonged to somebody else as well.
    _meta(process_identity="a:1")(turn)
    change = project_file_of(turn).read_text(encoding="utf-8")
    project_file_of(turn).write_text(change.replace(str(PID), str(pid)))
    assert _verdict(machine, turn) == START


def test_a_claim_that_changed_hands_blocks_a_start(
    machine: Machine, agents: Agents
) -> None:
    turn = agents.waiting("waiting")
    claims = project_file_of(turn)
    text = claims.read_text(encoding="utf-8").replace(str(PID), "777")
    claims.write_text(text, encoding="utf-8")
    machine.restart("b")
    assert _verdict(machine, turn) == missing("liveness")


@pytest.mark.parametrize(
    "change",
    [
        pytest.param(lambda text: text.replace("#12", "#15"), id="moved"),
        pytest.param(lambda text: text.replace("ace(run)", "other"), id="other-work"),
        pytest.param(lambda text: text.rstrip() + " | PINNED\n", id="pinned"),
        pytest.param(lambda text: text.split("  #12")[0], id="released"),
        pytest.param(lambda text: text + "  #15" + text.split("  #12")[1], id="twice"),
    ],
)
def test_a_start_needs_the_claim_that_the_restart_found(
    machine: Machine, agents: Agents, change: Callable[[str], str]
) -> None:
    waiting = agents.waiting("waiting")
    machine.restart("b")
    assert machine.scan().complete
    found = machine.state().turns[str(waiting)]
    assert found.claim == f"#12 | {PID} | ace(run) | proj | {waiting.name}"
    [judged] = judge_turns(machine.state(), [found])
    assert judged.verdict["verdict"] == "start"

    claims = project_file_of(waiting)
    claims.write_text(change(claims.read_text(encoding="utf-8")), encoding="utf-8")

    [judged] = judge_turns(machine.state(), [found])
    assert judged.verdict["verdict"] == "needs_user"
    assert judged.verdict["missing_fact"] == "liveness"


def test_agents_on_the_shared_slot_keep_their_own_claims(
    machine: Machine, agents: Agents
) -> None:
    first = agents.waiting("first", workspace=0)
    second = agents.waiting("second", workspace=0)
    at_home = agents.waiting("at-home", project="home", workspace=None)
    machine.restart("b")
    machine.scan()

    claims = {key: turn.claim for key, turn in machine.state().turns.items()}
    assert claims == {
        str(first): f"#0 | {PID} | ace(run) | proj | {first.name}",
        str(second): f"#0 | {PID} | ace(run) | proj | {second.name}",
        str(at_home): "",
    }


def test_a_working_agent_whose_claim_was_freed_is_not_asked_about_again(
    machine: Machine, agents: Agents
) -> None:
    working = agents.working("working")
    machine.restart("b")
    machine.scan()
    write_json(working / "done.json", {"outcome": "killed"})
    _drop_claims(working)

    [judged] = judge_turns(machine.state(), [machine.state().turns[str(working)]])

    assert (judged.verdict["verdict"], judged.verdict["reason"]) == (
        "unchanged",
        "finished",
    )


@pytest.mark.parametrize("whole_session", [False, True])
def test_a_hijack_on_record_is_a_stop(
    machine: Machine, agents: Agents, whole_session: bool
) -> None:
    turn = agents.waiting("s--2", agent_session="s")
    other = agents.waiting("t", workspace=13)
    record = new_requested_record(
        hijack_id="h-1",
        agent_name="s--1" if whole_session else "s--2",
        artifacts_dir=str(turn.parent / "20270115000000" if whole_session else turn),
        project_file=str(project_file_of(turn)),
        session="s" if whole_session else None,
    )
    create_record(record)
    machine.restart("b")
    assert _verdict(machine, turn) == HIJACKED
    assert _verdict(machine, other) == START

    hijack_record_path("h-1").write_text("{", encoding="utf-8")
    assert _verdict(machine, turn) == missing("pause")


def test_other_files_of_the_hijack_ledger_are_no_trouble(
    machine: Machine, agents: Agents
) -> None:
    turn = agents.waiting("waiting")
    ledger = hijack_record_path("h-1").parent
    ledger.mkdir(parents=True)
    write_json(ledger / "pending_recovery_repairs.json", {"repairs": []})
    (ledger / "h-1.lock").write_text("", encoding="utf-8")
    machine.restart("b")
    assert _verdict(machine, turn) == START


# --- Its bead ---------------------------------------------------------------


@pytest.mark.parametrize(
    ("origin", "keep_agents", "expected"),
    [("human", False, CANCELED), ("human", True, START), ("agent", False, START)],
)
def test_a_persons_cancel_stops_the_agents_below_it(
    world: CancelWorld,  # noqa: F811
    machine: Machine,
    agents: Agents,
    origin: BeadEventOrigin,
    keep_agents: bool,
    expected: tuple[str, str, str | None],
) -> None:
    epic, phase, _ = world.epic()
    waiting = agents.waiting("phase", launch_bead_id=phase)
    land = agents.waiting("land", workspace=13, bead_id=epic)
    legacy = agents.waiting(f"{epic}.1", workspace=14, epic_bead_id=epic)
    machine.restart("b")
    turns = (waiting, land, legacy)
    assert [_verdict(machine, turn) for turn in turns] == [START] * 3

    # It happened while the machine was down.
    world.cancel(epic, origin=origin, keep_agents=keep_agents)
    assert [_verdict(machine, turn) for turn in turns] == [expected] * 3


def test_a_launch_in_spite_of_the_cancel_comes_back(
    world: CancelWorld,  # noqa: F811
    machine: Machine,
    agents: Agents,
) -> None:
    task = world.task()
    event = world.cancel(task)
    known = {"launch_bead_id": task, "launch_bead_close_event": event}
    turn = agents.waiting("meant-it", **known)
    machine.restart("b")
    assert _verdict(machine, turn) == START


def test_a_bead_that_nobody_can_look_up_blocks_a_start(
    world: CancelWorld,  # noqa: F811
    machine: Machine,
    agents: Agents,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    turn = agents.waiting("waiting", launch_bead_id=world.task())
    unknown = agents.waiting("unknown", workspace=13, launch_bead_id="proj-zzz")
    without = agents.waiting("without", workspace=14)
    machine.restart("b")
    assert _verdict(machine, turn) == START
    assert _verdict(machine, unknown) == missing("bead_canceled")

    world.lose_store(tmp_path)
    assert _verdict(machine, turn) == missing("bead_canceled")
    monkeypatch.setattr(
        "sase.bead.store_locator.canonical_beads_dir_for_project", lambda _name: None
    )
    assert _verdict(machine, turn) == missing("bead_canceled")
    assert _verdict(machine, without) == START

    # Cancels stop nobody if the user turned that off.
    world.stops_agents(False)
    assert _verdict(machine, turn) == _verdict(machine, unknown) == START


# --- Approvals and questions ------------------------------------------------


@pytest.mark.parametrize(
    ("gate", "verdict"),
    [
        ({"gate_state": "pending"}, ("unchanged", "waiting_for_answer", None)),
        # Somebody answered while a planned restart waited for others.
        (
            {"gate_state": "answered", "files": {"done.json": {"outcome": "answered"}}},
            ("unchanged", "finished", None),
        ),
        ({"gate_state": "answered"}, ("needs_user", "missing_fact", "work")),
    ],
    ids=["open", "over", "being-carried-out"],
)
def test_a_planned_restart_leaves_a_question_as_it_is(
    machine: Machine,
    agents: Agents,
    gate: dict[str, Any],
    verdict: tuple[str, str, str | None],
) -> None:
    options = {"turn_kind": "gate", "agent_session_role": "gate", **gate}
    question = agents.agent(
        "asker--gate", pid=None, workspace=None, saved_start=False, **options
    )
    agents.waiting("waiter")
    machine.boot("b")
    machine.scan()

    assert _verdict(machine, question) == verdict
