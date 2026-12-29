"""``sase reboot`` on the isolated machine of :mod:`tests.fakey._reboot_harness`.

The command is a process of its own with the real parser, terminal, store, pauses
and rollback. Two things are replaced. The helper is the real pipe protocol with a
harmless child behind it, which writes down what it finds on disk once it gets the
order. And nobody asks systemd whether this machine starts SASE when it boots.

A test can stop the command right before it calls any function, look at the
machine or change it, and then let it go on or kill it.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass
import json
import os
from pathlib import Path
import pty
import re
import select
import signal
import subprocess
import sys
import time
from typing import Any

from sase.core.agent_hold_facade import peek_active_agent_holds
from sase.reboot.owner import own_reboot
from sase.reboot.store import RebootStore
from tests._load_tolerant import LOAD_TOLERANT_TIMEOUT
from tests.fakey._reboot_harness import RebootHarness
from tests.fakey._reboot_machine import send_signal

_PEER_NAME = "harmless-reboot-peer"

#: What stands in for the privileged program. It runs without site packages, and
#: only knows the protocol. It reads the disk by itself, so what it reports was
#: there before the order.
_PEER = """
import json, os, sys, time
_, root, home, status = sys.argv[1:]
if status == "denied":
    sys.exit(1)
{protocol}
(record,) = [e for e in os.scandir(os.path.join(home, "reboot")) if e.name.endswith(".json")]
state = json.load(open(record.path))
done = [at for at, _, files in os.walk(os.path.join(home, "projects")) if "done.json" in files]
notices_path = os.path.join(home, "notifications", "notifications.jsonl")
notices = [json.loads(line) for line in open(notices_path) if line.strip()] if os.path.exists(notices_path) else []
with open(os.path.join(root, "orders"), "a") as stream:
    pids = [int(name) for name in os.listdir("/proc") if name.isdigit()]
    stream.write(json.dumps({{**state, "pids": pids, "done": done, "notices": notices}}) + "\\n")
sys.exit(int(status))
"""

_COMMAND = """
import faulthandler, fcntl, importlib, io, json, os, signal, subprocess, sys, termios, time
from pathlib import Path

faulthandler.register(signal.SIGUSR1)

spec = json.loads(sys.argv[1])
root = Path(os.environ["REBOOT_TEST_MACHINE"])
terminal = None
if spec["terminal"]:
    fd = os.open(spec["terminal"], os.O_RDWR)
    fcntl.ioctl(fd, termios.TIOCSCTTY, 0)
    os.close(fd)

from sase.main.parser import create_parser
from sase.main.reboot_handler import handle_reboot_command
from sase.reboot import helper, operation, preflight


def refuse(**_options):
    raise AssertionError("the privileged command was asked for")


def start_peer():
    with open(root / "helpers", "a") as stream:
        stream.write("started\\n")
    process = subprocess.Popen(
        [sys.executable, "-I", "-S", "-c", spec["peer"], spec["peer_name"], str(root),
         spec["home"], spec["status"]],
        stdin=subprocess.PIPE, stdout=subprocess.PIPE, bufsize=0,
    )
    return helper._PipeHelper(
        process, io.FileIO("/dev/tty", "rb") if spec["terminal"] else None
    )


def stop_before(point, agent):
    module, _, path = point.partition(":")
    target = importlib.import_module(module)
    *parents, name = path.split(".")
    for parent in parents:
        target = getattr(target, parent)
    call = getattr(target, name)

    def stopped(*args, **options):
        if agent is None or getattr(args[0], "name", None) == agent:
            (root / (point + ".reached")).touch()
            while not (root / (point + ".go")).exists():
                time.sleep(0.02)
        return call(*args, **options)

    setattr(target, name, stopped)


def fail_to_save(path, *, required_shas):
    raise RuntimeError("the disk is full")


helper._sudo_argv = refuse
preflight._service_problems = lambda: []
if spec["shutdown_seconds"] is not None:
    operation.SHUTDOWN_SECONDS = spec["shutdown_seconds"]
if spec["cannot_save"]:
    from sase.workspace_provider import snapshot_readback
    snapshot_readback.verify_pack = fail_to_save
for point, agent in spec["stops"].items():
    stop_before(point, agent)
