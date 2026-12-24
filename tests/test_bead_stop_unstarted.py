"""A canceled bead's staged monitors, and epics created outside of a session."""

from __future__ import annotations

import os
from collections.abc import Callable, Iterator
from pathlib import Path

import pytest

from sase.agent.bead_stop import (
    MemberStop,
    find_targets,
    inspect_bead_agents,
    stop_member,
)
from sase.agent.bead_stop.targets import TurnTarget
from sase.agent.launch_bead import LAUNCH_BEAD_CLOSE_EVENT_FIELD
from sase.agent.staged_handoff import (
    acquire_adoption_lock,
    discard_staged_handoff,
    read_staged_handoff,
)
from sase.bead.epic_launch import build_epic_launch_argv
from sase.core.process_identity import process_identity_token
from sase.core.tool_run import tool_run_show
from sase.dev_update.code_swap_lock import guarded_exec_argv
from sase.monitor.start_stage import launch_from_persisted_payload, stage_monitor
from sase.procs import Proc, get_proc
from sase.procs.request import ProcSubmitRequest
from sase.procs.runner import kill_proc
from sase.procs.submission import submit_proc_request
from tests._bead_cancel_helpers import (
    PROJECT,
    CancelWorld,
    cancel_world,  # noqa: F401 (registers the world fixture)
    read_json,
)
from tests._bead_stop_helpers import RUNNING, finish, update_meta
from tests.monitor._join_helpers import reserve_detached_run
from tests.monitor._start_stage import stage_env, stage_request

# --- Monitors that the host has yet to start --------------------------------------------


