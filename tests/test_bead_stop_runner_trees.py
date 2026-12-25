"""Stopping an agent whose processes do not go at the first signal."""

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
from sase.agent.bead_stop import StopResult, inspect_bead_agents, runners, stop_runner
from sase.agent.bead_stop.targets import TurnTarget
from sase.agent.process_tree import process_is_running
from sase.core.process_identity import process_identity_token
from tests._agent_process_tree_helpers import LAUNCHED_RUNNER_PIDS
from tests._bead_cancel_helpers import (
    PROJECT,
    cancel_world,  # noqa: F401 (registers the world fixture)
)
from tests._bead_stop_helpers import (
    live_process,  # noqa: F401 (registers the process fixture)
    update_meta,
)
from tests._bead_stop_runner_helpers import (
    assert_stopped,
    assert_untouched,
    look,
    recorded_signals,  # noqa: F401 (registers the signals fixture)
    short_grace,  # noqa: F401 (registers the autouse fixture)
)
from tests._bead_stop_save_helpers import (
    Worker,
    canceled_worker,  # noqa: F401 (registers the worker fixture)
    kill,
    worker_factory,  # noqa: F401 (registers the make_worker fixture)
)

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


def _refuse_kill_by_pidfd(
    patch: pytest.MonkeyPatch, child: int
) -> dict[str, Callable[..., None]]:
    """Refuse *child* the way the kernel does where Python has pidfd."""
    real = signal.pidfd_send_signal

    def spare_the_child(fd: int, sig: int, *args: Any) -> None:
        name = Path(f"/proc/self/fdinfo/{fd}").read_text(encoding="utf-8")
        if f"Pid:\t{child}\n" in name:
            raise PermissionError("not yours")
        real(fd, sig, *args)

    patch.setattr(signal, "pidfd_send_signal", spare_the_child)
    return {}


def _refuse_kill_by_pid(
    _patch: pytest.MonkeyPatch, child: int
) -> dict[str, Callable[..., None]]:
    """Refuse *child* on the fallback path, which an injected ``kill`` takes."""

    def spare_the_child(pid: int, sig: int) -> None:
        if pid == child:
            raise PermissionError("not yours")
        os.kill(pid, sig)

    return {"kill": spare_the_child}


@pytest.mark.parametrize(
    "refuse_kill",
    [
        pytest.param(
            _refuse_kill_by_pidfd,
            id="pidfd",
            marks=pytest.mark.skipif(
                not (
                    hasattr(signal, "pidfd_send_signal") and hasattr(os, "pidfd_open")
                ),
                reason="this Python was built without pidfd",
            ),
        ),
        pytest.param(_refuse_kill_by_pid, id="kill"),
    ],
)
def test_what_survived_a_kill_is_named(
    make_worker: Callable[..., Worker],
    start_tree: StartTree,
    refuse_kill: Callable[[pytest.MonkeyPatch, int], dict[str, Callable[..., None]]],
) -> None:
    running, child = start_tree(deaf=False, apart=False)
    worker = make_worker(running=running)

    def spare_group(_pgid: int, _sig: int) -> None:
        raise PermissionError("not yours")

    target = worker.target
    with pytest.MonkeyPatch.context() as patch:
        real_signal = runners._signal

        def then_protect(found: TurnTarget) -> StopResult | None:
            told = real_signal(found)
            refused = {"killpg": spare_group, **refuse_kill(patch, child)}
            patch.setattr(
                user_kill,
                "terminate_agent_processes",
                lambda pid, **kwargs: real_terminate(pid, **refused, **kwargs),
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
