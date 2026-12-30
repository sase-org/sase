"""A planned restart that waits, meets changes, or cannot save some work."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from sase.agent.user_kill import AgentTerminationResult
from sase.reboot import operation, recovery
from sase.reboot.operation_models import (
    Choice,
    Outcome,
    Question,
    Stage,
    Step,
    Topic,
)
from sase.reboot.pause import _PauseResult
from tests._reboot_helpers import change_json
from tests._reboot_operation_fixtures import (
    called_off,
    empty as empty,
    reboots,
    start_fleet,
    work as work,
    world as world,
)
from tests._reboot_operation_helpers import World, other
from tests.test_reboot_successor import Paused


# --- Waiting ----------------------------------------------------------------


def test_a_finishing_agent_gets_its_time(empty: World) -> None:
    empty.others = [other("poet")]
    empty.at[100] = empty.others.clear
    reboots(empty)
    assert empty.run().outcome is Outcome.RESTARTED
    assert 100 <= empty.clock < 105 and not empty.questions
    waiting = [step for step in empty.steps if step.stage is Stage.WAITING]
    assert waiting[0].rows[0].name == "poet" and waiting[0].seconds == 180
    assert waiting[-1].seconds == pytest.approx(80, abs=3)


@pytest.mark.parametrize("answer", list(Choice))
def test_a_slow_finisher_is_asked_about(empty: World, answer: Choice) -> None:
    empty.others = [other("poet")]
    asked: list[float] = []

    def choose(question: Question) -> Choice:
        asked.append(empty.clock)
        return answer

    empty.answers = [choose]
    empty.at[300] = empty.others.clear
    reboots(empty)
    result = empty.run()
    (question,) = empty.questions
    assert question.topic is Topic.FINISHERS and asked[0] == pytest.approx(180, abs=3)
    assert [row.name for row in question.rows] == ["poet"]
    if answer is Choice.CANCEL:
        assert result.outcome is Outcome.CANCELED
        called_off(empty, result)
        return
    assert result.outcome is Outcome.RESTARTED
    # It was never told to stop, whether it was waited for or left behind.
    assert empty.machine.rows()["poet"]["state"] == "listed"
    assert (empty.clock >= 300) == (answer is Choice.RETRY)


def test_an_answer_holds_for_one_exact_finisher(empty: World) -> None:
    empty.others = [other("poet")]

    def replaced(question: Question) -> Choice:
        # Its session went on to the next turn while the person thought.
        empty.others = [other("poet", pid=901)]
        return Choice.PROCEED

    empty.answers = [replaced, Choice.CANCEL]
    assert empty.run().outcome is Outcome.CANCELED
    assert len(empty.questions) == 2 and empty.clock == pytest.approx(360, abs=6)


def test_working_agents_can_finish_by_themselves(empty: World) -> None:
    empty.others = [other("poet", "working")]
    empty.at[40] = empty.others.clear
    reboots(empty)
    assert empty.run(wait_seconds=600).outcome is Outcome.RESTARTED
    assert 40 <= empty.clock < 45 and Stage.PAUSING not in empty.stages()


def test_waiting_for_workers_does_not_shorten_a_commit(empty: World) -> None:
    empty.others = [other("poet", "working")]
    # It starts to finish just before the wait is over, and needs a while.
    empty.at[58] = lambda: setattr(empty, "others", [other("poet")])
    empty.at[200] = lambda: empty.others.clear()
    reboots(empty)
    assert empty.run(wait_seconds=60).outcome is Outcome.RESTARTED
    assert 200 <= empty.clock < 205 and not empty.questions


@pytest.mark.parametrize("kind", ["finishing", "risk"])
def test_nobody_can_answer(empty: World, kind: str) -> None:
    empty.interactive = False
    # The person has not seen this one: `-y` only agrees to the preview.
    empty.on_authentication = lambda: empty.others.append(other("poet", kind))
    result = empty.run(yes=True)
    assert result.outcome is Outcome.CANCELED and "poet" in result.reason
    called_off(empty, result)
    # An agent without a workspace may only be starting.
    assert empty.clock == pytest.approx(180 if kind == "finishing" else 10, abs=3)


# --- An agent that just left the queue --------------------------------------


def _starting_steps(world: World) -> list[Step]:
    return [
        step
        for step in world.steps
        if step.stage is Stage.WAITING and step.rows[0].text == "is starting"
    ]


@pytest.mark.parametrize("interactive", [True, False], ids=["person", "nobody"])
def test_a_starting_agent_gets_its_workspace_and_is_paused(
    empty: World,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    interactive: bool,
) -> None:
    fleet = start_fleet(empty, tmp_path, monkeypatch, 0)
    empty.interactive = interactive
    empty.on_authentication = lambda: empty.others.append(other("late", "risk"))

    def claim() -> None:
        empty.others.clear()
        fleet.start(1)

    empty.at[3] = claim
    reboots(empty)

    assert empty.run(yes=True).outcome is Outcome.RESTARTED

    assert not empty.questions and fleet.stopped == [501]
    assert 3 <= empty.clock < 6
    steps = _starting_steps(empty)
    assert steps and steps[0].seconds == 10
    assert {row.name for step in steps for row in step.rows} == {"late"}


def test_an_agent_that_never_gets_a_workspace_is_asked_about(empty: World) -> None:
    empty.on_authentication = lambda: empty.others.append(other("late", "risk"))
    asked: list[float] = []

    def choose(question: Question) -> Choice:
        asked.append(empty.clock)
        return Choice.PROCEED

    empty.answers = [choose]
    reboots(empty)

    assert empty.run().outcome is Outcome.RESTARTED

    assert asked == [pytest.approx(10, abs=0.5)]
    (question,) = empty.questions
    assert question.topic is Topic.RISKS
    # Whoever was left behind once is not waited for again.
    assert empty.clock == pytest.approx(asked[0], abs=0.5)


def test_an_agreed_risk_causes_no_wait(empty: World) -> None:
    empty.others = [other("known", "risk")]
    reboots(empty)
    assert empty.run().outcome is Outcome.RESTARTED
    assert empty.clock < 1 and not _starting_steps(empty)


@pytest.mark.parametrize("trouble", ["cancel", "lose_helper"])
def test_it_can_be_called_off_while_an_agent_starts(empty: World, trouble: str) -> None:
    empty.on_authentication = lambda: empty.others.append(other("late", "risk"))
    held: list[list[str]] = []

    def disrupt() -> None:
        held.append(empty.holds())
        getattr(empty, trouble)()

    empty.at[4] = disrupt

    result = empty.run()

    canceled = trouble == "cancel"
    assert result.outcome is (Outcome.CANCELED if canceled else Outcome.FAILED)
    assert 4 <= empty.clock < 5 and held[0] and not empty.questions
    called_off(empty, result)


# --- What changes on the way ------------------------------------------------


def test_only_new_risks_need_an_answer(work: Paused, world: World) -> None:
    world.others = [other("known", "risk")]

    def arrive() -> None:
        world.others += [other("late", "risk"), other("queued", "waiting")]

    world.on_stage[Stage.SAVED] = arrive
    world.answers = [Choice.PROCEED]
    reboots(world)
    assert world.run().outcome is Outcome.RESTARTED
    # The late one could still have got its workspace.
    assert world.clock == pytest.approx(10, abs=3)
    (question,) = world.questions
    assert question.topic is Topic.RISKS
    assert question.choices == (Choice.PROCEED, Choice.CANCEL)
    assert [row.name for row in question.rows] == ["late"]
    (changed,) = [step for step in world.steps if step.stage is Stage.CHANGED]
    assert [row.name for row in changed.rows] == ["late", "queued"]
    rows = world.machine.rows()
    assert rows["known"]["before"] == rows["late"]["before"] == "needs_user"
    assert rows["queued"]["before"] == "keep_place"


def test_a_late_agent_gets_its_own_pause(
    empty: World, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fleet = start_fleet(empty, tmp_path, monkeypatch, 1)
    empty.on_stage[Stage.SAVED] = lambda: fleet.start(2)
    reboots(empty)
    assert empty.run().outcome is Outcome.RESTARTED
    assert fleet.stopped == [501, 502]
    holds = [row["hold"] for row in empty.machine.rows().values()]
    assert len({hold["hijack_id"] for hold in holds}) == 2
    assert all(hold["work_saved"] for hold in holds)


def test_an_agent_can_begin_to_finish_before_its_pause(
    empty: World, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fleet = start_fleet(empty, tmp_path, monkeypatch, 1)
    (directory,) = tmp_path.glob("sase-home/projects/*/artifacts/ace-run/*/*/*")
    meta = directory / "agent_meta.json"

    def finishing() -> None:
        change_json(meta, lambda m: m.update(lifecycle_phase="finalizing"))

    empty.on_stage[Stage.PAUSING] = finishing
    empty.at[50] = fleet.live.clear
    reboots(empty)
    assert empty.run().outcome is Outcome.RESTARTED
    assert not fleet.stopped and empty.clock >= 50
    assert empty.machine.rows()["worker-1"]["state"] == "listed"


def test_a_pause_that_disappears_stops_the_order(work: Paused, world: World) -> None:
    def tamper() -> None:
        spec = Path(work.turn.project_file)
        spec.write_text(spec.read_text().replace(" | 111 |", " | 5555 |"))

    before = Path(work.turn.project_file).read_text()
    world.on_stage[Stage.SAVED] = tamper
    result = world.run()
    assert Path(work.turn.project_file).read_text() != before
    assert result.outcome is Outcome.FAILED and not world.helper.orders
    assert not result.settled and world.record_state() == "canceling"


def test_agents_that_cannot_be_paused_do_not_go_round_forever(
    empty: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    empty.others = [other("poet", "working")]
    refusal = _PauseResult(False, False, "a handoff owns the turn")
    tries: list[str] = []

    def refuse(store: Any, restart_id: str, turn: Any) -> _PauseResult:
        tries.append(turn.turn_dir)
        return refusal

    monkeypatch.setattr(operation, "pause_turn", refuse)
    empty.answers = [Choice.RETRY, Choice.CANCEL]
    result = empty.run()
    assert result.outcome is Outcome.CANCELED and len(tries) == 6
    assert {q.topic for q in empty.questions} == {Topic.CHURN}
    assert empty.questions[0].rows[0].name == "poet"
    failed = [step for step in empty.steps if step.stage is Stage.NOT_SAVED]
    assert failed[0].rows[0].text == "a handoff owns the turn"
    called_off(empty, result)


def test_an_incomplete_look_is_repeated_and_never_trusted(empty: World) -> None:
    empty.on_authentication = lambda: setattr(empty, "blind_looks", 2)
    reboots(empty)
    assert empty.run().outcome is Outcome.RESTARTED

    again = World(empty.machine)
    empty.machine.store.observe_boot()
    recovery.recover(empty.machine.store, seconds=5)
    again.on_authentication = lambda: setattr(again, "blind_looks", 99)
    result = again.run()
    assert result.outcome is Outcome.FAILED and not result.started
    assert result.problems == ("Cannot list local projects.",)


# --- Work that cannot be saved ----------------------------------------------


@pytest.mark.parametrize("answer", [*Choice, None])
def test_a_failed_save_needs_a_decision(
    work: Paused, world: World, answer: Choice | None
) -> None:
    broken = work.txn.parent / "opened_siblings.json"
    broken.write_text("{}")

    def choose(question: Question) -> Choice:
        assert answer is not None
        assert question.topic is Topic.FAILURES
        (row,) = question.rows
        assert row.name == "acme--3" and "repository list" in row.text
        assert work.row()["state"] == "pausing"
        if answer is Choice.RETRY:
            broken.unlink()
        return answer

    world.answers = [choose]
    world.interactive = answer is not None
    reboots(world)
    result = world.run(yes=True)
    row = work.row()
    assert Stage.NOT_SAVED in world.stages() and Stage.SAVED not in world.stages()[:3]
    if answer in {Choice.CANCEL, None}:
        assert result.outcome is Outcome.CANCELED
        called_off(world, result)
        assert row["state"] == "held" and not row["hold"]["work_saved"]
    else:
        assert result.outcome is Outcome.RESTARTED and row["state"] == "paused"
        assert row["continue_agreed"] == (answer is Choice.RETRY)
        assert row["hold"]["work_saved"] == (answer is Choice.RETRY)
    assert not work.txn.provider_calls


def test_a_stop_that_fails_is_never_waived(
    work: Paused, world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        "sase.agent.user_kill.terminate_agent_processes",
        lambda pid, **kw: AgentTerminationResult(False, "it survived", pid, pid),
    )
    result = world.run()
    assert result.outcome is Outcome.FAILED and not world.questions
    assert not world.helper.orders and not work.txn.provider_calls
    # What was begun stays on file until the job can settle it.
    assert not result.settled and world.record_state() == "canceling"
