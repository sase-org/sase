"""An agent that a restart cut off starts again in its place, and only once."""

from __future__ import annotations

import json
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest

from sase.agent._user_kill_intent import has_user_kill_intent, write_user_kill_intent
from sase.agent.runner_start import RUNNER_START_FILENAME, undo_runner_start
from sase.reboot import replay
from sase.reboot import returns as returns_module
from sase.reboot.errors import RebootStoreError
from sase.reboot.launch import Launch
from sase.running_field import WorkspaceClaim
from tests._bead_cancel_helpers import (
    CancelWorld,
    cancel_world,  # noqa: F401 (registers the world fixture)
)
from tests._reboot_helpers import Machine, change_json, project_file_of
from tests._reboot_replay_helpers import (
    DEAD_PID,
    Returns,
    dying_steps,
    in_other_process,
    log_of,
)

OTHER_PID = 2**22 + 9

# The copies that play a dying launcher only run what the test tells them to.
pytestmark = pytest.mark.filterwarnings("ignore:.*fork:DeprecationWarning")


@pytest.fixture
def returns(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Returns]:
    monkeypatch.setenv("SASE_HOME", str(tmp_path / ".sase"))
    monkeypatch.setattr("sase.agent.bead_cancel.cancel_stops_agents", lambda: False)
    machine = Machine(monkeypatch)
    machine.restart("a")
    machine.now += 3600
    returns = Returns(machine, tmp_path, monkeypatch)
    yield returns
    returns.stop_processes()


# --- One return -------------------------------------------------------------


def test_a_waiting_agent_comes_back_in_its_place(returns: Returns) -> None:
    turn = returns.waiting()
    before = json.loads((turn / "agent_meta.json").read_text(encoding="utf-8"))
    (claim,) = returns.claims().values()
    log_of(turn).parent.mkdir(parents=True)
    log_of(turn).write_text("before the restart\n", encoding="utf-8")
    returns.reboot_and_scan("b")

    assert returns.bring(turn).outcome == "back"

    returns.assert_runs_once(turn)
    after = json.loads((turn / "agent_meta.json").read_text(encoding="utf-8"))
    changed = {name for name in after if after[name] != before.get(name)}
    assert changed == {"pid", "process_identity"}
    # Only the process is new, and it is of this boot.
    (moved,) = returns.claims().values()
    assert moved.to_line() == claim.to_line().replace(str(DEAD_PID), str(moved.pid))
    assert returns.launch_record(turn).process == (
        after["pid"],
        after["process_identity"],
    )
    assert after["process_identity"].startswith("b:")
    text = log_of(turn).read_text(encoding="utf-8")
    assert text.startswith("before the restart\n") and "Back after" in text

    # Nothing is due any more, however often somebody asks.
    assert (returns.bring(turn).outcome, returns.settle()) == ("back", [])
    assert len(returns.processes()) == 1


def test_a_runner_that_finished_at_once_was_back(returns: Returns) -> None:
    turn = returns.waiting()
    returns.reboot_and_scan("b")
    returns.runner_does("finish")

    assert [returns.bring(turn).outcome for _ in range(2)] == ["back", "back"]
    assert len(returns.processes("began")) == 1


def test_agents_on_the_shared_slot_keep_their_own_claims(returns: Returns) -> None:
    # Two processes of different boots can have had the same PID.
    first, second = (returns.waiting(name, workspace=0) for name in ("first", "second"))
    returns.reboot_and_scan("b")

    assert returns.bring(second).outcome == "back"
    claims = returns.claims()
    assert claims[first.name].pid == DEAD_PID
    assert claims[second.name].pid == returns.processes()[0]

    assert returns.bring(first).outcome == "back"
    claims = returns.claims()
    assert [claims[turn.name].pid for turn in (second, first)] == returns.processes()


def test_a_home_agent_gets_no_claim(returns: Returns) -> None:
    turn = returns.waiting(project="home", workspace=None)
    returns.reboot_and_scan("b")

    assert returns.bring(turn).outcome == "back"
    assert "#" not in project_file_of(turn).read_text(encoding="utf-8")


# --- Whoever launches it dies -----------------------------------------------


