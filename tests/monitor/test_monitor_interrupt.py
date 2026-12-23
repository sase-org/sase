"""Interrupt real monitored commands and count the agents that start."""

from __future__ import annotations

import json
import os
import shlex
import signal
import sys
import time
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

from sase.ace.hooks.processes import is_process_running
from sase.monitor.store import stop_monitor
from sase.monitor_interrupt import load_interrupt, save_interrupt

from ._interrupt import (
    MONITOR_ID,
    InterruptWorld,
    interrupt_request,
    kill_leftovers,
    make_interrupt_world,
    python_command,
    stubborn,
    wait_until,
)

NEXT = "Fix what the check reports."


@pytest.fixture
def world(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[InterruptWorld]:
    made = make_interrupt_world(tmp_path, monkeypatch)
    yield made
    kill_leftovers(made)


def _assert_restarted_once(world: InterruptWorld) -> str:
    """Check the one follow-up and its workspace; return its prompt."""
    world.wait_settled()
    [spawn] = world.spawns()
    assert (spawn["workspace_dir"], spawn["workspace_num"]) == (str(world.workspace), 3)
    assert world.meta["monitor_state"] == "stopped"
    assert world.meta["monitor_followup_outcome"] == "launched"
    assert world.meta["monitor_interrupt"]["stopped"] is True
    assert world.done["monitor_interrupt"] == world.meta["monitor_interrupt"]
    assert world.done["status_label"] == world.record.stop_status == "INTERRUPTED"
    return spawn["prompt"]


def test_a_command_that_ignores_the_polite_stop_is_killed(
    world: InterruptWorld,
) -> None:
    world.start(python_command(stubborn("leader.pid")), monitor_next_action=NEXT)
    leader = int(world.wait_file("leader.pid"))

    result = world.interrupt()

    assert (result.status, result.agent_started) == ("stopped", True)
    assert not is_process_running(leader)
    prompt = _assert_restarted_once(world)
    assert prompt.index("◈ BEAD CHANGED · demo-1") < prompt.index("stopped early")
    assert "partial output proves nothing" in prompt
    assert NEXT in prompt


def test_a_child_that_outlives_its_leader_is_killed_too(world: InterruptWorld) -> None:
    child = shlex.quote(stubborn("child.pid"))
    world.start(f"{shlex.quote(sys.executable)} -c {child} & wait")
    survivor = int(world.wait_file("child.pid"))

    result = world.interrupt()

    assert (result.status, result.agent_started) == ("stopped", True)
    assert not is_process_running(survivor)
    # The monitor had no next step of its own.
    assert "Read the change on your bead, then continue" in _assert_restarted_once(
        world
    )


def test_an_ordinary_stop_still_starts_nothing(world: InterruptWorld) -> None:
    child = shlex.quote(stubborn("child.pid"))
    world.start(
        f"{shlex.quote(sys.executable)} -c {child} & wait", monitor_next_action=NEXT
    )
    survivor = int(world.wait_file("child.pid"))

    stop_monitor(world.record)
    world.wait_settled()

    assert world.meta["monitor_state"] == "stopped"
    assert world.meta["monitor_followup_outcome"] == "suppressed"
    assert "monitor_interrupt" not in world.meta
    assert world.done["status_label"] == "MONITORED"
    assert world.spawns() == []
    # The known gap: only an interrupt checks the group after the leader exits.
    assert is_process_running(survivor)


@pytest.mark.parametrize("delay", [0.0, 0.03, 0.1, 0.3])
@pytest.mark.parametrize("next_action", [NEXT, None])
def test_a_stop_that_races_a_normal_finish_starts_one_agent(
    world: InterruptWorld, delay: float, next_action: str | None
) -> None:
    world.start(
        "echo ready > ready; while [ ! -e go ]; do sleep 0.01; done",
        **({"monitor_next_action": next_action} if next_action else {}),
    )
    world.wait_file("ready")

    (world.workspace / "go").touch()
    time.sleep(delay)
    result = world.interrupt()
    world.wait_settled()

    requested = load_interrupt(world.artifacts_dir, MONITOR_ID) is not None
    assert result.status in {"stopped", "finished"}
    # With no next step, a monitor that settled before the request starts nobody.
    assert len(world.spawns()) == (1 if requested or next_action else 0)
    assert world.meta["monitor_state"] in {"stopped", "completed"}


def test_two_interrupts_at_once_start_one_agent(world: InterruptWorld) -> None:
    world.start(python_command(stubborn("leader.pid")), monitor_next_action=NEXT)
    world.wait_file("leader.pid")

    with ThreadPoolExecutor(2) as pool:
        results = list(pool.map(world.interrupt, ["note-a", "note-b"]))

    assert {result.status for result in results} == {"stopped"}
    _assert_restarted_once(world)
    assert world.meta["monitor_interrupt"]["note_event_id"] in {"note-a", "note-b"}


def test_a_prepared_completion_never_runs(world: InterruptWorld) -> None:
    world.start(
        python_command(stubborn("leader.pid")),
        monitor_completion_ref="local:completion/intent.json",
    )
    world.wait_file("leader.pid")

    assert world.interrupt().status == "stopped"

    prompt = _assert_restarted_once(world)
    assert "The completion you prepared did not run" in prompt
    assert "monitor_host_completion_status" not in world.meta


def test_a_command_that_has_not_started_is_skipped(world: InterruptWorld) -> None:
    world.start("echo ran > ran", interrupted_first=True, monitor_next_action=NEXT)

    _assert_restarted_once(world)
    assert not (world.workspace / "ran").exists()


def test_a_supervisor_killed_while_stopping_is_finished_from_the_request(
    world: InterruptWorld,
) -> None:
    world.start(python_command(stubborn("leader.pid")), monitor_next_action=NEXT)
    leader = int(world.wait_file("leader.pid"))
    record = world.record
    assert record.pid is not None
    save_interrupt(world.artifacts_dir, interrupt_request())
    os.kill(record.pid, signal.SIGKILL)
    wait_until(lambda: not is_process_running(record.pid or 0), "still alive")
    assert is_process_running(leader)

    # The next process to look at the monitor settles it. This one is not the
    # supervisor, so the fake launch is installed here as well.
    with pytest.MonkeyPatch.context() as patch:
        _fake_launch_here(world, patch)
        result = world.interrupt("a-later-note")

    assert (result.status, result.agent_started) == ("stopped", True)
    assert not is_process_running(leader)
    _assert_restarted_once(world)
    # The first request is the one that was honored.
    assert world.meta["monitor_interrupt"]["note_event_id"] != "a-later-note"


def _fake_launch_here(world: InterruptWorld, patch: pytest.MonkeyPatch) -> None:
    import sase.monitor.followup as followup
    from sase.agent._agent_session_attach_types import AgentSessionAttachLaunchPlan
    from sase.agent.launch_types import AgentLaunchResult

    plan = json.loads(os.environ["TEST_ATTACH_PLAN"])

    def spawn(**kwargs: object) -> AgentLaunchResult:
        with open(os.environ["TEST_SPAWN_LOG"], "a", encoding="utf-8") as log:
            fields = ("prompt", "workspace_dir", "workspace_num")
            log.write(json.dumps({key: kwargs.get(key) for key in fields}) + "\n")
        return AgentLaunchResult(
            pid=99_999_999,
            workspace_num=3,
            workspace_dir=str(world.workspace),
            output_path="",
            artifacts_dir="",
            agent_name="acme--1",
        )

    patch.setattr(
        followup,
        "resolve_agent_session_attach_plan",
        lambda *_a, **_k: AgentSessionAttachLaunchPlan(**plan),
    )
    patch.setattr(followup, "spawn_agent_subprocess", spawn)