deps = operation._RebootDeps(start_helper=start_peer)
args = create_parser(only="reboot").parse_args(["reboot", *spec["argv"]])
sys.exit(handle_reboot_command(args, deps=deps))
"""


@dataclass
class RebootCommand:
    """One ``sase reboot`` that a person started."""

    machine: Path
    process: subprocess.Popen[bytes]
    output: int
    """What it prints, which is the other end of its terminal if it has one."""
    has_terminal: bool
    _printed: bytes = b""

    def shown(self) -> str:
        """Return all that it printed so far."""
        while self.output >= 0 and select.select([self.output], [], [], 0)[0]:
            try:
                part = os.read(self.output, 4096)
            except OSError:  # Nobody has the terminal open any more.
                break
            if not part:
                break
            self._printed += part
        text = self._printed.decode(errors="replace").replace("\r\n", "\n")
        return re.sub(r"\x1b\[[0-9;]*m", "", text)

    def wait_for(self, text: str) -> None:
        self.wait_until(lambda: text in self.shown(), text)

    def wait_until_at(self, point: str) -> None:
        """Wait until it is about to call *point*, where it then stays."""
        self.wait_until((self.machine / f"{point}.reached").exists, point)

    def go_on(self, point: str) -> None:
        (self.machine / f"{point}.go").touch()

    def press(self, keys: bytes) -> None:
        assert self.has_terminal
        os.write(self.output, keys)

    def hang_up(self) -> None:
        """Lose the terminal, as when a window or an SSH session is closed."""
        assert self.has_terminal
        self.close()

    def close(self) -> None:
        if self.output >= 0:
            os.close(self.output)
            self.output = -1

    def kill(self) -> None:
        self.process.kill()
        assert self.process.wait() == -signal.SIGKILL, self.shown()

    def ends_with(self, code: int) -> str:
        """Wait for its end, and return all that it printed."""
        self.wait_until(lambda: self.process.poll() is not None, "its end")
        assert self.process.returncode == code, self.shown()
        return self.shown()

    def wait_until(
        self, condition: Callable[[], object], what: str, *, may_end: bool = False
    ) -> None:
        deadline = time.monotonic() + 2 * LOAD_TOLERANT_TIMEOUT
        while not condition():
            # Nothing that it says may ever fill up its terminal.
            shown = self.shown()
            has_ended = self.process.poll() is not None
            assert may_end or not has_ended or condition(), f"no {what}:\n{shown}"
            if time.monotonic() > deadline:
                raise TimeoutError(f"waited too long for {what}\n{self._stacks()}")
            time.sleep(0.02)  # sase-test-wait: polls a real process

    def _stacks(self) -> str:
        """Let it print where it is, and return that after all that it said."""
        if self.process.poll() is None:
            self.process.send_signal(signal.SIGUSR1)
            time.sleep(0.5)  # sase-test-wait: only when a test failed already
        return self.shown()


class PlannedRebootHarness(RebootHarness):
    """The machine, and a person who restarts it with ``sase reboot``."""

    def __init__(self, *args: Any, **options: Any) -> None:
        self._commands: list[RebootCommand] = []
        super().__init__(*args, **options)

    def reboot(
        self,
        *argv: str,
        terminal: bool = True,
        stops: Sequence[str] | dict[str, str | None] = (),
        status: int | str = 0,
        shutdown_seconds: float | None = None,
        cannot_save: bool = False,
    ) -> RebootCommand:
        """Start ``sase reboot``, which waits before it calls any of *stops*.

        A stop can be for one agent only, if that is what the function is about.
        *status* is how the helper exits after the order, or ``"denied"``.
        """
        from sase.reboot.helper import _WAIT_FOR_GO

        output, end = pty.openpty() if terminal else os.pipe()
        spec = {
            "argv": argv,
            "terminal": os.ttyname(end) if terminal else None,
            "peer": _PEER.format(protocol=_WAIT_FOR_GO),
            "peer_name": _PEER_NAME,
            "home": str(self.home),
            "status": str(status),
            "stops": stops if isinstance(stops, dict) else dict.fromkeys(stops),
            "shutdown_seconds": shutdown_seconds,
            "cannot_save": cannot_save,
        }
        # Those of an earlier command are no answer for this one.
        for point in spec["stops"]:
            for suffix in ("reached", "go"):
                (self.machine / f"{point}.{suffix}").unlink(missing_ok=True)
        try:
            process = subprocess.Popen(
                [sys.executable, "-c", _COMMAND, json.dumps(spec)],
                cwd=self.primary,
                env=self.person_env(),
                stdin=subprocess.DEVNULL,
                stdout=end,
                stderr=end,
                start_new_session=True,
            )
        finally:
            os.close(end)
        command = RebootCommand(self.machine, process, output, terminal)
        self._commands.append(command)
        return command

    def close(self) -> None:
        super().close()
        for command in self._commands:
            if command.process.poll() is None:
                command.process.kill()
            command.process.wait(timeout=LOAD_TOLERANT_TIMEOUT)
            command.close()

    # --- What there is to see -----------------------------------------------

    def orders(self) -> list[dict[str, Any]]:
        """Return what the helper found on disk, for each order that it got.

        That is the saved restart, with the processes that were alive and the turns
        that were done.
        """
        path = self.machine / "orders"
        lines = path.read_text().splitlines() if path.exists() else []
        return [json.loads(line) for line in lines]

    def helpers(self) -> list[int]:
        """Return the helper processes that are alive."""
        found = []
        for pid in self.running():
            try:
                command = Path(f"/proc/{pid}/cmdline").read_bytes()
            except OSError:
                continue
            if _PEER_NAME.encode() in command.split(b"\0"):
                found.append(pid)
        return found

    def kill_helper(self) -> None:
        (helper,) = self.helpers()
        send_signal(helper, signal.SIGKILL)

    def saved_restart(self) -> bytes:
        """Return the restart record of this machine, byte for byte."""
        (path,) = (self.home / "reboot").glob("*.json")
        return path.read_bytes()

    def restart_state(self) -> str | None:
        record = self.state()["record"]
        return None if record is None else record["state"]

    def launch_holds(self) -> list[str]:
        return [
            str(hold["armer"]["key"])
            for hold in peek_active_agent_holds(now=time.time())
        ]

    def assert_nothing_is_left(self) -> None:
        """Check that no restart, owner, hold or helper is left, and none got root."""
        store = RebootStore()
        state = store.read()
        assert state is not None and not state.has_active_restart, state
        with own_reboot(store):
            pass
        assert not [key for key in self.launch_holds() if key.startswith("reboot:")]
        assert self.helpers() == []
        assert self.privileged_commands() == []
