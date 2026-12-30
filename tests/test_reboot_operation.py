"""One planned restart from the preview to the order, or back to where it began."""

from __future__ import annotations

import os
from collections.abc import Callable
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

from sase.agent.hijack import ledger
from sase.agent.user_kill import AgentTerminationResult
from sase.procs.paths import proc_store_path
from sase.procs.runtime import proc_request_sidecar_path
from sase.reboot import operation, recovery, successor
from sase.reboot.errors import RebootStoreError
from sase.reboot.facts import read_claims
from sase.reboot.helper import RebootHelperError
from sase.reboot.operation import run_reboot
from sase.reboot.operation_models import (
    Choice,
    Outcome,
    Question,
    RebootResult,
    Stage,
    Step,
    Topic,
)
from sase.reboot.owner import RebootOwned, own_reboot
from sase.reboot.pause import _PauseResult
from sase.reboot.preview_models import RebootPreview
from sase.reboot.recovery import RecoveryPass
from sase.reboot.rollback import SHUTDOWN_SECONDS
from sase.reboot.store import RebootStore
from tests._reboot_command_helpers import MONITOR_ID, Commands, notices
from tests._reboot_helpers import Agents, Machine, change_json, write_json
from tests._reboot_operation_helpers import World, other
from tests.test_reboot_successor import Paused, _same_boot
from tests.workspace_provider.test_rescue._helpers import init_repo, redirect_state


