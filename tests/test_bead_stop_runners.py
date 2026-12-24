"""Stopping an agent process that works, waits or queues for a canceled bead."""

from __future__ import annotations

import os
import signal
import subprocess
import sys
import time
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest

from sase.agent import user_kill
from sase.agent.bead_stop import (
    BeadAgent,
    StopResult,
    find_targets,
    finish_save,
    inspect_bead_agents,
    repair_saves,
    runners,
    stop_runner,
)
from sase.agent.bead_stop.targets import TurnTarget
from sase.agent.process_tree import process_is_running
from sase.agent.user_kill import has_user_kill_intent
from sase.axe.run_agent_wait_deps import (
    read_ready_result,
    waiting_marker_dependencies_resolved,
)
from sase.axe.run_agent_wait_markers import publish_ready_marker
from sase.core.process_identity import process_identity_token
from tests._agent_process_tree_helpers import LAUNCHED_RUNNER_PIDS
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
    write_marker,
)
from tests._bead_stop_save_helpers import (
    WORKSPACE,
    Worker,
    canceled_worker,  # noqa: F401 (registers the worker fixture)
    kill,
    runner_process,  # noqa: F401 (registers the real_runner fixture)
    worker_factory,  # noqa: F401 (registers the make_worker fixture)
)


@pytest.fixture(autouse=True)
def short_grace(monkeypatch: pytest.MonkeyPatch) -> None:
    """Kill after a moment. Only a process that ignores SIGTERM notices."""
    monkeypatch.setattr(user_kill, "DEFAULT_TERMINATE_GRACE_SECONDS", 1.0)


def target_of(bead_id: str, turn: str) -> TurnTarget:
    [target] = [
        target
        for target in find_targets(PROJECT, [bead_id]).targets
        if target.turn.identity.artifacts_dir == turn
    ]
    return target


def look(bead_id: str, turn: str) -> BeadAgent:
    [agent] = [
        agent
        for agent in inspect_bead_agents(PROJECT, [bead_id]).agents
        if agent.key == turn
    ]
    return agent


def assert_stopped(bead_id: str, turn: str, result: StopResult) -> None:
    """Assert that every record agrees that the cancel stopped the turn."""
    assert (result.outcome, result.survivor_pids) == ("stopped", ()), result
    done = read_json(turn, "done.json")
    assert done["outcome"] == "stopped"
    assert f"bead {bead_id} was canceled" in done["stop_reason"]
    assert "error" not in done
    report = inspect_bead_agents(PROJECT, [bead_id])
    assert not report.remaining
    assert look(bead_id, turn).outcome == "stopped"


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


@pytest.fixture(name="signals")
def recorded_signals(monkeypatch: pytest.MonkeyPatch) -> list[tuple[int, int]]:
    """Record every signal that is sent, and still send it."""
    sent: list[tuple[int, int]] = []
    real_kill, real_killpg = os.kill, os.killpg

    def record(send: Callable[[int, int], None]) -> Callable[[int, int], None]:
        def sender(pid: int, sig: int) -> None:
            if sig:
                sent.append((pid, sig))
            send(pid, sig)

        return sender

    monkeypatch.setattr(os, "kill", record(real_kill))
    monkeypatch.setattr(os, "killpg", record(real_killpg))
    return sent


def assert_untouched(worker: Worker, signals: list[tuple[int, int]]) -> None:
    assert signals == [] and process_is_running(worker.pid)
    assert not has_user_kill_intent(worker.turn)
    assert worker.claim is not None and not worker.claim.pinned
    assert not (Path(worker.turn) / "done.json").exists()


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


# --- Processes that do not go ------------------------------------------------

_STUBBORN_TREE = """
import signal, subprocess, sys, time
deaf = "import signal, time; signal.signal(signal.SIGTERM, signal.SIG_IGN);"
deaf += "print('up', flush=True); time.sleep(300)"
child = subprocess.Popen(
    [sys.executable, "-c", deaf], stdout=subprocess.PIPE, start_new_session={apart}
)
child.stdout.readline()
if {deaf}:
    signal.signal(signal.SIGTERM, signal.SIG_IGN)
print(child.pid, flush=True)
time.sleep(300)
"""

