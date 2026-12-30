"""Returns of cut-off agents with real processes, and launchers that really die.

The launcher, the core, the claims and the restart record are real. The runner
is a small process that asks for its permission like the real one, writes what a
runner's boot writes to its turn, and then does what the test wants. It notes
when it was created and when it began, so a test can count both.
"""

from __future__ import annotations

import json
import os
import signal
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from sase.core.paths import sase_projects_dir, sase_subdir
from sase.reboot import replay
from sase.reboot.launch import Launch, LaunchRecord
from sase.reboot.replay import ReturnResult, bring_back, settle_launches
from sase.running_field import WorkspaceClaim, get_claimed_workspaces
from tests._reboot_helpers import PROJECT, Agents, Machine

#: No process has this PID, whatever the machine is doing.
DEAD_PID = 2**22 + 7

RUNNER = r"""
import json, os, sys, time
from pathlib import Path

notes = Path(os.environ["REPLAY_NOTES"])


def note(what):
    with notes.open("a") as stream:
        stream.write(f"{what} {os.getpid()}\n")


note("created")
from sase.core import process_identity

process_identity.current_boot_id = lambda: os.environ["REPLAY_BOOT"]
from sase.axe.run_agent_runner_return import take_up_return

mode = os.environ["REPLAY_MODE"]
if mode == "die":
    sys.exit("no luck")
while mode == "late" and not notes.with_name("go_on").exists():
    time.sleep(0.02)
assert take_up_return(sys.argv)
assert "SASE_AGENT_RETURN_ID" not in os.environ
note("began")
if mode == "vanish":
    os._exit(1)
turn = Path(os.environ["REPLAY_TURN"])
meta = json.loads((turn / "agent_meta.json").read_text())
meta["pid"] = os.getpid()
meta["process_identity"] = process_identity.process_identity_token(os.getpid())
(turn / "meta.tmp").write_text(json.dumps(meta))
(turn / "meta.tmp").replace(turn / "agent_meta.json")
print("waiting again", flush=True)
if mode == "finish":
    (turn / "done.json").write_text(json.dumps({"outcome": "completed"}))
    sys.exit(0)
time.sleep(120)
"""


