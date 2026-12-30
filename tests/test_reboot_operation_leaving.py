"""A planned restart that waits for leaving runners and settling monitors."""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from sase.procs.paths import proc_store_path
from sase.procs.runtime import proc_request_sidecar_path
from sase.reboot.operation_models import Choice, Outcome, Stage, Topic
from tests._reboot_command_helpers import MONITOR_ID, Commands, notices
from tests._reboot_helpers import Agents, change_json, write_json
from tests._reboot_operation_fixtures import (
    called_off,
    empty as empty,
    reboots,
    start_fleet,
)
from tests._reboot_operation_helpers import World


# --- Leaving runners and settling monitors ----------------------------------


def test_the_order_waits_for_a_leaving_runner(
    empty: World, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fleet = start_fleet(empty, tmp_path, monkeypatch, 1)
    (directory,) = tmp_path.glob("sase-home/projects/*/artifacts/ace-run/*/*/*")
    change_json(
        directory / "agent_meta.json", lambda m: m.update(lifecycle_phase="finalizing")
    )
    empty.at[10] = lambda: write_json(directory / "done.json", {"outcome": "completed"})
    empty.at[18] = fleet.live.clear
    reboots(empty)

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
    fleet = start_fleet(empty, tmp_path, monkeypatch, 1)
    (directory,) = tmp_path.glob("sase-home/projects/*/artifacts/ace-run/*/*/*")
    change_json(
        directory / "agent_meta.json", lambda m: m.update(lifecycle_phase="finalizing")
    )
    empty.interactive = interactive
    empty.at[10] = lambda: write_json(directory / "done.json", {"outcome": "completed"})
    reboots(empty)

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
    start_fleet(empty, tmp_path, monkeypatch, 1)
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
    called_off(empty, result)


def test_a_leaving_process_that_comes_back_is_judged_as_its_next_turn(
    empty: World, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fleet = start_fleet(empty, tmp_path, monkeypatch, 1)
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
    reboots(empty)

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