StartTree = Callable[..., tuple[dict[str, Any], int]]


@pytest.fixture(name="start_tree")
def process_trees() -> Iterator[StartTree]:
    """Return a factory for a runner with a child that ignores SIGTERM."""
    started: list[tuple[subprocess.Popen[str], int]] = []

    def start(*, deaf: bool, apart: bool) -> tuple[dict[str, Any], int]:
        root = subprocess.Popen(
            [sys.executable, "-c", _STUBBORN_TREE.format(deaf=deaf, apart=apart)],
            stdout=subprocess.PIPE,
            text=True,
            start_new_session=True,
        )
        assert root.stdout is not None
        child = int(root.stdout.readline())
        started.append((root, child))
        LAUNCHED_RUNNER_PIDS.add(root.pid)
        identity = process_identity_token(root.pid)
        return {"pid": root.pid, "process_identity": identity}, child

    yield start
    for root, child in started:
        root.kill()
        root.communicate()
        if process_is_running(child):
            os.kill(child, signal.SIGKILL)


@pytest.mark.parametrize("deaf", [False, True])
@pytest.mark.parametrize("apart", [False, True])
def test_a_whole_process_tree_is_gone_in_the_end(
    make_worker: Callable[..., Worker], start_tree: StartTree, deaf: bool, apart: bool
) -> None:
    running, child = start_tree(deaf=deaf, apart=apart)
    worker = make_worker(running=running)
    result = stop_runner(worker.target)
    assert not process_is_running(worker.pid) and not process_is_running(child)
    assert_stopped(worker.bead_id, worker.turn, result)
    assert worker.claim is None


