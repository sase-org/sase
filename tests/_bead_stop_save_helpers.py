"""A canceled turn at work in a real checkout, for the bead stop save tests."""

from __future__ import annotations

import json
import os
import signal
import subprocess
import sys
import time
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest

from sase.agent.bead_stop import find_targets
from sase.agent.bead_stop.targets import TurnTarget
from sase.agent.bead_stop.turn_facts import TurnIdentity
from sase.core.paths import sase_projects_dir
from sase.core.process_identity import process_identity_token
from sase.running_field import WorkspaceClaim, get_claimed_workspaces
from sase.workspace_provider.snapshot import restore_git_snapshot
from tests._agent_process_tree_helpers import LAUNCHED_RUNNER_PIDS
from tests._bead_cancel_helpers import PROJECT, CancelWorld
from tests._bead_stop_helpers import RUNNING, LiveProcess, claim, write_marker

WORKSPACE = 7


def git(repo: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-C", str(repo), *args], check=True, capture_output=True, text=True
    ).stdout


def make_repo(path: Path) -> Path:
    """Create a repository with one committed file, ``tracked.txt``."""
    path.mkdir(parents=True)
    git(path, "init", "-q", "-b", "main")
    git(path, "config", "user.email", "t@example.invalid")
    git(path, "config", "user.name", "T")
    (path / "tracked.txt").write_text("base\n", encoding="utf-8")
    git(path, "add", ".")
    git(path, "commit", "-q", "-m", "base")
    return path


def project_file() -> str:
    return str(sase_projects_dir() / PROJECT / f"{PROJECT}.sase")


def claims() -> list[WorkspaceClaim]:
    return get_claimed_workspaces(project_file())


def write_baseline(turn: str, *repos: Path, scope: str = "run_start") -> None:
    """Record *repos* as the ones the turn could see when it started."""
    write_marker(
        turn,
        "finalizer_baseline.json",
        {
            "schema_version": 1,
            "repositories": [
                {
                    "repo_id": f"external:{repo.name}",
                    "path": str(repo),
                    "kind": "external",
                    "name": repo.name,
                    "scope": scope,
                    "fingerprints": {},
                }
                for repo in repos
            ],
        },
    )


@dataclass
class Worker:
    """One canceled turn with a claim, a process and unfinished work."""

    bead_id: str
    turn: str
    pid: int
    checkout: Path
    linked: Path
    sidecar: Path
    runner: subprocess.Popen[str] | None = None

    def ask_to_finish(self) -> None:
        """Let the runner's model turn end, and wait until it asks to finish."""
        assert self.runner and self.runner.stdin and self.runner.stdout
        self.runner.stdin.write("\n")
        self.runner.stdin.flush()
        assert self.runner.stdout.readline() == "asking\n"

    def finish_answer(self) -> str:
        assert self.runner and self.runner.stdout
        return self.runner.stdout.readline().strip()

    @property
    def target(self) -> TurnTarget:
        [target] = [
            target
            for target in find_targets(PROJECT, [self.bead_id]).targets
            if target.turn.identity.artifacts_dir == self.turn
        ]
        return target

    @property
    def identity(self) -> TurnIdentity:
        return self.target.turn.identity

    @property
    def claim(self) -> WorkspaceClaim | None:
        """Return the claim on the workspace, whoever has it."""
        return next((c for c in claims() if c.workspace_num == WORKSPACE), None)

    @property
    def occupant(self) -> Path:
        return self.checkout / ".sase" / "occupant.json"

    def die(self) -> None:
        kill(self.pid)

    def restored(self, repo: Path, into: Path) -> dict[str, str]:
        """Restore *repo*'s recorded snapshot and return its files."""
        from sase.agent.bead_stop.saved_work import read_saved_work

        work = read_saved_work(self.turn)
        assert work is not None
        [ref] = [saved.ref for saved in work.repos if saved.repo == str(repo)]
        restore_git_snapshot(ref, into)
        return {
            path.name: path.read_text(encoding="utf-8")
            for path in into.iterdir()
            if path.is_file()
        }


MakeWorker = Callable[..., Worker]


def kill(pid: int) -> None:
    from sase.agent.process_tree import process_is_running

    os.kill(pid, signal.SIGKILL)
    deadline = time.monotonic() + 10
    while process_is_running(pid):
        assert time.monotonic() < deadline
        time.sleep(0.01)  # sase-test-wait: polls a real process for its exit


