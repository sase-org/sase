"""Repeating the stop of an agent process after it was interrupted."""

from __future__ import annotations

import sys
from typing import Any

import pytest

from sase.agent.bead_stop import (
    find_targets,
    finish_save,
    inspect_bead_agents,
    repair_saves,
    runners,
    stop_runner,
)
from sase.agent.process_tree import process_is_running
from tests._bead_cancel_helpers import (
    PROJECT,
    CancelWorld,
    cancel_world,  # noqa: F401 (registers the world fixture)
    read_json,
)
from tests._bead_stop_helpers import (
    RUNNING,
    LiveProcess,
    live_process,  # noqa: F401 (registers the process fixture)
)
from tests._bead_stop_runner_helpers import (
    assert_stopped,
    look,
    short_grace,  # noqa: F401 (registers the autouse fixture)
    target_of,
)
from tests._bead_stop_save_helpers import (
    Worker,
    canceled_worker,  # noqa: F401 (registers the worker fixture)
    kill,
    worker_factory,  # noqa: F401 (registers the make_worker fixture)
)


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


def test_a_finished_save_is_not_needed_twice(worker: Worker) -> None:
    identity = worker.identity
    assert stop_runner(worker.target).outcome == "stopped"
    assert finish_save(identity).ok
    assert repair_saves(PROJECT) == {}
