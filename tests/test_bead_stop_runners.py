"""Stopping an agent process that works for a canceled bead."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

import pytest

from sase.agent.bead_stop import StopResult, find_targets, runners, stop_runner
from sase.agent.bead_stop.targets import TurnTarget
from sase.agent.process_tree import process_is_running
from sase.agent.user_kill import has_user_kill_intent
from tests._bead_cancel_helpers import (
    PROJECT,
    CancelWorld,
    cancel_world,  # noqa: F401 (registers the world fixture)
    read_json,
)
from tests._bead_stop_helpers import (
    RUNNING,
    LiveProcess,
    finish,
    gate_turn,
    live_process,  # noqa: F401 (registers the process fixture)
    update_meta,
)
from tests._bead_stop_runner_helpers import (
    assert_stopped,
    assert_untouched,
    recorded_signals,  # noqa: F401 (registers the signals fixture)
    short_grace,  # noqa: F401 (registers the autouse fixture)
    target_of,
)
from tests._bead_stop_save_helpers import (
    WORKSPACE,
    Worker,
    canceled_worker,  # noqa: F401 (registers the worker fixture)
    runner_process,  # noqa: F401 (registers the real_runner fixture)
    worker_factory,  # noqa: F401 (registers the make_worker fixture)
)

# --- A working turn ----------------------------------------------------------


def test_a_working_turn_is_saved_stopped_and_gives_its_workspace_back(
    real_runner: Worker, tmp_path: Path
) -> None:
    (real_runner.checkout / "tracked.txt").write_text("work\n", encoding="utf-8")

    result = stop_runner(real_runner.target)

    assert not process_is_running(real_runner.pid)
    assert_stopped(real_runner.bead_id, real_runner.turn, result)
    assert result.save is not None and result.save.saved
    files = real_runner.restored(real_runner.checkout, tmp_path / "restored")
    assert files["tracked.txt"] == "work\n"
    assert real_runner.claim is None and not real_runner.occupant.exists()


def test_the_runner_cannot_give_its_workspace_away_before_it_is_proven_dead(
    real_runner: Worker, monkeypatch: pytest.MonkeyPatch
) -> None:
    seen = []
    real = runners.surviving_processes

    def look_first(turn: Any) -> tuple[int, ...]:
        # The process ran its own shutdown by now.
        assert not process_is_running(real_runner.pid)
        seen.append((real_runner.claim, real_runner.occupant.exists()))
        return real(turn)

    monkeypatch.setattr(runners, "surviving_processes", look_first)
    assert stop_runner(real_runner.target).outcome == "stopped"
    [(claim, occupied)] = seen
    assert claim is not None and claim.pinned and occupied


def test_stopping_again_changes_nothing(worker: Worker) -> None:
    target = worker.target
    first = stop_runner(target)
    done = read_json(worker.turn, "done.json")
    for again in (stop_runner(target), stop_runner(worker.target)):
        assert again.outcome == first.outcome == "stopped"
    assert read_json(worker.turn, "done.json") == done


def test_a_turn_without_a_workspace_is_stopped_too(
    world: CancelWorld, process: LiveProcess
) -> None:
    task = world.task()
    turn = world.turn(task, **process(), **RUNNING)
    world.cancel(task)
    assert_stopped(task, turn, stop_runner(target_of(task, turn)))


def test_the_first_turn_of_the_process_ends_with_the_last(
    world: CancelWorld, process: LiveProcess
) -> None:
    task = world.task()
    running = process()
    first = world.turn(task, **running, **RUNNING)
    second = world.turn(
        task, **running, **RUNNING, parent_timestamp=Path(first).name, model="m"
    )
    unrelated = world.turn(task, **process(), **RUNNING)
    world.cancel(task)

    stop_runner(target_of(task, second))

    names = {}
    for turn in (first, second):
        done = read_json(turn, "done.json")
        assert done["outcome"] == "stopped"
        names[turn] = done["name"]
    assert names[first] != names[second]
    assert not (Path(unrelated) / "done.json").exists()


def test_an_outcome_that_was_there_first_stays(worker: Worker) -> None:
    target = worker.target
    real_signal = runners._signal

    def fail_first(found: TurnTarget) -> StopResult | None:
        told = real_signal(found)
        finish(worker.turn, "failed", error="boom")
        return told

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(runners, "_signal", fail_first)
        assert stop_runner(target).outcome == "ended"
    assert read_json(worker.turn, "done.json")["outcome"] == "failed"
    assert worker.claim is None


def test_a_gate_is_no_runner(world: CancelWorld) -> None:
    task = world.task()
    turn = gate_turn(world, task, "pending")
    world.cancel(task)
    with pytest.raises(ValueError, match="not a runner"):
        stop_runner(target_of(task, turn))


# --- Who may not be signalled ------------------------------------------------


def test_a_reopened_bead_calls_the_stop_off(
    world: CancelWorld,
    worker: Worker,
    signals: list[tuple[int, int]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    target = worker.target
    real = runners.prepare_save

    def reopen_meanwhile(found: TurnTarget) -> Any:
        prepared = real(found)
        world.store.open(worker.bead_id)
        return prepared

    monkeypatch.setattr(runners, "prepare_save", reopen_meanwhile)
    assert stop_runner(target).outcome == "left_alone"
    assert_untouched(worker, signals)


def test_a_new_cancel_is_looked_at_anew(
    world: CancelWorld,
    worker: Worker,
    signals: list[tuple[int, int]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    target = worker.target
    real = runners.prepare_save

    def cancel_again(found: TurnTarget) -> Any:
        prepared = real(found)
        world.store.open(worker.bead_id)
        world.cancel(worker.bead_id)
        return prepared

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(runners, "prepare_save", cancel_again)
        result = stop_runner(target)
    assert result.outcome == "running" and "canceled again" in (result.reason or "")
    assert_untouched(worker, signals)
    assert stop_runner(worker.target).outcome == "stopped"


@pytest.mark.parametrize("identity", [None, "another-boot:1"])
def test_a_process_that_may_be_another_one_is_not_signalled(
    worker: Worker, signals: list[tuple[int, int]], identity: str | None
) -> None:
    target = worker.target
    update_meta(worker.turn, process_identity=identity)
    for found in (target, *find_targets(PROJECT, [worker.bead_id]).targets):
        assert stop_runner(found).outcome in {"running", "ended"}
    assert signals == [] and process_is_running(worker.pid)
    assert not has_user_kill_intent(worker.turn)


def test_a_signal_that_is_refused_leaves_the_turn_as_it_was(
    worker: Worker, monkeypatch: pytest.MonkeyPatch
) -> None:
    def refuse(_pid: int, sig: int) -> None:
        if sig:
            raise PermissionError("not yours")

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(os, "kill", refuse)
        patch.setattr(os, "killpg", refuse)
        patch.setattr("sase.agent._user_kill_request.os.killpg", refuse)
        result = stop_runner(worker.target)
    assert result.outcome == "running" and "not yours" in (result.reason or "")
    assert_untouched(worker, [])


def test_nothing_is_signalled_without_a_record_of_it(
    worker: Worker, signals: list[tuple[int, int]], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        "sase.agent._user_kill_request.write_user_kill_intent",
        lambda *_args, **_kwargs: None,
    )
    assert stop_runner(worker.target).outcome == "running"
    assert_untouched(worker, signals)


def test_work_that_cannot_be_held_is_not_put_at_risk(
    worker: Worker, signals: list[tuple[int, int]], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        "sase.agent.bead_stop.preserve.place_stop_hold", lambda *_args: "no hold"
    )
    result = stop_runner(worker.target)
    assert (result.outcome, result.reason) == ("running", "no hold")
    assert_untouched(worker, signals)


def test_a_failed_snapshot_keeps_the_workspace_of_a_stopped_turn(
    worker: Worker, monkeypatch: pytest.MonkeyPatch
) -> None:
    def fail(*_args: Any, **_kwargs: Any) -> None:
        raise OSError("disk full")

    monkeypatch.setattr(
        "sase.workspace_provider.repo_snapshot.refresh_repo_snapshot", fail
    )
    result = stop_runner(worker.target)
    assert_stopped(worker.bead_id, worker.turn, result)
    assert result.save is not None
    assert result.save.errors and result.save.retained_workspace == WORKSPACE
    assert worker.claim is not None and worker.claim.pinned
