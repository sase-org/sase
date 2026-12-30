"""A planned restart that is called off, and an order that is withheld or fails."""

from __future__ import annotations

from typing import Any

import pytest

from sase.reboot import operation, recovery
from sase.reboot.errors import RebootStoreError
from sase.reboot.operation_models import Outcome, Stage
from sase.reboot.recovery import RecoveryPass
from sase.reboot.rollback import SHUTDOWN_SECONDS
from sase.reboot.store import RebootStore
from tests._reboot_operation_fixtures import (
    called_off,
    interrupt,
    untouched,
    work as work,
    world as world,
)
from tests._reboot_operation_helpers import World
from tests.test_reboot_successor import Paused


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
        "interrupt": interrupt,
        "terminal": lose_terminal,
    }[trouble]
    if stage == "order":
        _during_order(world, monkeypatch, hook)
    else:
        world.on_stage[Stage(stage)] = hook
    result = world.run(wait_seconds=30)
    canceled = trouble in {"cancel", "interrupt"}
    assert result.outcome is (Outcome.CANCELED if canceled else Outcome.FAILED)
    called_off(world, result)
    if stage == "waiting":
        assert untouched(work) and work.row()["state"] == "listed"
    elif work.row()["state"] == "listed":
        # The pause had not begun yet.
        assert stage == "pausing" and untouched(work)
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
    called_off(world, result)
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
    called_off(world, result)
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
    world.on_stage[Stage.REBOOTING] = interrupt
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
    called_off(world, result)