@pytest.mark.parametrize("step", dying_steps())
def test_the_launcher_dies(returns: Returns, step: str) -> None:
    turn = returns.waiting()
    returns.reboot_and_scan("b")

    returns.bring_and_die(turn, *dying_steps()[step])

    settled = {"reserved": [], "granted": ["back"]}.get(step, ["not_started"])
    assert returns.settle_when_decided() == settled
    if step != "granted":
        # The claim is as the restart found it, and the turn is untouched.
        assert returns.claims()[turn.name].pid == DEAD_PID
        assert returns.row(turn)["state"] == "pending"
        assert not has_user_kill_intent(turn)
        assert returns.bring(turn).outcome == "back"
    returns.assert_runs_once(turn)
    assert len(returns.processes("began")) == 1
    created = 1 if step in {"reserved", "starting", "granted"} else 2
    assert len(returns.processes()) == created


@pytest.mark.parametrize("step", dying_steps())
def test_the_machine_goes_down_while_it_launches(returns: Returns, step: str) -> None:
    turn = returns.waiting()
    returns.reboot_and_scan("b")
    returns.bring_and_die(turn, *dying_steps()[step])
    if step == "granted":
        assert returns.settle_when_decided() == ["back"]
        # The machine goes down before anybody saves that.
        returns.machine.now += 1
    returns.reboot("c")
    returns.machine.store.observe_boot()

    settled = {"reserved": [], "granted": []}.get(step, ["not_started"])
    assert returns.settle() == settled
    assert returns.machine.scan().complete
    assert returns.row(turn)["state"] == "pending"

    assert returns.bring(turn).outcome == "back"
    returns.assert_runs_once(turn)
    assert len(returns.processes("began")) == (2 if step == "granted" else 1)


def test_the_machine_goes_down_before_the_return_is_saved(returns: Returns) -> None:
    turn = returns.waiting()
    returns.reboot_and_scan("b")
    returns.bring_and_die(turn, *dying_steps()["granted"])
    returns.wait_for(1, "began")
    _wait_for_new_process(returns, turn)
    first_launch = returns.row(turn)["launch_id"]
    returns.reboot("c")
    returns.machine.store.observe_boot()

    # Its files say how far it got, so the search decides and not the launch.
    assert returns.settle() == ["starting"]
    assert returns.machine.scan().complete
    assert returns.settle() == []

    assert returns.bring(turn).outcome == "back"
    returns.assert_runs_once(turn)
    assert returns.row(turn)["launch_id"] != first_launch


def test_a_returned_agent_waits_through_another_restart(returns: Returns) -> None:
    turn = returns.waiting()
    launches = []
    for boot in ("b", "c", "d"):
        returns.reboot_and_scan(boot)
        assert returns.bring(turn).outcome == "back"
        returns.assert_runs_once(turn)
        launches.append(returns.row(turn)["launch_id"])
        assert returns.launch_record(turn).process_identity.startswith(f"{boot}:")
    assert len(set(launches)) == len(returns.processes()) == 3


def _wait_for_new_process(returns: Returns, turn: Path) -> None:
    """Wait until the turn names the process that was created last."""
    import time

    deadline = time.monotonic() + 45
    while json.loads((turn / "agent_meta.json").read_text())["pid"] == DEAD_PID:
        assert time.monotonic() < deadline
        time.sleep(0.02)  # sase-test-wait: polls a real runner process


# --- Several at once --------------------------------------------------------


def test_several_workers_start_one_process(returns: Returns) -> None:
    turn = returns.waiting()
    returns.reboot_and_scan("b")
    returns.monkeypatch.setenv("REPLAY_TURN", str(turn))

    workers = [in_other_process(lambda: returns.bring(turn)) for _ in range(6)]
    assert [worker() for worker in workers] == [0] * 6

    assert returns.settle_when_decided() == []
    returns.assert_runs_once(turn)
    assert len(returns.processes()) == 1


def test_a_worker_leaves_a_launch_under_way_alone(returns: Returns) -> None:
    turn = returns.waiting()
    returns.reboot_and_scan("b")
    create = replay._create_process
    seen = []

    def create_while_others_look(*args: Any) -> None:
        seen.append((returns.settle(), returns.bring(turn).outcome))
        create(*args)

    returns.monkeypatch.setattr(replay, "_create_process", create_while_others_look)
    assert returns.bring(turn).outcome == "back"
    assert seen == [(["starting"], "starting")]
    assert len(returns.processes()) == 1