def test_a_surviving_child_keeps_the_stop_unfinished(
    make_worker: Callable[..., Worker],
    start_tree: StartTree,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    running, child = start_tree(deaf=False, apart=False)
    worker = make_worker(running=running)

    def only_the_runner(pid: int, **_kwargs: Any) -> None:
        kill(pid)

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(user_kill, "terminate_agent_processes", only_the_runner)
        result = stop_runner(worker.target)
        assert (result.outcome, result.survivor_pids) == ("running", (child,))
        assert worker.claim is not None and worker.claim.pinned
        assert not (Path(worker.turn) / "done.json").exists()
        # A report must not call this over, even though the runner is dead.
        assert inspect_bead_agents(PROJECT, [worker.bead_id]).remaining
        assert look(worker.bead_id, worker.turn).state == "cleanup"

    assert stop_runner(worker.target).outcome == "stopped"
    assert not process_is_running(child) and worker.claim is None


def test_what_survived_a_kill_is_named(
    make_worker: Callable[..., Worker],
    start_tree: StartTree,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    running, child = start_tree(deaf=False, apart=False)
    worker = make_worker(running=running)
    real = signal.pidfd_send_signal

    def spare_the_child(fd: int, sig: int, *args: Any) -> None:
        name = Path(f"/proc/self/fdinfo/{fd}").read_text(encoding="utf-8")
        if f"Pid:\t{child}\n" in name:
            raise PermissionError("not yours")
        real(fd, sig, *args)

    def spare_group(_pgid: int, _sig: int) -> None:
        raise PermissionError("not yours")

    target = worker.target
    with pytest.MonkeyPatch.context() as patch:
        real_signal = runners._signal

        def then_protect(found: TurnTarget) -> StopResult | None:
            told = real_signal(found)
            patch.setattr(signal, "pidfd_send_signal", spare_the_child)
            patch.setattr(
                user_kill,
                "terminate_agent_processes",
                lambda pid, **kwargs: real_terminate(pid, killpg=spare_group, **kwargs),
            )
            return told

        real_terminate = user_kill.terminate_agent_processes
        patch.setattr(runners, "_signal", then_protect)
        result = stop_runner(target)
    assert (result.outcome, result.survivor_pids) == ("running", (child,))
    assert look(worker.bead_id, worker.turn).survivor_pids == (child,)


def test_a_close_deadline_leaves_the_kill_to_the_next_call(
    make_worker: Callable[..., Worker],
    start_tree: StartTree,
    signals: list[tuple[int, int]],
) -> None:
    running, child = start_tree(deaf=True, apart=False)
    worker = make_worker(running=running)

    began = time.monotonic()
    result = stop_runner(worker.target, deadline=began + 0.2)

    assert result.outcome == "running" and set(result.survivor_pids) == {
        worker.pid,
        child,
    }
    assert all(sig != signal.SIGKILL for _pid, sig in signals)
    assert process_is_running(worker.pid) and worker.claim is not None
    [agent] = inspect_bead_agents(PROJECT, [worker.bead_id]).still_running
    assert agent.reason == "it was told to stop and is not gone yet"

    assert stop_runner(worker.target).outcome == "stopped"
    assert not process_is_running(worker.pid) and not process_is_running(child)


def test_after_the_deadline_nobody_is_told_to_stop(
    worker: Worker, signals: list[tuple[int, int]]
) -> None:
    result = stop_runner(worker.target, deadline=time.monotonic())
    assert result.outcome == "running" and "no time" in (result.reason or "")
    assert_untouched(worker, signals)


def test_a_runner_on_its_way_out_is_not_taken_for_a_finishing_one(
    make_worker: Callable[..., Worker], start_tree: StartTree
) -> None:
    running, _child = start_tree(deaf=True, apart=False)
    worker = make_worker(running=running)
    stop_runner(worker.target, deadline=time.monotonic() + 0.1)
    # Its shutdown passes through the same phase as a real finish.
    update_meta(worker.turn, lifecycle_phase="finalizing")
    assert worker.target.verdict.kind == "stop"
    assert stop_runner(worker.target).outcome == "stopped"


# --- Interrupted stops -------------------------------------------------------


class Crash(BaseException):
    """The stopping process dies here."""


@pytest.mark.parametrize("reopened", [False, True])
@pytest.mark.parametrize(
    "step",
    [
        "runners.prepare_save",
        "runners._signal",
        "runners._await_exit",
        "runners.record_stopped",
        "runners.finish_save",
        "settle.record: done.json",
        "settle.record: waiting.json",
    ],
)
def test_a_crash_after_any_step_can_be_repeated(
    world: CancelWorld, worker: Worker, step: str, reopened: bool
) -> None:
    (worker.checkout / "tracked.txt").write_text("work\n", encoding="utf-8")
    places = {
        "settle.record: done.json": (
            "sase.axe.run_agent_exec_markers.write_done_marker_and_update_index"
        ),
        "settle.record: waiting.json": (
            "sase.axe.run_agent_wait_markers.remove_withdrawn_wait"
        ),
    }
    place = places.get(step, f"sase.agent.bead_stop.{step}")
    module, name = place.rsplit(".", 1)
    real = getattr(sys.modules[module], name)

    def then_crash(*args: Any, **kwargs: Any) -> None:
        real(*args, **kwargs)
        raise Crash

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(place, then_crash)
        with pytest.raises(Crash):
            stop_runner(worker.target)

    if step == "runners.prepare_save" and reopened:
        # It was never told to stop, so it goes on.
        world.store.open(worker.bead_id)
        repair_saves(PROJECT)
        assert process_is_running(worker.pid) and worker.claim is not None
        return
    if reopened:
        world.store.open(worker.bead_id)
        if process_is_running(worker.pid):
            kill(worker.pid)
        repair_saves(PROJECT)
    else:
        assert inspect_bead_agents(PROJECT, [worker.bead_id]).remaining or (
            step == "runners.finish_save"
        )
        repair_saves(PROJECT)
        for target in find_targets(PROJECT, [worker.bead_id]).targets:
            result = stop_runner(target)
        assert_stopped(worker.bead_id, worker.turn, result)
    assert worker.claim is None
    done = read_json(worker.turn, "done.json")
    assert done["outcome"] == "stopped"
    assert worker.bead_id in done["stop_reason"]


def test_an_unconfirmed_stop_is_never_called_over(
    world: CancelWorld, process: LiveProcess
) -> None:
    # Without a workspace claim, only the stop itself says that work is left.
    task = world.task()
    turn = world.turn(task, **process(), **RUNNING)
    world.cancel(task)

    def crash(*_args: Any) -> None:
        raise Crash

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(runners, "record_stopped", crash)
        with pytest.raises(Crash):
            stop_runner(target_of(task, turn))

    assert inspect_bead_agents(PROJECT, [task]).remaining
    assert look(task, turn).state == "cleanup"
    assert_stopped(task, turn, stop_runner(target_of(task, turn)))


# --- Waiting and queued turns ------------------------------------------------


@pytest.mark.parametrize("kind", ["waiting", "queued"])
def test_a_parked_turn_with_a_process_is_withdrawn_and_stopped(
    world: CancelWorld, process: LiveProcess, kind: str
) -> None:
    task = world.task()
    turn = world.turn(task, **process())
    queued = {"slot_requested_at": "2026-12-23T12:00:00Z"} if kind == "queued" else {}
    write_marker(turn, "waiting.json", {"waiting_for": ["dependency"], **queued})
    world.cancel(task)
    target = target_of(task, turn)
    assert target.turn.state == kind

    assert_stopped(task, turn, stop_runner(target))
    assert not (Path(turn) / "waiting.json").exists()
    assert not (Path(turn) / "ready.json").exists()


def test_a_release_on_its_way_cannot_wake_a_stopped_waiter(
    world: CancelWorld, process: LiveProcess, monkeypatch: pytest.MonkeyPatch
) -> None:
    task = world.task()
    turn = world.turn(task, **process())
    waiting, ready = Path(turn) / "waiting.json", Path(turn) / "ready.json"
    write_marker(turn, "waiting.json", {"waiting_for": [], "wait_for_beads": [task]})
    world.cancel(task)
    # The canceled bead is closed, so this wait would be over.
    assert waiting_marker_dependencies_resolved(
        waiting, project_name=PROJECT, artifacts_dir=turn
    )
    write_marker(turn, "ready.json", {})
    looked = []
    real = runners._await_exit

    def look_first(*args: Any) -> None:
        assert not ready.exists()
        assert not publish_ready_marker(turn, {})
        # This writer looked at the wait before it was withdrawn.
        write_marker(turn, "ready.json", {"unwait": True})
        assert not read_ready_result(str(ready))
        assert not waiting_marker_dependencies_resolved(
            waiting, project_name=PROJECT, artifacts_dir=turn
        )
        looked.append(read_json(turn, "waiting.json"))
        real(*args)

    monkeypatch.setattr(runners, "_await_exit", look_first)
    assert_stopped(task, turn, stop_runner(target_of(task, turn)))
    [marker] = looked
    assert marker["withdrawn_by_bead_cancel"]["canceled_bead_id"] == task
    assert marker["wait_for_beads"] == [task]
    assert not ready.exists()


def test_a_withdrawn_queue_entry_gets_no_slot(
    world: CancelWorld, process: LiveProcess, monkeypatch: pytest.MonkeyPatch
) -> None:
    from sase.axe.run_agent_wait_slots import _try_claim_runner_slot

    task = world.task()
    turn = world.turn(task, **process())
    write_marker(turn, "waiting.json", {"slot_requested_at": "2026-12-23T12:00:00Z"})
    world.cancel(task)
    tried = []
    real = runners._await_exit

    def try_first(*args: Any) -> None:
        tombstone = (Path(turn) / "waiting.json").read_bytes()
        tried.append(
            _try_claim_runner_slot(
                artifacts_dir=turn,
                cl_name=PROJECT,
                timestamp=Path(turn).name,
                directive_threshold=None,
                claim=lambda: pytest.fail("a stopped agent must not start"),
            )
        )
        assert (Path(turn) / "waiting.json").read_bytes() == tombstone
        real(*args)

    monkeypatch.setattr(runners, "_await_exit", try_first)
    assert_stopped(task, turn, stop_runner(target_of(task, turn)))
    assert tried == [(None, False)]


@pytest.mark.parametrize("recorded", [False, True])
def test_a_wait_without_a_process_is_withdrawn_without_a_signal(
    world: CancelWorld,
    process: LiveProcess,
    signals: list[tuple[int, int]],
    recorded: bool,
) -> None:
    task = world.task()
    dead: dict[str, Any] = {}
    if recorded:
        dead = process()
        kill(dead["pid"])
        signals.clear()
    turn = world.turn(task, **dead)
    write_marker(turn, "waiting.json", {"waiting_for": ["dependency"]})
    world.cancel(task)

    assert_stopped(task, turn, stop_runner(target_of(task, turn)))
    assert not (Path(turn) / "waiting.json").exists() and signals == []


def test_a_wait_that_cannot_be_withdrawn_is_not_called_stopped(
    world: CancelWorld, monkeypatch: pytest.MonkeyPatch
) -> None:
    task = world.task()
    turn = world.turn(task)
    write_marker(turn, "waiting.json", {"waiting_for": ["dependency"]})
    world.cancel(task)

    def fail(*_args: Any, **_kwargs: Any) -> None:
        raise OSError("read-only")

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr("sase.axe.run_agent_wait_markers._replace_waiting_marker", fail)
        assert stop_runner(target_of(task, turn)).outcome == "running"
    assert not (Path(turn) / "done.json").exists()
    assert inspect_bead_agents(PROJECT, [task]).remaining
    assert_stopped(task, turn, stop_runner(target_of(task, turn)))


def test_agents_that_wait_for_the_canceled_bead_stay_as_they_are(
    world: CancelWorld, process: LiveProcess
) -> None:
    canceled, other = world.task(), world.task()
    turn = world.turn(canceled, **process(), **RUNNING)
    waiter = world.turn(other, **process())
    write_marker(
        waiter, "waiting.json", {"waiting_for": [], "wait_for_beads": [canceled]}
    )
    before = (Path(waiter) / "waiting.json").read_bytes()
    world.cancel(canceled)

    assert_stopped(canceled, turn, stop_runner(target_of(canceled, turn)))

    assert (Path(waiter) / "waiting.json").read_bytes() == before
    assert not has_user_kill_intent(waiter)
    # Its own wait is over now, as with any closed bead.
    assert waiting_marker_dependencies_resolved(
        Path(waiter) / "waiting.json", project_name=PROJECT, artifacts_dir=waiter
    )


def test_a_waiter_that_holds_a_workspace_gives_it_back(worker: Worker) -> None:
    (worker.checkout / "tracked.txt").write_text("inherited\n", encoding="utf-8")
    write_marker(worker.turn, "waiting.json", {"waiting_for": ["dependency"]})
    result = stop_runner(worker.target)
    assert_stopped(worker.bead_id, worker.turn, result)
    assert result.save is not None and result.save.saved
    assert worker.claim is None


def test_a_turn_whose_process_is_not_known_yet_is_looked_at_later(
    world: CancelWorld,
) -> None:
    task = world.task()
    turn = world.turn(task)
    world.cancel(task)
    result = stop_runner(target_of(task, turn))
    assert (result.outcome, result.reason) == (
        "running",
        "its process is not known yet",
    )


def test_a_finished_save_is_not_needed_twice(worker: Worker) -> None:
    identity = worker.identity
    assert stop_runner(worker.target).outcome == "stopped"
    assert finish_save(identity).ok
    assert repair_saves(PROJECT) == {}
