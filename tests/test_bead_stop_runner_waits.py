"""Stopping an agent that waits or queues for a canceled bead."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from sase.agent.bead_stop import inspect_bead_agents, runners, stop_runner
from sase.agent.user_kill import has_user_kill_intent
from sase.axe.run_agent_wait_deps import (
    read_ready_result,
    waiting_marker_dependencies_resolved,
)
from sase.axe.run_agent_wait_markers import publish_ready_marker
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
    write_marker,
)
from tests._bead_stop_runner_helpers import (
    assert_stopped,
    recorded_signals,  # noqa: F401 (registers the signals fixture)
    short_grace,  # noqa: F401 (registers the autouse fixture)
    target_of,
)
from tests._bead_stop_save_helpers import (
    Worker,
    canceled_worker,  # noqa: F401 (registers the worker fixture)
    kill,
    worker_factory,  # noqa: F401 (registers the make_worker fixture)
)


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