# --- A runner that does not begin -------------------------------------------


def test_a_runner_that_comes_too_late_does_nothing(returns: Returns) -> None:
    turn = returns.waiting()
    returns.reboot_and_scan("b")
    returns.runner_does("late")
    assert returns.bring(turn, seconds=0.2).outcome == "starting"
    returns.wait_for(1, "created")
    assert returns.settle() == ["starting"]

    returns.machine.now += 1000
    assert returns.settle() == ["not_started"]
    assert returns.row(turn)["note"] == "its runner did not begin in time"
    returns.runner_does("wait")
    assert returns.bring(turn).outcome == "back"

    returns.let_late_runner_go_on()
    returns.wait_until_gone(returns.processes()[0])
    returns.assert_runs_once(turn)
    assert returns.processes("began") == returns.processes()[1:]
    assert "did not begin in time" in log_of(turn).read_text(encoding="utf-8")


def test_a_runner_that_never_begins_is_left_to_the_user(returns: Returns) -> None:
    turn = returns.waiting()
    returns.reboot_and_scan("b")
    returns.runner_does("die")

    outcomes = [returns.bring(turn).outcome for _ in range(4)]

    assert outcomes == ["not_started", "not_started", "left", "left"]
    assert len(returns.processes()) == 3
    assert returns.row(turn)["state"] == "needs_you"
    assert returns.row(turn)["note"] == (
        "it could not be started 3 times: its runner ended before it began"
    )
    assert returns.claims()[turn.name].pid == DEAD_PID


def test_a_runner_that_vanishes_is_not_started_again(returns: Returns) -> None:
    turn = returns.waiting()
    returns.reboot_and_scan("b")
    returns.runner_does("vanish")

    assert returns.bring(turn).outcome == "left"
    assert returns.row(turn)["state"] == "needs_you"
    assert "ended without a result" in returns.row(turn)["note"]
    assert returns.bring(turn).outcome == "left"
    assert len(returns.processes()) == 1


def test_a_runner_that_vanished_with_the_machine(returns: Returns) -> None:
    turn = returns.waiting()
    returns.reboot_and_scan("b")
    returns.runner_does("vanish")
    returns.bring_and_die(turn, *dying_steps()["granted"])
    returns.wait_for(1, "began")
    returns.reboot("c")
    returns.machine.store.observe_boot()

    assert returns.settle() == ["left"]
    assert returns.machine.scan().complete
    assert returns.machine.outcomes() == {"waiting": ("needs_you", "missing_fact")}


def test_a_launch_whose_record_is_lost_is_unclear(returns: Returns) -> None:
    turn = returns.waiting()
    returns.reboot_and_scan("b")
    returns.bring_and_die(turn, *dying_steps()["starting"])
    Launch(returns.row(turn)["launch_id"])._path.unlink()

    assert returns.settle() == ["left"]
    assert returns.row(turn)["state"] == "needs_you"
    assert returns.row(turn)["note"] == "the record of its launch is gone"
    assert returns.processes() == []


# --- What must not start ----------------------------------------------------


def _stop(turn: Path) -> None:
    assert write_user_kill_intent(turn, pid=DEAD_PID, source="test")


def _finish(turn: Path) -> None:
    (turn / "done.json").write_text('{"outcome": "completed"}', encoding="utf-8")


def _begin_work(turn: Path) -> None:
    change_json(turn / "agent_meta.json", lambda meta: meta.update(run_started_at="t"))


def _lose_start_file(turn: Path) -> None:
    (turn / RUNNER_START_FILENAME).unlink()


def _change_claim(turn: Path, change: Callable[[str], str]) -> None:
    path = project_file_of(turn)
    path.write_text(change(path.read_text(encoding="utf-8")), encoding="utf-8")


def _take_over(turn: Path) -> None:
    _change_claim(turn, lambda text: text.replace(str(DEAD_PID), str(OTHER_PID)))


