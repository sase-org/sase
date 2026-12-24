"""Canceling a bead takes its queued launches out of the launch queue."""

from __future__ import annotations

import fcntl
import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from sase.agent.bead_cancel import refuse_canceled_spawn
from sase.agent.bead_stop import BeadAgent, inspect_bead_agents
from sase.agent.bead_stop.launches import cancel_launch
from sase.agent.bead_stop.report import ElsewhereAgent
from sase.agent.bead_stop.targets import LaunchTarget, find_targets
from sase.agent.launch_admission_runtime import make_approved_agent_dispatcher
from sase.agent.launch_admission_store import append_journal, write_unit_receipt
from sase.agent.launch_bead import SASE_LAUNCH_BEAD_ID_ENV
from sase.agent.launch_unit import consume_launch_unit_env
from sase.bead.project import BeadProject
from sase.core.agent_hold_facade import list_agent_holds_without_liveness
from sase.core.agent_launch_wire import HoldFieldsWire
from tests._bead_cancel_helpers import (
    PROJECT,
    CancelWorld,
    cancel_world,  # noqa: F401 (registers the world fixture)
)
from tests._bead_queue_helpers import QueuedLaunch, bead_unit
from tests._bead_stop_helpers import (
    LiveProcess,
    live_process,  # noqa: F401 (registers the process fixture)
)
from tests._launch_admission_helpers import agent_result


def look(*bead_ids: str) -> dict[str, BeadAgent]:
    report = inspect_bead_agents(PROJECT, bead_ids)
    assert report.gaps == ()
    return {agent.name: agent for agent in report.agents}


def queued_target(bead_id: str, name: str = "one") -> LaunchTarget:
    [target] = [
        target
        for target in find_targets(PROJECT, [bead_id]).launches
        if target.launch.name == name
    ]
    return target


def cancel_queued(target: LaunchTarget) -> bool:
    return cancel_launch(target.launch, target.beads_dir)


def crash(*_args: Any) -> Any:
    """Stand in for a coordinator that dies while it dispatches."""
    raise KeyboardInterrupt


# --- The coordinator that owns the bundle ----------------------------------------


def test_a_waiting_coordinator_cancels_only_the_covered_units(
    world: CancelWorld, tmp_path: Path
) -> None:
    epic, phase, _ = world.epic()
    other = world.task()
    held = HoldFieldsWire(future=True)
    queue = QueuedLaunch(
        tmp_path,
        (
            bead_unit("one", phase, order=0, hold=held),
            bead_unit("two", other, order=1),
            bead_unit("three", epic, order=2),
        ),
    )
    moments: list[dict[str, str]] = []

    def while_idle() -> bool:
        moments.append(queue.phases())
        if len(moments) == 1:
            world.cancel(epic)
        return len(moments) == 3

    progress = queue.admit(on_sleep=while_idle)

    # Nothing it waited for has happened, and it canceled them all the same.
    assert moments == [
        {"one": "waiting", "two": "waiting", "three": "waiting"},
        {"one": "cancelled", "two": "waiting", "three": "cancelled"},
        {"one": "cancelled", "two": "waiting", "three": "cancelled"},
    ]
    assert not progress.complete
    assert queue.dispatched == []
    assert list_agent_holds_without_liveness() == []
    sequence = [entry["seq"] for entry in queue.journal()]
    assert sequence == list(range(1, len(sequence) + 1))
    messages = {
        entry["logical_id"]: entry["message"]
        for entry in queue.journal()
        if entry["phase"] == "cancelled"
    }
    assert messages == {
        "one": f"bead {phase} was canceled, so nothing new starts for it",
        "three": f"bead {epic} was canceled, so nothing new starts for it",
    }

    queue.waited = True
    queue.admit()
    assert queue.dispatched == ["two"]