@pytest.fixture
def empty(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> World:
    """A machine without agents of its own."""
    redirect_state(tmp_path, monkeypatch)
    machine = Machine(monkeypatch)
    machine.restart("a")
    monkeypatch.setattr("sase.agent.bead_cancel.cancel_stops_agents", lambda: False)
    return World(machine)


@pytest.fixture
def work(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Paused:
    """One agent that works, and that can be continued for real."""
    work = _same_boot(tmp_path, monkeypatch)
    monkeypatch.setattr(
        successor, "RecoveryDeps", lambda: replace(work.txn.deps(), load_subject=None)
    )
    create = ledger.create_record

    def note_id(record: dict[str, Any]) -> dict[str, Any]:
        work.txn.hijack_id = record["hijack_id"]
        return create(record)

    monkeypatch.setattr(ledger, "create_record", note_id)
    return work


@pytest.fixture
def world(work: Paused) -> World:
    return World(work.machine)


def _reboots(world: World) -> None:
    """Let the machine come back as soon as it is told to go down."""
    world.on_order = lambda: world.machine.boot("b", after=30)


def _untouched(work: Paused) -> bool:
    (claim,) = read_claims(work.turn.project_file)
    return (
        claim.to_line().strip() == work.turn.claim
        and not ledger.list_active_records()
        and not work.txn.provider_calls
    )


def _called_off(world: World, result: RebootResult) -> None:
    """Nothing is left over, and nothing was ordered."""
    assert result.started and result.settled, result
    assert world.record_state() == "canceled"
    assert world.helper.orders == 0 and not world.helper.alive
    assert world.holds() == []
    record = world.machine.state().record
    assert record and record["note"] == result.reason
    # The helper lost its pipe before anything was undone.
    assert "disarm:canceling" not in world.log


# --- The whole way ----------------------------------------------------------


def test_a_verified_pause_comes_before_the_only_order(
    work: Paused, world: World
) -> None:
    _reboots(world)
    held: list[list[str]] = []
    world.on_stage[Stage.PAUSING] = lambda: held.append(world.holds())
    result = world.run()
    assert result.outcome is Outcome.RESTARTED and result.started
    assert result.rollback is None and not result.settled
    assert world.log == [
        "show",
        "confirm",
        "check:new",
        Stage.AUTHENTICATING,
        "terminal:sudo",
        "helper",
        "terminal:back",
        "check:new",
        Stage.PAUSING,
        Stage.SAVED,
        "check:ours",
        "go:rebooting",
        Stage.REBOOTING,
        "disarm:rebooting",
    ]
    assert world.helper.orders == 1
    record = world.machine.state().record
    assert record and held == [[f"reboot:{record['restart_id']}"]]
    row = work.row()
    assert row["state"] == "paused" and row["continue_agreed"]
    assert row["hold"]["work_saved"] and not work.txn.provider_calls
    saved = world.steps[-2]
    assert (saved.done, saved.total, saved.rows[0].name) == (1, 1, "acme--3")


def test_an_empty_machine_with_a_first_boot(empty: World) -> None:
    empty.machine.store.path.unlink()
    # The preview knows a first boot only in memory.
    preview = RebootPreview("athena", "a", (), True, inventory_complete=True)
    empty.preview = lambda store: preview  # type: ignore[method-assign]
    _reboots(empty)
    assert empty.run().outcome is Outcome.RESTARTED
    assert empty.log.count("go:rebooting") == 1
    assert empty.stages() == [Stage.AUTHENTICATING, Stage.REBOOTING]


def test_several_agents_are_paused_side_by_side(
    empty: World, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import threading

    fleet = _fleet(empty, tmp_path, monkeypatch, 3)
    together = threading.Barrier(3)
    fleet.on_stop = lambda pid: together.wait(timeout=30)
    _reboots(empty)
    assert empty.run().outcome is Outcome.RESTARTED
    rows = empty.machine.rows()
    assert {row["state"] for row in rows.values()} == {"paused"} and len(rows) == 3
    assert sorted(fleet.stopped) == [501, 502, 503]
    assert [s.done for s in empty.steps if s.stage is Stage.SAVED] == [1, 2, 3]


class _Fleet:
    def __init__(self) -> None:
        self.live: dict[int, str] = {}
        self.stopped: list[int] = []
        self.on_stop: Callable[[int], object] = lambda pid: None
        self.start: Callable[[int], Path]


def _fleet(
    world: World, root: Path, monkeypatch: pytest.MonkeyPatch, count: int
) -> _Fleet:
    """Start agents with their own workspaces. Only their processes are made up."""
    fleet = _Fleet()
    monkeypatch.setattr(
        "sase.agent.process_tree.process_is_running",
        lambda pid: pid in fleet.live or pid == os.getpid(),
    )
    monkeypatch.setattr(
        "sase.reboot._facts_reader.process_identity_token", lambda pid: fleet.live[pid]
    )
    monkeypatch.setattr(
        "sase.agent.user_kill.surviving_agent_processes",
        lambda pid, **kw: (pid,) if pid in fleet.live else (),
    )

    def terminate(pid: int, **kw: Any) -> AgentTerminationResult:
        fleet.on_stop(pid)
        fleet.stopped.append(pid)
        del fleet.live[pid]
        return AgentTerminationResult(True, "killed", pid, pid)

    monkeypatch.setattr("sase.agent.user_kill.terminate_agent_processes", terminate)

    def start(number: int) -> Path:
        home = root / f"agent-{number}"
        home.mkdir()
        agents = Agents(world.machine, home)
        agents._count = number * 10
        init_repo(agents.workspace)
        (agents.workspace / "unsaved").write_text("keep this")
        pid = 500 + number
        fleet.live[pid] = f"a:{1001 + number * 10}"
        return agents.working(
            f"worker-{number}",
            model="opus",
            llm_provider="claude",
            workspace_dir=str(agents.workspace),
            workspace=number,
            pid=pid,
        )

    fleet.start = start
    for number in range(1, count + 1):
        start(number)
    return fleet


# --- Nothing happens before the password ------------------------------------


def _wrong_password(world: World) -> None:
    def fail() -> None:
        raise RebootHelperError("Reboot authentication failed.")

    world.on_authentication = fail


def _interrupt() -> None:
    raise KeyboardInterrupt


@pytest.mark.parametrize(
    ("arrange", "options", "outcome"),
    [
        (lambda w: setattr(w, "problems", ("No.",)), {}, Outcome.REFUSED),
        (lambda w: setattr(w, "agrees", False), {}, Outcome.DECLINED),
        (lambda w: setattr(w, "interactive", False), {}, Outcome.DECLINED),
        (_wrong_password, {}, Outcome.FAILED),
        (_wrong_password, {"yes": True}, Outcome.FAILED),
        (lambda w: setattr(w, "on_authentication", w.cancel), {}, Outcome.CANCELED),
        (lambda w: setattr(w, "on_authentication", _interrupt), {}, Outcome.CANCELED),
        (
            # The machine changed while the password was typed.
            lambda w: setattr(
                w, "on_authentication", lambda: setattr(w, "problems", ("No.",))
            ),
            {},
            Outcome.REFUSED,
        ),
        (lambda w: w.on_stage.update(authenticating=w.cancel), {}, Outcome.CANCELED),
    ],
)
def test_no_effects_without_a_password(
    work: Paused,
    world: World,
    arrange: Callable[[World], None],
    options: dict[str, Any],
    outcome: Outcome,
) -> None:
    arrange(world)
    before = work.machine.store.path.read_bytes()
    result = world.run(**options)
    assert result.outcome is outcome and not result.started and result.settled
    assert bool(result.problems) == (outcome is Outcome.REFUSED)
    assert work.machine.store.path.read_bytes() == before
    assert _untouched(work) and world.holds() == [] and not world.helper.orders
    if "terminal:sudo" in world.log:
        assert "terminal:back" in world.log and not world.helper.alive
    else:
        assert "helper" not in world.log
    with own_reboot(work.machine.store) as owner:
        owner.check()


def test_agreed_preview_only_covers_what_was_shown(empty: World) -> None:
    empty.others = [other("shown", "risk")]
    preview = empty.preview(empty.machine.store)
    empty.others.extend([other("late", "risk"), other("queued", "waiting")])
    empty.answers = [Choice.CANCEL]
    result = empty.run(agreed_preview=preview)
    assert "show" not in empty.log and "confirm" not in empty.log
    (changed,) = [step for step in empty.steps if step.stage is Stage.CHANGED]
    assert [row.name for row in changed.rows] == ["late", "queued"]
    (question,) = empty.questions
    assert question.topic is Topic.RISKS
    assert [row.name for row in question.rows] == ["late"]
    _called_off(empty, result)


def test_agreement_cannot_override_a_refusal(empty: World) -> None:
    preview = empty.preview(empty.machine.store)
    refused = replace(preview, problems=("Cannot reboot.",))
    assert empty.run(agreed_preview=refused).problems == refused.problems
    empty.problems = ("Now blocked.",)
    assert empty.run(agreed_preview=preview).problems == empty.problems
    assert "helper" not in empty.log


def test_yes_needs_no_person(work: Paused, world: World) -> None:
    world.interactive = False
    _reboots(world)
    assert world.run(yes=True).outcome is Outcome.RESTARTED
    assert "show" in world.log and "confirm" not in world.log


@pytest.mark.parametrize("seconds", [-1.0, float("nan"), float("inf")])
def test_a_wait_is_a_length_of_time(empty: World, seconds: float) -> None:
    with pytest.raises(ValueError, match="wait_seconds"):
        run_reboot(empty, wait_seconds=seconds, store=empty.machine.store)


def test_only_one_restart_at_a_time(work: Paused, world: World) -> None:
    second = World(work.machine)
    results: list[RebootResult] = []
    passes: list[RecoveryPass] = []

    def meanwhile() -> None:
        results.append(second.run())
        passes.append(recovery.recover(work.machine.store, seconds=5))
        with pytest.raises(RebootOwned), own_reboot(work.machine.store):
            pytest.fail("two owners")

    world.on_stage[Stage.PAUSING] = meanwhile
    _reboots(world)
    assert world.run().outcome is Outcome.RESTARTED
    assert results[0].outcome is Outcome.REFUSED and not results[0].started
    assert "helper" not in second.log
    assert passes == [RecoveryPass(planned=True)]


# --- Calling it off ---------------------------------------------------------


def _during_order(world: World, monkeypatch: pytest.MonkeyPatch, hook: Any) -> None:
    """Run *hook* when the order is on file but was not given."""
    flush = RebootStore._flush

    def flushed(store: RebootStore) -> None:
        flush(store)
        assert world.record_state() == "rebooting"
        hook()

    monkeypatch.setattr(RebootStore, "_flush", flushed)


@pytest.mark.parametrize("trouble", ["cancel", "lose_helper", "interrupt", "terminal"])
@pytest.mark.parametrize("stage", ["waiting", "pausing", "saved", "order"])
def test_it_can_be_called_off_until_the_order(
    work: Paused,
    world: World,
    monkeypatch: pytest.MonkeyPatch,
    stage: str,
    trouble: str,
) -> None:
    def lose_terminal() -> None:
        raise OSError("the terminal is gone")

    hook = {
        "cancel": world.cancel,
        "lose_helper": world.lose_helper,
        "interrupt": _interrupt,
        "terminal": lose_terminal,
    }[trouble]
    if stage == "order":
        _during_order(world, monkeypatch, hook)
    else:
        world.on_stage[Stage(stage)] = hook
    result = world.run(wait_seconds=30)
    canceled = trouble in {"cancel", "interrupt"}
    assert result.outcome is (Outcome.CANCELED if canceled else Outcome.FAILED)
    _called_off(world, result)
    if stage == "waiting":
        assert _untouched(work) and work.row()["state"] == "listed"
    elif work.row()["state"] == "listed":
        # The pause had not begun yet.
        assert stage == "pausing" and _untouched(work)
    else:
        assert work.row()["state"] == "back" and len(work.txn.provider_calls) == 1
    assert recovery.recover(work.machine.store, seconds=5) == RecoveryPass()
    assert len(work.txn.provider_calls) <= 1


def test_a_pause_under_way_is_waited_for(
    work: Paused, world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    import threading

    entered, release = threading.Event(), threading.Event()
    pause = operation.pause_turn

    def slow(*args: Any, **options: Any) -> Any:
        entered.set()
        assert release.wait(timeout=30)
        return pause(*args, **options)

    def canceled() -> bool:
        if not entered.is_set():
            return False
        # The pause goes on only after the helper is out of reach.
        threading.Timer(0.3, release.set).start()
        return True

    monkeypatch.setattr(operation, "pause_turn", slow)
    monkeypatch.setattr(world, "canceled", canceled)
    result = world.run()
    assert result.outcome is Outcome.CANCELED
    _called_off(world, result)
    assert "disarm:pausing" in world.log
    assert work.row()["state"] == "back" and len(work.txn.provider_calls) == 1


def test_an_exit_calls_it_off_and_goes_on(work: Paused, world: World) -> None:
    def leave() -> None:
        raise SystemExit(3)

    world.on_stage[Stage.SAVED] = leave
    with pytest.raises(SystemExit):
        world.run()
    assert world.record_state() == "canceled" and work.row()["state"] == "back"
    assert not world.helper.alive and not world.helper.orders


def test_work_that_cannot_go_on_yet_is_left_to_the_job(
    work: Paused, world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    from sase.reboot.readiness import Readiness

    world.on_stage[Stage.SAVED] = world.cancel
    with monkeypatch.context() as patch:
        patch.setattr(Readiness, "of_provider", lambda *a: "claude is not logged in")
        result = world.run()
    assert result.outcome is Outcome.CANCELED and not result.settled
    assert result.rollback
    assert result.rollback.waiting == {work.key: "claude is not logged in"}
    assert world.record_state() == "canceling"
    assert recovery.recover(work.machine.store, seconds=5).canceled
    assert work.row()["state"] == "back" and len(work.txn.provider_calls) == 1


def test_a_rollback_that_fails_leaves_its_evidence(
    work: Paused, world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    def fail(*args: Any, **options: Any) -> None:
        raise RuntimeError("disk trouble")

    world.on_stage[Stage.SAVED] = world.cancel
    with monkeypatch.context() as patch:
        patch.setattr(operation, "roll_back", fail)
        result = world.run()
    assert result.started and not result.settled and result.rollback is None
    assert not world.helper.alive and work.row()["state"] == "paused"
    assert recovery.recover(work.machine.store, seconds=5).canceled
    assert work.row()["state"] == "back"


# --- The order --------------------------------------------------------------


def test_a_failed_flush_withholds_the_order(
    work: Paused, world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    def broken() -> None:
        raise RebootStoreError("the disk is gone")

    _during_order(world, monkeypatch, broken)
    result = world.run()
    assert result.outcome is Outcome.FAILED
    _called_off(world, result)
    assert work.row()["state"] == "back"


@pytest.mark.parametrize(
    ("status", "seconds"), [(None, SHUTDOWN_SECONDS), (0, SHUTDOWN_SECONDS), (1, 0.0)]
)
def test_the_machine_stays_up(
    work: Paused, world: World, status: int | None, seconds: float
) -> None:
    world.helper.status = status
    at: list[float] = []
    world.on_order = lambda: at.append(world.clock)
    world.on_stage[Stage.CANCELING] = lambda: at.append(world.clock)
    # It is too late for that, and must not even be noticed.
    world.on_stage[Stage.REBOOTING] = _interrupt
    result = world.run()
    assert result.outcome is Outcome.FAILED and result.settled
    assert world.helper.orders == 1
    assert at[1] - at[0] == pytest.approx(seconds, abs=0.01)
    assert world.record_state() == "canceled" and world.holds() == []
    assert work.row()["state"] == "back" and len(work.txn.provider_calls) == 1


def test_a_cancel_after_the_order_changes_nothing(work: Paused, world: World) -> None:
    def order() -> None:
        world.cancel()
        world.at[world.clock + 20] = lambda: world.machine.boot("b", after=1)

    world.on_order = order
    assert world.run().outcome is Outcome.RESTARTED
    assert world.record_state() == "rebooting" and not work.txn.provider_calls


def test_an_exit_during_the_shutdown_is_no_cancel(work: Paused, world: World) -> None:
    def end() -> None:
        raise SystemExit(143)

    world.on_order = lambda: world.at.update({world.clock + 1: end})
    with pytest.raises(SystemExit):
        world.run()
    assert world.record_state() == "rebooting" and work.row()["state"] == "paused"
    # The helper may still be asking the system to go down.
    assert world.helper.alive


def test_the_helper_refuses_the_order(work: Paused, world: World) -> None:
    world.on_order = world.lose_helper
    result = world.run()
    assert result.outcome is Outcome.FAILED and result.settled
    assert world.clock < 1 and work.row()["state"] == "back"


def test_the_last_check_can_stop_it(work: Paused, world: World) -> None:
    world.on_stage[Stage.SAVED] = lambda: setattr(world, "problems", ("No linger.",))
    result = world.run()
    assert result.outcome is Outcome.FAILED and result.problems == ("No linger.",)
    _called_off(world, result)


# --- Waiting ----------------------------------------------------------------


def test_a_finishing_agent_gets_its_time(empty: World) -> None:
    empty.others = [other("poet")]
    empty.at[100] = empty.others.clear
    _reboots(empty)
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
    _reboots(empty)
    result = empty.run()
    (question,) = empty.questions
    assert question.topic is Topic.FINISHERS and asked[0] == pytest.approx(180, abs=3)
    assert [row.name for row in question.rows] == ["poet"]
    if answer is Choice.CANCEL:
        assert result.outcome is Outcome.CANCELED
        _called_off(empty, result)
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
    _reboots(empty)
    assert empty.run(wait_seconds=600).outcome is Outcome.RESTARTED
    assert 40 <= empty.clock < 45 and Stage.PAUSING not in empty.stages()


def test_waiting_for_workers_does_not_shorten_a_commit(empty: World) -> None:
    empty.others = [other("poet", "working")]
    # It starts to finish just before the wait is over, and needs a while.
    empty.at[58] = lambda: setattr(empty, "others", [other("poet")])
    empty.at[200] = lambda: empty.others.clear()
    _reboots(empty)
    assert empty.run(wait_seconds=60).outcome is Outcome.RESTARTED
    assert 200 <= empty.clock < 205 and not empty.questions


@pytest.mark.parametrize("kind", ["finishing", "risk"])
def test_nobody_can_answer(empty: World, kind: str) -> None:
    empty.interactive = False
    # The person has not seen this one: `-y` only agrees to the preview.
    empty.on_authentication = lambda: empty.others.append(other("poet", kind))
    result = empty.run(yes=True)
    assert result.outcome is Outcome.CANCELED and "poet" in result.reason
    _called_off(empty, result)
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
    fleet = _fleet(empty, tmp_path, monkeypatch, 0)
    empty.interactive = interactive
    empty.on_authentication = lambda: empty.others.append(other("late", "risk"))

    def claim() -> None:
        empty.others.clear()
        fleet.start(1)

    empty.at[3] = claim
    _reboots(empty)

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
    _reboots(empty)

    assert empty.run().outcome is Outcome.RESTARTED

    assert asked == [pytest.approx(10, abs=0.5)]
    (question,) = empty.questions
    assert question.topic is Topic.RISKS
    # Whoever was left behind once is not waited for again.
    assert empty.clock == pytest.approx(asked[0], abs=0.5)


def test_an_agreed_risk_causes_no_wait(empty: World) -> None:
    empty.others = [other("known", "risk")]
    _reboots(empty)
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
    _called_off(empty, result)


# --- What changes on the way ------------------------------------------------


def test_only_new_risks_need_an_answer(work: Paused, world: World) -> None:
    world.others = [other("known", "risk")]

    def arrive() -> None:
        world.others += [other("late", "risk"), other("queued", "waiting")]

    world.on_stage[Stage.SAVED] = arrive
    world.answers = [Choice.PROCEED]
    _reboots(world)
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
    fleet = _fleet(empty, tmp_path, monkeypatch, 1)
    empty.on_stage[Stage.SAVED] = lambda: fleet.start(2)
    _reboots(empty)
    assert empty.run().outcome is Outcome.RESTARTED
    assert fleet.stopped == [501, 502]
    holds = [row["hold"] for row in empty.machine.rows().values()]
    assert len({hold["hijack_id"] for hold in holds}) == 2
    assert all(hold["work_saved"] for hold in holds)


def test_an_agent_can_begin_to_finish_before_its_pause(
    empty: World, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fleet = _fleet(empty, tmp_path, monkeypatch, 1)
    (directory,) = tmp_path.glob("sase-home/projects/*/artifacts/ace-run/*/*/*")
    meta = directory / "agent_meta.json"

    def finishing() -> None:
        change_json(meta, lambda m: m.update(lifecycle_phase="finalizing"))

    empty.on_stage[Stage.PAUSING] = finishing
    empty.at[50] = fleet.live.clear
    _reboots(empty)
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
    _called_off(empty, result)


def test_an_incomplete_look_is_repeated_and_never_trusted(empty: World) -> None:
    empty.on_authentication = lambda: setattr(empty, "blind_looks", 2)
    _reboots(empty)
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
    _reboots(world)
    result = world.run(yes=True)
    row = work.row()
    assert Stage.NOT_SAVED in world.stages() and Stage.SAVED not in world.stages()[:3]
    if answer in {Choice.CANCEL, None}:
        assert result.outcome is Outcome.CANCELED
        _called_off(world, result)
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


# --- Leaving runners and settling monitors ----------------------------------


def test_the_order_waits_for_a_leaving_runner(
    empty: World, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fleet = _fleet(empty, tmp_path, monkeypatch, 1)
    (directory,) = tmp_path.glob("sase-home/projects/*/artifacts/ace-run/*/*/*")
    change_json(
        directory / "agent_meta.json", lambda m: m.update(lifecycle_phase="finalizing")
    )
    empty.at[10] = lambda: write_json(directory / "done.json", {"outcome": "completed"})
    empty.at[18] = fleet.live.clear
    _reboots(empty)

    result = empty.run()

    assert result.outcome is Outcome.RESTARTED
    assert 18 <= empty.clock < 22 and not empty.questions and not fleet.stopped
    leaving_steps = [
        step
        for step in empty.steps
        if step.stage is Stage.WAITING
        and step.seconds is not None
        and step.seconds <= 30
    ]
    assert leaving_steps
    assert all(
        [row.name for row in step.rows] == ["worker-1"] for step in leaving_steps
    )


@pytest.mark.parametrize("interactive", [True, False], ids=["person", "nobody"])
def test_a_hanging_runner_delays_the_order_by_thirty_seconds(
    empty: World,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    interactive: bool,
) -> None:
    fleet = _fleet(empty, tmp_path, monkeypatch, 1)
    (directory,) = tmp_path.glob("sase-home/projects/*/artifacts/ace-run/*/*/*")
    change_json(
        directory / "agent_meta.json", lambda m: m.update(lifecycle_phase="finalizing")
    )
    empty.interactive = interactive
    empty.at[10] = lambda: write_json(directory / "done.json", {"outcome": "completed"})
    _reboots(empty)

    result = empty.run(yes=True)

    assert result.outcome is Outcome.RESTARTED
    assert empty.clock == pytest.approx(40.0, abs=0.5)
    assert not empty.questions and not fleet.stopped
    assert 501 in fleet.live
    leaving_steps = [
        step
        for step in empty.steps
        if step.stage is Stage.WAITING
        and step.seconds is not None
        and step.seconds <= 30
    ]
    assert leaving_steps
    assert all(
        [row.name for row in step.rows] == ["worker-1"] for step in leaving_steps
    )


@pytest.mark.parametrize("trouble", ["cancel", "lose_helper"])
def test_cancel_and_helper_loss_work_during_leaving_wait(
    empty: World,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    trouble: str,
) -> None:
    _fleet(empty, tmp_path, monkeypatch, 1)
    (directory,) = tmp_path.glob("sase-home/projects/*/artifacts/ace-run/*/*/*")
    change_json(
        directory / "agent_meta.json", lambda m: m.update(lifecycle_phase="finalizing")
    )
    held: list[list[str]] = []

    def disrupt() -> None:
        held.append(empty.holds())
        if trouble == "cancel":
            empty.cancel()
        else:
            empty.lose_helper()

    empty.at[4] = lambda: write_json(directory / "done.json", {"outcome": "completed"})
    empty.at[10] = disrupt

    result = empty.run()

    expected = Outcome.CANCELED if trouble == "cancel" else Outcome.FAILED
    assert result.outcome is expected
    assert empty.clock < 15
    assert held and held[0]
    _called_off(empty, result)


def test_a_leaving_process_that_comes_back_is_judged_as_its_next_turn(
    empty: World, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fleet = _fleet(empty, tmp_path, monkeypatch, 1)
    (first,) = tmp_path.glob("sase-home/projects/*/artifacts/ace-run/*/*/*")
    change_json(
        first / "agent_meta.json", lambda m: m.update(lifecycle_phase="finalizing")
    )
    workspace_dir = str(tmp_path / "agent-1" / "workspace")
    next_home = tmp_path / "next-turn"
    next_home.mkdir()
    next_agents = Agents(empty.machine, next_home)
    next_agents._count = 30

    def start_next_turn() -> None:
        next_agents.working(
            "worker-1--1",
            model="opus",
            llm_provider="claude",
            workspace_dir=workspace_dir,
            workspace=1,
            pid=501,
            process_identity=fleet.live[501],
            parent_timestamp=first.name,
            launched=False,
        )

    empty.at[4] = lambda: write_json(first / "done.json", {"outcome": "completed"})
    empty.at[8] = start_next_turn
    _reboots(empty)

    result = empty.run()

    assert result.outcome is Outcome.RESTARTED
    assert fleet.stopped == [501]
    assert empty.clock < 20
    assert empty.machine.rows()["worker-1--1"]["state"] == "paused"


def test_a_settling_monitor_left_behind_needs_the_user_after_boot(
    empty: World, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    commands = Commands(empty.machine, tmp_path, monkeypatch)
    monitor = commands.watch(
        pid=77, process_identity="old:9", monitor_state="completed"
    )
    proc = {
        "proc_id": MONITOR_ID,
        "kind": "detached",
        "label": "watch",
        "status": "running",
        "origin": "monitor",
        "pid": 77,
        "supervisor_id": "a:77",
        "created_at": "2027",
        "log_path": "private",
        "cwd": "private",
        "command": ["private"],
    }
    request = proc_request_sidecar_path(MONITOR_ID)
    request.parent.mkdir(parents=True, exist_ok=True)
    write_json(request, {"artifacts_dir": str(monitor)})
    write_json(proc_store_path(), proc)

    alive = {77: "a:77"}
    monkeypatch.setattr(
        "sase.agent.process_tree.process_is_running",
        lambda pid: pid in alive or pid == os.getpid(),
    )
    monkeypatch.setattr(
        "sase.reboot._facts_reader.process_identity_token", lambda pid: alive[pid]
    )
    empty.answers = [Choice.PROCEED]

    def reboot() -> None:
        alive.clear()
        empty.machine.boot("b", after=30)

    empty.on_order = reboot

    result = empty.run()

    assert result.outcome is Outcome.RESTARTED
    (question,) = empty.questions
    assert question.topic is Topic.FINISHERS
    assert [row.name for row in question.rows] == ["acme--mon"]
    assert empty.clock == pytest.approx(180, abs=3)

    done = commands.tick()
    assert done.settled and done.back == 0
    assert empty.machine.rows()["acme--mon"]["state"] == "needs_you"
    assert commands.launches() == []
    (summary,) = notices("reboot_recovery")
    assert "acme--mon" in "\n".join(summary.notes)

    commands.tick()
    assert commands.launches() == []
