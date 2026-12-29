"""Stopping the monitor of a canceled bead, with real supervisors and commands."""

from __future__ import annotations

import os
import shlex
import signal
import subprocess
import sys
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest

from sase.agent.bead_stop import (
    MemberStop,
    find_targets,
    finish_save,
    inspect_bead_agents,
    members,
    prepare_save,
    stop_member,
)
from sase.agent.bead_stop.targets import TurnTarget
from sase.agent.process_tree import process_is_running
from sase.monitor.exact_stop import stop_current_monitor
from sase.monitor.store import read_monitor_marker
from sase.running_field import WorkspaceClaim
from sase.workspace_provider.snapshot import restore_git_snapshot
from tests._bead_cancel_helpers import (
    PROJECT,
    CancelWorld,
    cancel_world,  # noqa: F401 (registers the world fixture)
)
from tests._bead_stop_helpers import (
    LiveProcess,
    finish,
    live_process,  # noqa: F401 (registers the process fixture)
    monitor_turn,
    update_meta,
)
from tests._bead_stop_save_helpers import git, kill, write_baseline
from tests.monitor._interrupt import (
    InterruptWorld,
    kill_leftovers,
    make_interrupt_world,
    python_command,
    stubborn,
    wait_until,
)

NEXT = "Fix what the check reports."

#: Writes one more line when it is asked to stop, and says when it is ready.
_LAST_WRITE = """\
import pathlib, signal, sys, time
def stop(*_):
    pathlib.Path("tracked.txt").write_text("last\\n")
    sys.exit(1)
signal.signal(signal.SIGTERM, stop)
pathlib.Path("leader.pid").write_text(f"{__import__('os').getpid()}\\n")
time.sleep(600)
"""


@dataclass
class CanceledMonitor:
    """A running monitor in a workspace with unfinished work, and its bead."""

    lane: InterruptWorld
    bead_id: str

    @property
    def target(self) -> TurnTarget:
        [target] = [
            target
            for target in find_targets(PROJECT, [self.bead_id]).targets
            if target.turn.identity.artifacts_dir == self.lane.artifacts_dir
        ]
        return target

    @property
    def is_untouched(self) -> bool:
        """Return whether it runs as before, with its claim as it was."""
        claim = self.lane.claim()
        return (
            self.lane.record.monitor_state == "running"
            and process_is_running(self.lane.record.pid or 0)
            and "monitor_followup_canceled_reason" not in self.lane.meta
            and claim is not None
            and not claim.pinned
        )


MakeMonitor = Callable[..., CanceledMonitor]