def _pin(turn: Path) -> None:
    _change_claim(turn, lambda text: text.replace(turn.name, f"{turn.name} | PINNED"))


@pytest.mark.parametrize(
    ("happens", "state"),
    [
        (_stop, "left_alone"),
        (_finish, "left_alone"),
        (_begin_work, "held"),
        (_lose_start_file, "needs_you"),
        (lambda turn: undo_runner_start(str(turn)), "left_alone"),
        (_take_over, "needs_you"),
        (_pin, "needs_you"),
        (lambda turn: _change_claim(turn, lambda _: "NAME: proj\n"), "needs_you"),
    ],
)
def test_what_happened_since_the_decision_counts(
    returns: Returns, happens: Callable[[Path], object], state: str
) -> None:
    turn = returns.waiting()
    returns.reboot_and_scan("b")
    happens(turn)
    claims = project_file_of(turn).read_text(encoding="utf-8")

    result = returns.bring(turn)

    assert (result.outcome, returns.row(turn)["state"]) == ("left", state)
    assert result.note
    assert returns.row(turn)["launches"] == 0 and returns.processes() == []
    assert project_file_of(turn).read_text(encoding="utf-8") == claims


def test_a_bead_that_was_canceled_meanwhile(
    world: CancelWorld,  # noqa: F811
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    bead = world.task()
    machine = Machine(monkeypatch)
    machine.restart("a")
    returns = Returns(machine, tmp_path, monkeypatch)
    turn = returns.waiting(launch_bead_id=bead)
    returns.reboot_and_scan("b")
    assert returns.row(turn)["state"] == "pending"
    world.cancel(bead)

    assert returns.bring(turn).outcome == "left"
    row = returns.row(turn)
    assert (row["state"], row["reason"]) == ("left_alone", "bead_canceled")
    assert returns.processes() == []


def test_a_restart_right_after_a_return_starts_nothing(returns: Returns) -> None:
    turn = returns.waiting()
    returns.reboot_and_scan("b")
    assert returns.bring(turn).outcome == "back"
    returns.reboot("c", after=60)
    assert returns.machine.scan().complete

    assert returns.row(turn)["reason"] == "repeated_restart"
    assert returns.bring(turn).outcome == "left"
    assert len(returns.processes()) == 1


def test_a_waiter_that_never_had_a_claim(returns: Returns) -> None:
    turn = returns.waiting(workspace=None)
    returns.reboot_and_scan("b")
    assert returns.row(turn)["state"] == "pending"

    result = returns.bring(turn)

    assert (result.outcome, returns.processes()) == ("left", [])
    assert returns.row(turn)["note"] == "it has no claim on its workspace any more"


def test_a_name_that_was_given_away(returns: Returns) -> None:
    turn = returns.waiting()
    returns.reboot_and_scan("b")
    returns.monkeypatch.setattr(
        "sase.agent.names.planned_registered_name_belongs_to_artifact",
        lambda *_args: False,
    )

    assert returns.bring(turn).outcome == "left"
    row = returns.row(turn)
    assert (row["state"], row["note"]) == ("needs_you", "waiting is no longer its name")


def test_nothing_starts_while_it_is_switched_off(returns: Returns) -> None:
    turn = returns.waiting()
    returns.reboot_and_scan("b")
    returns.monkeypatch.setattr("sase.config.get_reboot_recover_agents", lambda: False)

    assert returns.bring(turn).outcome == "left"
    row = returns.row(turn)
    # Its claims are free again, and switching it on later changes nothing.
    assert (row["state"], row["reason"]) == ("left_alone", "recovery_off")
    returns.monkeypatch.setattr("sase.config.get_reboot_recover_agents", lambda: True)
    assert returns.bring(turn).outcome == "left"
    assert returns.processes() == []


def test_a_machine_without_an_owner_waits(returns: Returns) -> None:
    turn = returns.waiting()
    returns.reboot_and_scan("b")

    def nobody() -> None:
        raise RuntimeError("SASE agent owner identity is not configured")

    returns.monkeypatch.setattr("sase.config.require_agent_owner_identity", nobody)
    assert returns.bring(turn).outcome == "deferred"
    row = returns.row(turn)
    assert row["state"] == "pending" and "not configured" in row["note"]


# --- Trouble during the launch ----------------------------------------------


def _before_creation(returns: Returns, act: Callable[[], object]) -> None:
    """Let *act* happen after the last look at the agent."""
    create = replay._create_process

    def create_after(*args: Any) -> None:
        act()
        create(*args)

    returns.monkeypatch.setattr(replay, "_create_process", create_after)


def test_a_claim_that_changes_hands_during_the_launch(returns: Returns) -> None:
    turn = returns.waiting()
    returns.reboot_and_scan("b")
    _before_creation(returns, lambda: _take_over(turn))

    result = returns.bring(turn)

    assert result.outcome == "not_started" and "claim changed" in result.note
    assert returns.claims()[turn.name].pid == OTHER_PID
    assert "claim changed" in str(returns.launch_record(turn).closed)
    assert returns.processes("began") == []
    # Nobody stopped the agent itself, but it is not started again either.
    assert not has_user_kill_intent(turn)
    assert returns.bring(turn).outcome == "left"
    assert returns.row(turn)["state"] == "needs_you"


def test_a_stop_during_the_launch(returns: Returns) -> None:
    turn = returns.waiting()
    returns.reboot_and_scan("b")
    _before_creation(returns, lambda: _stop(turn))

    result = returns.bring(turn)

    assert (result.outcome, result.note) == ("not_started", "somebody stopped it first")
    assert returns.processes("began") == []
    assert returns.bring(turn).outcome == "left"
    assert has_user_kill_intent(turn)
    assert returns.row(turn)["reason"] == "stop_requested"


def test_a_grant_that_cannot_be_saved(returns: Returns) -> None:
    turn = returns.waiting()
    returns.reboot_and_scan("b")
    with returns.monkeypatch.context() as patch:
        patch.setattr(Launch, "grant", _full_disk)
        result = returns.bring(turn)
    assert result.outcome == "not_started" and "disk is full" in result.note
    assert returns.claims()[turn.name].pid == DEAD_PID

    assert returns.bring(turn).outcome == "back"
    returns.assert_runs_once(turn)


def test_a_launch_that_cannot_be_reserved(returns: Returns) -> None:
    turn = returns.waiting()
    returns.reboot_and_scan("b")
    with returns.monkeypatch.context() as patch:
        patch.setattr(Launch, "reserve", _full_disk)
        assert returns.bring(turn).outcome == "deferred"
    assert returns.row(turn)["launches"] == 0


def test_a_return_that_cannot_be_saved_is_not_repeated(returns: Returns) -> None:
    turn = returns.waiting()
    returns.reboot_and_scan("b")
    with returns.monkeypatch.context() as patch:
        patch.setattr(returns_module, "_answer", _no_store)
        with pytest.raises(RebootStoreError):
            returns.bring(turn)
    assert returns.row(turn)["state"] == "starting"

    assert returns.settle() == ["back"]
    returns.assert_runs_once(turn)
    assert len(returns.processes()) == 1


def test_a_claim_that_cannot_be_given_back_yet(returns: Returns) -> None:
    turn = returns.waiting()
    returns.reboot_and_scan("b")
    returns.bring_and_die(turn, *dying_steps()["transferred"])
    with returns.monkeypatch.context() as patch:
        patch.setattr(replay, "read_claims", _full_disk)
        assert returns.settle() == ["starting"]

    assert returns.settle() == ["not_started"]
    assert returns.claims()[turn.name].pid == DEAD_PID


def test_a_claim_of_somebody_else_is_not_given_back(returns: Returns) -> None:
    turn = returns.waiting()
    returns.reboot_and_scan("b")
    returns.bring_and_die(turn, *dying_steps()["transferred"])
    claim: WorkspaceClaim = returns.claims()[turn.name]
    _change_claim(turn, lambda text: text.replace(str(claim.pid), str(OTHER_PID)))

    assert returns.settle() == ["not_started"]
    assert returns.claims()[turn.name].pid == OTHER_PID


def _full_disk(*_args: object) -> None:
    raise OSError("the disk is full")


def _no_store(*_args: object) -> None:
    raise RebootStoreError("cannot save it")