class Returns:
    """Agents that wait on a :class:`Machine`, and the processes of their return."""

    def __init__(
        self, machine: Machine, root: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        self.machine = machine
        self.agents = Agents(machine, root)
        self.monkeypatch = monkeypatch
        self._turns: list[Path] = []
        self._notes = root / "notes.txt"
        script = root / "runner.py"
        script.write_text(RUNNER, encoding="utf-8")
        for target, value in (
            ("sase.agent.launch_spawn._get_runner_script", lambda: str(script)),
            ("sase.config.require_agent_owner_identity", lambda: None),
            (
                "sase.agent.names.planned_registered_name_belongs_to_artifact",
                lambda *_args: True,
            ),
        ):
            monkeypatch.setattr(target, value)
        monkeypatch.setenv("REPLAY_NOTES", str(self._notes))
        self.runner_does("wait")

    # --- The machine --------------------------------------------------------

    def waiting(self, name: str = "waiting", **options: Any) -> Path:
        turn = self.agents.waiting(name, pid=DEAD_PID, **options)
        self._turns.append(turn)
        return turn

    def reboot(self, boot_id: str, *, after: float = 86_400.0) -> None:
        """Take every process down, as a loss of power would, and boot."""
        self.stop_processes()
        for turn in self._turns:
            # The runners wrote to it by the real clock.
            self.agents.touch(turn)
        self.machine.boot(boot_id, after=after)
        self.monkeypatch.setenv("REPLAY_BOOT", boot_id)

    def reboot_and_scan(self, boot_id: str) -> None:
        self.reboot(boot_id)
        assert self.machine.scan().complete

    def runner_does(self, mode: str) -> None:
        self.monkeypatch.setenv("REPLAY_MODE", mode)

    def let_late_runner_go_on(self) -> None:
        self._notes.with_name("go_on").touch()

    # --- Returns ------------------------------------------------------------

    def bring(self, turn: Path, *, seconds: float = 45.0) -> ReturnResult:
        self.monkeypatch.setenv("REPLAY_TURN", str(turn))
        return bring_back(self.machine.store, str(turn), seconds=seconds)

    def settle(self) -> list[str]:
        return [result.outcome for result in settle_launches(self.machine.store)]

    def settle_when_decided(self) -> list[str]:
        """Settle as often as the job would until nothing is under way."""
        deadline = time.monotonic() + 45
        while (outcomes := self.settle()) and "starting" in outcomes:
            assert time.monotonic() < deadline, "the launch never settled"
            time.sleep(0.05)  # sase-test-wait: polls a real runner process
        return outcomes

    def bring_and_die(self, turn: Path, target: object, name: str) -> None:
        """Bring the agent back from a process that dies when it calls *name*."""
        self.monkeypatch.setenv("REPLAY_TURN", str(turn))

        def launcher() -> None:
            setattr(target, name, lambda *_args, **_kwargs: os._exit(9))
            bring_back(self.machine.store, str(turn), seconds=45)

        assert in_other_process(launcher)() == 9

    # --- What happened ------------------------------------------------------

    def processes(self, what: str = "created") -> list[int]:
        """Return the runners that were created, or that began."""
        if not self._notes.exists():
            return []
        lines = self._notes.read_text(encoding="utf-8").splitlines()
        return [int(line.split()[1]) for line in lines if line.startswith(what)]

    def wait_for(self, count: int, what: str) -> None:
        deadline = time.monotonic() + 45
        while len(self.processes(what)) < count:
            assert time.monotonic() < deadline, f"{what}: {self.processes(what)}"
            time.sleep(0.02)  # sase-test-wait: polls a real runner process

    def wait_until_gone(self, pid: int) -> None:
        deadline = time.monotonic() + 45
        while _is_alive(pid):
            assert time.monotonic() < deadline, f"{pid} is still running"
            time.sleep(0.02)  # sase-test-wait: polls a real runner process

    def row(self, turn: Path) -> dict[str, Any]:
        record = self.machine.state().record
        assert record is not None
        row: dict[str, Any] = record["agents"][str(turn)]
        return row

    def launch_record(self, turn: Path) -> LaunchRecord:
        return Launch(self.row(turn)["launch_id"]).read()

    def claims(self) -> dict[str, WorkspaceClaim]:
        """Return the claims, by the launch they were made for."""
        project_file = sase_projects_dir() / PROJECT / f"{PROJECT}.sase"
        return {
            str(claim.artifacts_timestamp): claim
            for claim in get_claimed_workspaces(str(project_file))
        }

    def assert_runs_once(self, turn: Path) -> None:
        """Check that one process owns the turn, its claim and its record."""
        meta = json.loads((turn / "agent_meta.json").read_text(encoding="utf-8"))
        for pid in self.processes():
            if pid != meta["pid"]:
                # A refused process may still be on its way out.
                self.wait_until_gone(pid)
        alive = [pid for pid in self.processes() if _is_alive(pid)]
        assert alive == [meta["pid"]]
        assert self.row(turn)["state"] == "back"
        assert self.claims()[turn.name].pid == meta["pid"]

    # --- The end ------------------------------------------------------------

    def stop_processes(self) -> None:
        for pid in self.processes():
            if _is_alive(pid):
                os.kill(pid, signal.SIGKILL)
            self.wait_until_gone(pid)


def log_of(turn: Path) -> Path:
    """Return the file that the agent of *turn* writes its output to."""
    stamp = f"{turn.name[2:8]}_{turn.name[8:]}"
    return sase_subdir("workflows") / f"{PROJECT}_ace-run-{stamp}.txt"


def in_other_process(act: Callable[[], object]) -> Callable[[], int]:
    """Run *act* in a copy of this process. The result waits for its exit code."""
    pid = os.fork()
    if pid == 0:
        try:
            act()
            os._exit(0)
        except BaseException:  # noqa: BLE001 - the copy must not run the tests.
            os._exit(1)
    return lambda: os.waitstatus_to_exitcode(os.waitpid(pid, 0)[1])


def dying_steps() -> dict[str, tuple[object, str]]:
    """Return each step of a launch, by what was done before it."""
    import sase.running_field as running_field

    return {
        "reserved": (replay, "save_start"),
        "starting": (replay, "_create_process"),
        "created": (Launch, "note_process"),
        "noted": (running_field, "transfer_workspace_claim"),
        "transferred": (Launch, "grant"),
        "granted": (replay, "_await_return"),
    }


def _is_alive(pid: int) -> bool:
    from sase.agent.process_tree import process_is_running

    # A child of this process stays around until somebody waits for it.
    try:
        os.waitpid(pid, os.WNOHANG)
    except ChildProcessError:
        pass
    return process_is_running(pid)