@pytest.fixture(name="make_monitor")
def monitor_factory(
    world: CancelWorld, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> Iterator[MakeMonitor]:
    lane = make_interrupt_world(tmp_path, monkeypatch)
    repo = lane.workspace
    git(repo, "init", "-q", "-b", "main")
    git(repo, "config", "user.email", "t@example.invalid")
    git(repo, "config", "user.name", "T")
    (repo / "tracked.txt").write_text("base\n", encoding="utf-8")
    git(repo, "add", ".")
    git(repo, "commit", "-q", "-m", "base")
    (repo / ".git" / "info" / "exclude").write_text("*.pid\n", encoding="utf-8")

    def make(script: str, *, named: bool = True, **meta: Any) -> CanceledMonitor:
        task = world.task()
        clan = {"agent_clan": "old", "agent_clan_generation": "g1"}
        if not named:
            finish(world.turn(bead_id=task, **clan))
        (repo / "tracked.txt").write_text("carried\n", encoding="utf-8")
        bead = {"launch_bead_id": task} if named else clan
        lane.start(
            script,
            **{"bead_id": None, "monitor_next_action": NEXT, **bead, **meta},
        )
        write_baseline(lane.artifacts_dir, repo)
        world.cancel(task)
        return CanceledMonitor(lane, task)

    yield make
    if lane.artifacts_dir:
        record = read_monitor_marker(PROJECT, lane.artifacts_dir)
        if record is not None and record.monitor_state == "running":
            stop_current_monitor(record)
    kill_leftovers(lane)


def restored(stop: MemberStop, into: Path) -> str:
    assert stop.save is not None and not stop.save.errors
    [saved] = stop.save.saved
    restore_git_snapshot(saved.ref, into)
    return (into / "tracked.txt").read_text(encoding="utf-8")


@pytest.mark.parametrize("named", [True, False], ids=["launch-bead", "older-clan"])
def test_a_running_monitor_stops_and_starts_nobody(
    make_monitor: MakeMonitor, tmp_path: Path, named: bool
) -> None:
    monitor = make_monitor(python_command(_LAST_WRITE), named=named)
    lane = monitor.lane
    command = int(lane.wait_file("leader.pid"))
    supervisor = lane.record.pid
    assert supervisor is not None

    stop = stop_member(monitor.target)

    reason = f"bead {monitor.bead_id} was canceled"
    assert (stop.status, stop.reason) == ("stopped", reason)
    assert not process_is_running(command) and not process_is_running(supervisor)
    assert lane.meta["monitor_state"] == "stopped"
    assert lane.meta["monitor_followup_outcome"] == "suppressed"
    assert lane.done["monitor_followup_canceled_reason"] == reason
    assert lane.spawns() == []
    # What it still wrote while it was stopping is saved as well.
    assert restored(stop, tmp_path / "restored") == "last\n"
    assert lane.claim() is None

    report = inspect_bead_agents(PROJECT, [monitor.bead_id])
    [agent] = [agent for agent in report.agents if agent.key == lane.artifacts_dir]
    assert (agent.outcome, agent.reason) == ("stopped", reason)
    assert not report.remaining
    assert stop_member(monitor.target).status == "stopped"


def test_a_child_that_ignores_the_stop_is_ended_too(make_monitor: MakeMonitor) -> None:
    child = shlex.quote(stubborn("child.pid"))
    monitor = make_monitor(f"{shlex.quote(sys.executable)} -c {child} & wait")
    survivor = int(monitor.lane.wait_file("child.pid"))
    assert stop_member(monitor.target).status == "stopped"
    assert not process_is_running(survivor)


def test_a_child_that_cannot_be_ended_keeps_the_workspace(
    make_monitor: MakeMonitor,
) -> None:
    child = shlex.quote(stubborn("child.pid"))
    monitor = make_monitor(f"{shlex.quote(sys.executable)} -c {child} & wait")
    survivor = int(monitor.lane.wait_file("child.pid"))
    identity = monitor.target.turn.identity
    with pytest.MonkeyPatch.context() as patched:
        patched.setattr("sase.monitor.leftovers.clear_group", lambda _pgid: False)
        stop = stop_member(monitor.target)

    assert (stop.status, stop.survivor_pids) == ("pending", (survivor,))
    claim = monitor.lane.claim()
    assert claim is not None and claim.pinned
    # Nobody else may give the workspace away while it runs either.
    refused = finish_save(identity)
    assert (refused.ok, refused.survivor_pids) == (False, (survivor,))
    assert inspect_bead_agents(PROJECT, [monitor.bead_id]).remaining

    assert stop_member(monitor.target).status == "stopped"
    assert not process_is_running(survivor) and monitor.lane.claim() is None


def test_a_supervisor_that_hangs_is_replaced_by_recovery(
    make_monitor: MakeMonitor, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("sase.procs._submission_stop._STOP_WAIT_SECONDS", 0.5)
    monitor = make_monitor(python_command(_LAST_WRITE))
    monitor.lane.wait_file("leader.pid")
    supervisor = monitor.lane.record.pid
    assert supervisor is not None
    os.kill(supervisor, signal.SIGSTOP)

    stop = stop_member(monitor.target)

    assert stop.status in {"stopped", "pending"}
    if stop.status == "pending":
        stop = stop_member(monitor.target)
    assert stop.status == "stopped" and not process_is_running(supervisor)
    assert monitor.lane.spawns() == [] and monitor.lane.claim() is None


def test_a_monitor_that_does_not_stop_stays_pending(
    make_monitor: MakeMonitor, monkeypatch: pytest.MonkeyPatch
) -> None:
    from sase.monitor import exact_stop

    monitor = make_monitor("sleep 600")
    supervisor = monitor.lane.record.pid
    assert supervisor is not None
    blocked = exact_stop._ExactMonitorStop(
        success=False, survivors=(supervisor,), error="it did not stop"
    )
    with pytest.MonkeyPatch.context() as patched:
        patched.setattr(exact_stop, "stop_exact_monitor", lambda _target: blocked)
        stop = stop_member(monitor.target)
    assert stop == MemberStop("pending", "it did not stop", (supervisor,), touched=True)
    claim = monitor.lane.claim()
    assert claim is not None and claim.pinned
    assert stop_member(monitor.target).status == "stopped"


def test_a_command_that_ended_first_was_not_stopped(
    make_monitor: MakeMonitor,
) -> None:
    monitor = make_monitor("true", monitor_next_action=None)
    monitor.lane.wait_settled()
    supervisor = monitor.lane.record.pid or 0
    wait_until(lambda: not process_is_running(supervisor), "it never exited")
    stop = stop_member(monitor.target)
    assert (stop.status, stop.reason) == ("ended", None)


def test_a_reopened_bead_keeps_its_monitor(
    world: CancelWorld, make_monitor: MakeMonitor, monkeypatch: pytest.MonkeyPatch
) -> None:
    monitor = make_monitor("sleep 600")

    def save_and_reopen(target: TurnTarget) -> Any:
        saved = prepare_save(target)
        world.store.open(monitor.bead_id)
        return saved

    monkeypatch.setattr(members, "prepare_save", save_and_reopen)
    assert stop_member(monitor.target).status == "left_alone"
    assert monitor.is_untouched


def test_a_commit_that_the_host_started_is_finished(make_monitor: MakeMonitor) -> None:
    monitor = make_monitor("sleep 600")
    update_meta(monitor.lane.artifacts_dir, monitor_host_completion_status="finalizing")
    report = inspect_bead_agents(PROJECT, [monitor.bead_id])
    assert [agent.state for agent in report.left_to_finish] == ["finishing"]
    stop = stop_member(monitor.target)
    assert stop == MemberStop("finishing", "SASE is already committing its work")
    assert monitor.is_untouched


def test_an_epic_launch_is_never_interrupted(make_monitor: MakeMonitor) -> None:
    monitor = make_monitor(
        "sleep 600", monitor_execution_argv=["sase", "bead", "work", "plan.md"]
    )
    stop = stop_member(monitor.target)
    assert stop == MemberStop("finishing", "SASE is creating an epic for it")
    assert monitor.is_untouched


@pytest.mark.parametrize("lost", ["supervisor", "caller"])
def test_a_crash_is_picked_up_by_the_next_call(
    make_monitor: MakeMonitor, tmp_path: Path, lost: str
) -> None:
    monitor = make_monitor(python_command(_LAST_WRITE))
    command = int(monitor.lane.wait_file("leader.pid"))
    if lost == "supervisor":
        kill(monitor.lane.record.pid or 0)
    else:
        with pytest.MonkeyPatch.context() as patched:
            patched.setattr(members, "finish_save", _crash)
            assert stop_member(monitor.target).status == "pending"
        claim = monitor.lane.claim()
        assert claim is not None and claim.pinned

    stop = stop_member(monitor.target)

    assert stop.status == "stopped" and not process_is_running(command)
    assert restored(stop, tmp_path / "restored") == "last\n"
    assert monitor.lane.spawns() == [] and monitor.lane.claim() is None


def _crash(*_args: Any, **_kwargs: Any) -> Any:
    raise RuntimeError("the process died here")


# --- The exact monitor -----------------------------------------------------------------


def test_a_recycled_supervisor_pid_is_not_signalled(
    world: CancelWorld, process: LiveProcess
) -> None:
    task = world.task()
    stranger = process()["pid"]
    monitor_turn(
        world, task, "running", pid=stranger, monitor_supervisor_identity="boot:1"
    )
    world.cancel(task)
    [target] = find_targets(PROJECT, [task]).targets
    assert not target.turn.alive

    assert stop_member(target).status == "ended"

    assert process_is_running(stranger)
    [agent] = inspect_bead_agents(PROJECT, [task]).agents
    assert not agent.remaining and not agent.survivor_pids


@pytest.mark.parametrize(
    "changed", [{"monitor_id": "monitor-2"}, {"monitor_supervisor_identity": "boot:2"}]
)
def test_a_monitor_that_was_replaced_is_not_signalled(
    world: CancelWorld, process: LiveProcess, changed: dict[str, Any]
) -> None:
    task = world.task()
    supervisor = process()
    turn = monitor_turn(
        world,
        task,
        "running",
        pid=supervisor["pid"],
        monitor_supervisor_identity=supervisor["process_identity"],
    )
    world.cancel(task)
    [target] = find_targets(PROJECT, [task]).targets
    update_meta(turn, **changed)
    stop = stop_member(target)
    assert stop == MemberStop("pending", "another turn occupies it now")
    assert process_is_running(supervisor["pid"])


def test_a_recycled_process_group_is_not_the_commands(tmp_path: Path) -> None:
    from sase.monitor.leftovers import end_leftovers, leftover_pids

    def group(**env: str) -> subprocess.Popen[bytes]:
        return subprocess.Popen(
            ["sleep", "300"], start_new_session=True, env={**os.environ, **env}
        )

    ours, stranger = group(SASE_MONITOR_ID="mine"), group(SASE_MONITOR_ID="other")
    try:
        meta = {"monitor_id": "mine", "monitor_pgid": stranger.pid}
        assert end_leftovers(str(tmp_path), meta) == ()
        assert stranger.poll() is None
        meta["monitor_pgid"] = ours.pid
        assert leftover_pids(str(tmp_path), meta) == (ours.pid,)
        assert end_leftovers(str(tmp_path), meta) == ()
        assert ours.wait(timeout=30) != 0
    finally:
        for child in (ours, stranger):
            child.kill()
            child.wait()


def test_the_claim_of_somebody_else_is_never_released(
    make_monitor: MakeMonitor,
) -> None:
    """The workspace can change hands while the monitor is stopping."""
    monitor = make_monitor("sleep 600")
    target = monitor.target
    path = Path(monitor.lane.project_file)
    claim = monitor.lane.claim()
    assert claim is not None
    other = WorkspaceClaim(3, "ace(run)", "acme", os.getpid(), "20260812130000")

    def give_away(turn: Any, reason: str) -> Any:
        [line] = [
            line for line in path.read_text().splitlines() if "ace-monitor" in line
        ]
        path.write_text(path.read_text().replace(line, other.to_line()))
        return real_stop(turn, reason)

    real_stop = members._stop_monitor
    with pytest.MonkeyPatch.context() as patched:
        patched.setattr(members, "_stop_monitor", give_away)
        stop = stop_member(target)

    left = monitor.lane.claim()
    assert left is not None and left.pid == other.pid and not left.pinned
    # Nothing vouches for its last changes, so it is not reported as saved.
    assert stop.status == "pending" or (stop.save is not None and stop.save.errors)
    assert monitor.lane.meta["monitor_state"] == "stopped"