@pytest.fixture(name="staged")
def staged_monitor(
    world: CancelWorld, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> tuple[str, str, str]:
    """Stage a monitor for a bead that is then canceled.

    Returns the bead, the starter and the monitor. The starter is this process.
    """
    task = world.task()
    dirs = stage_env(tmp_path, monkeypatch)
    update_meta(
        dirs[0],
        launch_bead_id=task,
        process_identity=process_identity_token(os.getpid()),
    )
    monitor = stage_monitor(stage_request(tmp_path)).record.artifacts_dir
    dirs.append(monitor)
    world.cancel(task)
    return task, dirs[0], monitor


def target_of(bead_id: str, turn: str) -> TurnTarget:
    [target] = [
        target
        for target in find_targets(PROJECT, [bead_id]).targets
        if target.turn.identity.artifacts_dir == turn
    ]
    return target


def test_an_unstarted_monitor_is_dropped_and_never_starts(
    staged: tuple[str, str, str],
) -> None:
    task, starter, monitor = staged

    stop = stop_member(target_of(task, monitor))

    reason = f"bead {task} was canceled"
    assert (stop.status, stop.reason) == ("stopped", reason)
    assert read_staged_handoff(starter) is None
    assert read_json(monitor, "agent_meta.json")["monitor_state"] == "stopped"
    assert get_proc(read_json(monitor, "agent_meta.json")["monitor_id"]) is None
    [agent] = [
        agent
        for agent in inspect_bead_agents(PROJECT, [task]).agents
        if agent.key == monitor
    ]
    assert (agent.outcome, agent.reason, agent.remaining) == ("stopped", reason, False)


def test_a_start_that_is_being_decided_is_left_to_the_host(
    staged: tuple[str, str, str],
) -> None:
    task, starter, monitor = staged
    target = target_of(task, monitor)
    with acquire_adoption_lock(Path(starter)):
        stop = stop_member(target)
    assert stop == MemberStop("pending", "the host is deciding whether to start it")
    assert read_staged_handoff(starter) is not None
    assert stop_member(target).status == "stopped"


def test_a_monitor_that_is_still_being_staged_is_left_for_later(
    staged: tuple[str, str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    task, starter, monitor = staged
    target = target_of(task, monitor)
    discard_staged_handoff(starter)
    assert stop_member(target) == MemberStop("pending", "it is still being staged")
    # A starter that died before it published the handoff leaves only this.
    monkeypatch.setattr("sase.agent.names.is_process_alive", lambda *_args: False)
    assert stop_member(target).status == "stopped"


def test_a_monitor_that_was_started_meanwhile_is_stopped_as_a_running_one(
    staged: tuple[str, str, str],
) -> None:
    task, _starter, monitor = staged
    target = target_of(task, monitor)
    record = launch_from_persisted_payload(monitor)
    assert record.monitor_state == "running"
    first = stop_member(target)
    assert first.status == "pending" and not first.touched
    assert stop_member(target_of(task, monitor)).status in {"stopped", "ended"}


def test_a_joined_run_that_still_goes_on_is_not_forgotten(
    world: CancelWorld, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """It belongs to another process, and may still write to the workspace."""
    task = world.task()
    dirs = stage_env(tmp_path, monkeypatch)
    update_meta(dirs[0], launch_bead_id=task)
    run_id = reserve_detached_run("--", "true", agent="acme")
    monitor = stage_monitor(
        stage_request(tmp_path, join_run_id=run_id)
    ).record.artifacts_dir
    dirs.append(monitor)
    world.cancel(task)

    stop = stop_member(target_of(task, monitor))

    assert tool_run_show(run_id)["run"]["state"] == "created"
    assert (stop.status, stop.reason) == (
        "pending",
        f"tool run {run_id} may still be running",
    )


# --- Epics that a background process creates ----------------------------------------------


StartLaunch = Callable[..., Proc]


@pytest.fixture(name="start_launch")
def epic_launch_factory(world: CancelWorld, tmp_path: Path) -> Iterator[StartLaunch]:
    """Return a factory for real processes that pass for ``sase bead work``."""
    started: list[Proc] = []

    def start(
        planner: str, *, parent: str | None = None, project: str = PROJECT
    ) -> Proc:
        plan = tmp_path / f"plan-{len(started)}.md"
        head = f"---\nparent_bead: {parent}\n---\n" if parent else ""
        plan.write_text(f"{head}# Plan\n", encoding="utf-8")
        # The real wrapper around the command, with a script that only waits.
        argv = guarded_exec_argv(build_epic_launch_argv(plan, artifacts_dir=planner))
        script = tmp_path / Path(argv[1]).name
        script.write_text("exec sleep 600\n", encoding="utf-8")
        proc = submit_proc_request(
            ProcSubmitRequest(
                argv=["/bin/sh", str(script), *argv[2:]],
                label="Epic launch",
                cwd=str(tmp_path),
                origin="api",
                project=project,
                tags=("epic", "launch"),
            )
        )
        started.append(proc)
        return proc

    yield start
    for proc in started:
        kill_proc(proc.proc_id)


def test_an_epic_launch_without_a_session_is_waited_for(
    world: CancelWorld, start_launch: StartLaunch
) -> None:
    task = world.task()
    proc = start_launch(finish(world.turn(task)))
    event = world.cancel(task)

    report = inspect_bead_agents(PROJECT, [task])

    [launch] = report.left_to_finish
    assert (launch.key, launch.state) == (f"proc:{proc.proc_id}", "epic_launch")
    assert (launch.canceled_bead_id, launch.close_event_id) == (task, event)
    assert report.remaining and not report.gaps

    # Once the epic exists, its agents are found like any others.
    _epic, phase, _ = world.epic(task)
    worker = world.turn(phase, **RUNNING, pid=2**22 + 1)
    kill_proc(proc.proc_id)
    report = inspect_bead_agents(PROJECT, [task])
    assert not report.left_to_finish
    assert worker in {agent.key for agent in report.agents}


def test_the_bead_an_epic_goes_below_covers_it_too(
    world: CancelWorld, start_launch: StartLaunch
) -> None:
    planned_for, parent = world.task(), world.task()
    start_launch(finish(world.turn(planned_for)), parent=parent)
    world.cancel(parent)
    [launch] = inspect_bead_agents(PROJECT, [parent]).left_to_finish
    assert launch.canceled_bead_id == parent


def test_epic_launches_that_the_cancel_does_not_cover(
    world: CancelWorld, start_launch: StartLaunch
) -> None:
    task, other = world.task(), world.task()
    known = {LAUNCH_BEAD_CLOSE_EVENT_FIELD: world.cancel(task)}
    start_launch(finish(world.turn(other)))
    start_launch(finish(world.turn(task)), project="elsewhere")
    start_launch(finish(world.turn(task, **known)))
    report = inspect_bead_agents(PROJECT, [task])
    assert not report.left_to_finish and not report.remaining


def test_an_epic_launch_that_cannot_be_read_prevents_an_all_clear(
    world: CancelWorld, start_launch: StartLaunch
) -> None:
    task = world.task()
    ended = finish(world.turn(task))
    planner = world.turn(world.task())
    (Path(planner) / "agent_meta.json").write_text("{", encoding="utf-8")
    start_launch(planner)
    world.cancel(task)
    report = inspect_bead_agents(PROJECT, [task])
    assert any(
        "the epic launch Epic launch could not be read" in g for g in report.gaps
    )
    # The turns that can be read are still found.
    assert ended in {agent.key for agent in report.agents} and report.remaining