@pytest.fixture(name="make_worker")
def worker_factory(
    world: CancelWorld, process: LiveProcess, tmp_path: Path
) -> MakeWorker:
    """Return a factory for a turn at work on a bead that was then canceled."""

    def make(*, pinned: bool = False, running: dict[str, Any] | None = None) -> Worker:
        checkout = make_repo(tmp_path / "workspaces" / f"{PROJECT}_{WORKSPACE}")
        linked = make_repo(checkout / "sase" / "repos" / "linked" / "core")
        sidecar = make_repo(checkout / "sase" / "repos" / "plans")
        task = world.task()
        running = running or process()
        turn = world.turn(
            task,
            **running,
            **RUNNING,
            workspace_dir=f"{checkout}/",
            workspace_num=WORKSPACE,
        )
        write_baseline(turn, checkout, linked, sidecar)
        claim(turn, WORKSPACE, running["pid"], pinned=pinned)
        world.cancel(task)
        (checkout / ".sase").mkdir()
        worker = Worker(task, turn, running["pid"], checkout, linked, sidecar)
        worker.occupant.write_text(
            json.dumps(
                {
                    "pid": running["pid"],
                    "workflow": "ace(run)",
                    "project": PROJECT,
                    "workspace_num": WORKSPACE,
                    "artifacts_timestamp": Path(turn).name,
                    "cl_name": PROJECT,
                }
            ),
            encoding="utf-8",
        )
        # The checkouts of real projects keep SASE's own files out of Git.
        exclude = checkout / ".git" / "info" / "exclude"
        exclude.write_text(".sase/\nsase/repos/\n", encoding="utf-8")
        return worker

    return make


@pytest.fixture(name="worker")
def canceled_worker(make_worker: MakeWorker) -> Worker:
    return make_worker()


class Killed(BaseException):
    """The process died here. Not an ``Exception``, so nothing recovers."""


@pytest.fixture(name="kill_after")
def kill_after_call(monkeypatch: pytest.MonkeyPatch) -> Callable[..., None]:
    """Return a function that lets a call take effect and then kills."""

    def arrange(where: str, step: Callable[[], object], *, call: int = 1) -> None:
        module, name = where.rsplit(".", 1)
        real = getattr(__import__(module, fromlist=[name]), name)
        calls = 0

        def dies(*args: Any, **kwargs: Any) -> Any:
            nonlocal calls
            result = real(*args, **kwargs)
            calls += 1
            if calls == call:
                raise Killed
            return result

        with monkeypatch.context() as patched:
            patched.setattr(where, dies)
            with pytest.raises(Killed):
                step()

    return arrange


_RUNNER = """
import select, sys
from sase.axe.run_agent_runner_signals import install_workspace_release_sigterm_handler
from sase.axe.runner_signals import was_killed
from sase.turns.finish_boundary import TurnStoppedError, begin_finish
project_file, num, checkout, patch = sys.argv[1:]
print("ready", flush=True)
turn = sys.stdin.readline().strip()
install_workspace_release_sigterm_handler(
    project_file=project_file, workspace_num=int(num), workflow_name="ace(run)",
    cl_name=patch, is_home_mode=False, workspace_dir=checkout,
    artifacts_dir_getter=lambda: turn,
)
print("installed", flush=True)
while not was_killed():
    # One more line on stdin means that the model is done.
    if select.select([sys.stdin], [], [], 0.01)[0] and sys.stdin.readline():
        print("asking", flush=True)
        try:
            begin_finish(turn)
        except TurnStoppedError:
            print("stopped", flush=True)
            break
        print("finishing", flush=True)
"""


@pytest.fixture(name="real_runner")
def runner_process(
    world: CancelWorld, make_worker: MakeWorker, tmp_path: Path
) -> Iterator[Worker]:
    """Return a worker whose process has the runner's real signal handler.

    Its :attr:`Worker.runner` answers whether it may finish its turn.
    """
    env = {k: v for k, v in os.environ.items() if k != "SASE_ARTIFACTS_DIR"}
    checkout = tmp_path / "workspaces" / f"{PROJECT}_{WORKSPACE}"
    args = [project_file(), str(WORKSPACE), str(checkout), PROJECT]
    child = subprocess.Popen(
        [sys.executable, "-c", _RUNNER, *args],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        text=True,
        env=env,
        start_new_session=True,
    )
    assert child.stdin is not None and child.stdout is not None
    LAUNCHED_RUNNER_PIDS.add(child.pid)
    try:
        assert child.stdout.readline() == "ready\n"
        worker = make_worker(
            running={
                "pid": child.pid,
                "process_identity": process_identity_token(child.pid),
            }
        )
        child.stdin.write(f"{worker.turn}\n")
        child.stdin.flush()
        assert child.stdout.readline() == "installed\n"
        worker.die = lambda: _terminate(child)  # type: ignore[method-assign]
        worker.runner = child
        yield worker
    finally:
        child.kill()
        child.communicate()


def _terminate(child: subprocess.Popen[str]) -> None:
    child.send_signal(signal.SIGTERM)
    assert child.wait(timeout=30) == 0