def test_a_waiting_coordinator_does_not_read_the_beads_all_the_time(
    world: CancelWorld, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from sase.agent import bead_cancel

    queue = QueuedLaunch(tmp_path, (bead_unit("one", world.task()),))
    queue.admit()
    reads = 0
    read = bead_cancel.bead_cancel_facts

    def count(*args: Any) -> Any:
        nonlocal reads
        reads += 1
        return read(*args)

    monkeypatch.setattr(bead_cancel, "bead_cancel_facts", count)
    idle = 0

    def while_idle() -> bool:
        nonlocal idle
        idle += 1
        # Idle moments of one second instead of a minute.
        queue.now -= 59
        return idle == 29

    queue.admit(on_sleep=while_idle)

    assert reads == 3


@pytest.mark.parametrize("trouble", ["setting", "store"])
def test_a_coordinator_that_cannot_ask_keeps_the_unit(
    world: CancelWorld, tmp_path: Path, trouble: str
) -> None:
    task = world.task()
    queue = QueuedLaunch(tmp_path, (bead_unit("one", task),))
    queue.admit()
    world.cancel(task)
    if trouble == "setting":
        world.stops_agents(False)
    else:
        world.lose_store(tmp_path)

    queue.admit()

    assert queue.phases() == {"one": "waiting"}


def test_a_cancel_just_before_the_spawn_cancels_the_unit(
    world: CancelWorld, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    task, other = world.task(), world.task()
    queue = QueuedLaunch(
        tmp_path,
        (bead_unit("one", task, waits=()), bead_unit("two", other, order=1, waits=())),
    )
    spawned: list[dict[str, str]] = []

    def launch(_prompt: str, *, extra_env: dict[str, str], **_options: Any) -> Any:
        if not spawned and queue.phases()["one"] == "dispatching":
            world.cancel(task)
        # The first thing that spawning an agent does.
        refuse_canceled_spawn(PROJECT, extra_env, None)
        spawned.append(extra_env)
        return [agent_result(tmp_path)]

    monkeypatch.setattr("sase.agent.launcher.launch_agents_from_cwd", launch)
    progress = queue.admit(
        make_approved_agent_dispatcher(queue.request, admission_dir=queue.root)
    )

    assert progress.complete
    assert queue.phases() == {"one": "cancelled", "two": "launched"}
    assert [env[SASE_LAUNCH_BEAD_ID_ENV] for env in spawned] == [other]
    assert look(task)["one"].outcome == "stopped"


# --- A bundle nobody works on ----------------------------------------------------


def test_an_abandoned_bundle_loses_only_the_covered_unit(
    world: CancelWorld, tmp_path: Path
) -> None:
    task, other = world.task(), world.task()
    held = HoldFieldsWire(future=True)
    queue = QueuedLaunch(
        tmp_path, (bead_unit("one", task, hold=held), bead_unit("two", other, order=1))
    )
    queue.admit()
    assert look(task) == {}
    event = world.cancel(task)

    found = look(task)["one"]
    assert (found.state, found.outcome) == ("launch", "running")
    assert found.reason == "it waits in the launch queue"
    assert (found.launch_bead_id, found.canceled_bead_id) == (task, task)
    assert found.close_event_id == event
    assert inspect_bead_agents(PROJECT, [task]).remaining

    # What it waits for is done, so anything that starts units would start both.
    queue.waited = True
    target = queued_target(task)
    assert cancel_queued(target)

    assert queue.phases() == {"one": "cancelled", "two": "waiting"}
    assert queue.dispatched == []
    assert list_agent_holds_without_liveness() == []
    assert not queue.receipt()["complete"]
    report = inspect_bead_agents(PROJECT, [task])
    [stopped] = report.stopped
    assert stopped.key == found.key
    assert stopped.state == "ended"
    assert not report.remaining

    journal = queue.journal()
    assert cancel_queued(target)
    assert queue.journal() == journal

    queue.admit()
    assert queue.dispatched == ["two"]


def test_a_busy_bundle_is_left_to_its_coordinator(
    world: CancelWorld, tmp_path: Path
) -> None:
    task = world.task()
    queue = QueuedLaunch(tmp_path, (bead_unit("one", task),))
    queue.admit()
    world.cancel(task)
    target = queued_target(task)
    before = queue.journal()

    with queue.lock.open("a+", encoding="utf-8") as coordinator:
        fcntl.flock(coordinator.fileno(), fcntl.LOCK_EX)
        assert not cancel_queued(target)

    assert queue.journal() == before
    assert look(task)["one"].outcome == "running"


@pytest.mark.parametrize("change", ["reopen", "disable"])
def test_a_reopened_bead_keeps_its_queued_launch(
    world: CancelWorld, tmp_path: Path, change: str
) -> None:
    task = world.task()
    queue = QueuedLaunch(tmp_path, (bead_unit("one", task),))
    queue.admit()
    world.cancel(task)
    target = queued_target(task)
    if change == "reopen":
        world.store.open(task)
    else:
        world.stops_agents(False)

    assert cancel_queued(target)

    assert queue.phases() == {"one": "waiting"}


def test_the_callers_store_decides_when_the_usual_one_lags(
    world: CancelWorld, tmp_path: Path
) -> None:
    task = world.task()
    queue = QueuedLaunch(tmp_path, (bead_unit("one", task),))
    queue.admit()
    world.cancel(task)
    with BeadProject.init(tmp_path / "lagging") as lagging:
        world._route(Path(lagging.beads_dir))
        store = Path(world.store.beads_dir)
        [target] = find_targets(PROJECT, [task], beads_dir=store).launches

        assert cancel_queued(target)

    assert queue.phases() == {"one": "cancelled"}


def test_a_launch_on_the_canceled_bead_is_left_alone(
    world: CancelWorld, tmp_path: Path
) -> None:
    epic, phase, _ = world.epic()
    world.cancel(epic)
    queue = QueuedLaunch(tmp_path, (bead_unit("one", phase),))
    queue.admit()

    found = look(epic)["one"]
    assert (found.outcome, found.reason) == (
        "left_alone",
        "it was launched after the cancel",
    )
    assert not inspect_bead_agents(PROJECT, [epic]).remaining
    assert cancel_queued(queued_target(epic))
    queue.waited = True
    queue.admit()
    assert queue.dispatched == ["one"]


# --- A dispatch that nobody finished recording -----------------------------------


def test_a_dispatch_that_broke_off_stays_open_until_its_runner_shows_up(
    world: CancelWorld,
    tmp_path: Path,
    process: LiveProcess,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    task = world.task()
    queue = QueuedLaunch(tmp_path, (bead_unit("one", task, waits=()),))
    env: dict[str, str] = {}

    def spawn_and_die(_prompt: str, *, extra_env: dict[str, str], **_kw: Any) -> Any:
        env.update(extra_env)
        crash()

    monkeypatch.setattr("sase.agent.launcher.launch_agents_from_cwd", spawn_and_die)
    with pytest.raises(KeyboardInterrupt):
        queue.admit(
            make_approved_agent_dispatcher(queue.request, admission_dir=queue.root)
        )
    world.cancel(task)

    assert cancel_queued(queued_target(task))
    assert queue.phases() == {"one": "dispatching"}
    found = look(task)["one"]
    assert found.outcome == "running"
    assert found.reason == "it is being handed to a runner"

    for name, value in env.items():
        monkeypatch.setenv(name, value)
    unit = consume_launch_unit_env()
    # Another launch of the same prompt proves nothing about this one.
    unrelated = {"launch_unit": unit["launch_unit"].replace("req/", "other/")}
    world.turn(task, **process(), **unrelated)
    assert "one" in look(task)
    runner = world.turn(task, **process(), **unit)
    agents = look(task)
    assert "one" not in agents
    assert runner in {agent.key for agent in agents.values()}


def test_a_receipt_settles_a_dispatch_and_covers_the_boot(
    world: CancelWorld, tmp_path: Path, process: LiveProcess
) -> None:
    task = world.task()
    queue = QueuedLaunch(tmp_path, (bead_unit("one", task, waits=()),))
    with pytest.raises(KeyboardInterrupt):
        queue.admit(crash)
    world.cancel(task)
    turn = Path(world.turn(task))
    runner = process()
    write_unit_receipt(
        queue.root,
        logical_id="one",
        fingerprint="f",
        identity="one",
        producer={"artifacts_dir": str(turn), **runner},
    )
    (turn / "agent_meta.json").unlink()
    turn.rmdir()

    # The runner has not even made its directory, so no scan of turns sees it.
    found = look(task)["one"]
    assert (found.state, found.outcome) == ("starting", "running")
    assert found.key == str(turn)
    assert found.reason == "its runner is starting"

    turn.mkdir()
    meta = {"name": "one", "launch_bead_id": task, **runner}
    (turn / "agent_meta.json").write_text(json.dumps(meta), encoding="utf-8")
    [agent] = inspect_bead_agents(PROJECT, [task]).agents
    assert agent.key == str(turn)


# --- Other machines, projects and bundles ----------------------------------------


@pytest.mark.parametrize("answered", [True, False])
def test_a_unit_that_another_machine_has_is_only_listed(
    world: CancelWorld, tmp_path: Path, answered: bool
) -> None:
    task = world.task()
    queue = QueuedLaunch(
        tmp_path, (bead_unit("one", task, waits=(), machine="apollo"),)
    )
    if answered:
        queue.admit()
        world.cancel(task)
    else:
        with pytest.raises(KeyboardInterrupt):
            queue.admit(crash)
        world.cancel(task)
        assert look(task)["one"].outcome == "running"
        # Asking apollo again could start the agent that never started there.
        queue.admit()
        assert queue.dispatched == []
        assert queue.phases() == {"one": "cancelled"}

    report = inspect_bead_agents(PROJECT, [task])

    assert report.agents == ()
    assert report.elsewhere == (ElsewhereAgent("one", "apollo", task),)


def test_the_same_bead_id_in_another_project_does_not_count(
    world: CancelWorld, tmp_path: Path
) -> None:
    task = world.task()
    queue = QueuedLaunch(tmp_path, (bead_unit("one", task),), project="elsewhere")
    queue.admit()
    assert (queue.root / "launch_beads.json").exists()
    world.cancel(task)

    assert look(task) == {}


@pytest.mark.parametrize(
    "damage",
    [
        lambda queue: (queue.root / "launch_beads.json").write_text("{", "utf-8"),
        lambda queue: (queue.bundle / "request.json").unlink(),
    ],
    ids=["beads", "request"],
)
def test_an_unreadable_launch_prevents_the_all_clear(
    world: CancelWorld, tmp_path: Path, damage: Callable[[QueuedLaunch], object]
) -> None:
    task = world.task()
    queue = QueuedLaunch(tmp_path, (bead_unit("one", task),))
    queue.admit()
    world.cancel(task)
    damage(queue)

    report = inspect_bead_agents(PROJECT, [task])

    assert report.agents == ()
    assert report.remaining
    [gap] = report.gaps
    assert gap.startswith("launch req could not be read")


def test_looking_changes_nothing(world: CancelWorld, tmp_path: Path) -> None:
    task = world.task()
    queue = QueuedLaunch(tmp_path, (bead_unit("one", task),))
    queue.admit()
    append_journal(
        queue.root,
        {
            "schema_version": 1,
            "seq": 99,
            "logical_id": "one",
            "phase": "eligible",
            "recorded_at_unix": 1.0,
        },
    )
    world.cancel(task)

    def files() -> dict[Path, tuple[int, bytes]]:
        return {
            path: (path.stat().st_mtime_ns, path.read_bytes())
            for path in queue.bundle.rglob("*")
            if path.is_file()
        }

    before = files()
    assert look(task)["one"].outcome == "running"
    assert files() == before
