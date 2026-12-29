"""A machine that restarts, with every SASE process on it real.

A person launches agents with ``sase run`` and ``sase bead work``. They run in
the detached runners that those start, the service host is a process of its own,
and each job is ``sase axe job run``. Only the model is scripted, and the restart
is simulated: every process is taken down, and the boot that ended gets another
name in all saved files. So the boot that is running is always the kernel's own,
for the Python code and for the core alike.

Each Python process notes itself in a ledger when it starts, and each turn of the
model does so as well. A test can count what was started, and does not have to
trust what SASE says about it.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
import json
import os
from pathlib import Path
import shlex
import shutil
import signal
import sqlite3
import subprocess
import sys
import time
from typing import Any

import pytest
import yaml  # type: ignore[import-untyped]

from sase.bead.model import BeadTier, IssueType
from sase.core.agent_artifact_paths import iter_agent_artifact_dirs
from sase.core.machine_restart_facade import begin_planned_restart, judge_before_restart
from sase.core.process_identity import current_boot_id
from sase.monitor.logs import MONITOR_LOG_FILENAME
from sase.notifications.models import Notification
from sase.notifications.store import load_notifications
from sase.reboot.facts import pause_facts, turn_of_process
from sase.reboot.records import read_turn_records
from sase.reboot.state import Turn
from sase.reboot.store import RebootStore
from sase.running_field import WorkspaceClaim, get_claimed_workspaces
from sase.service.state import read_service_state
from tests._agent_process_tree_helpers import LAUNCHED_RUNNER_PIDS
from tests._load_tolerant import LOAD_TOLERANT_TIMEOUT
from tests.fakey._bead_change_harness import BeadChangeHarness, git, open_store

_HOUR = 3600.0

_SIZES = ("xsmall", "small", "medium", "large", "xlarge")

#: The jobs that could take the place of an agent that comes back, or free what
#: it holds, and those that they depend on.
_OTHER_JOBS = (
    "stale_running_cleanup",
    "orphan_cleanup",
    "bead_claim_checks",
    "bead_cancel_checks",
    "epic_rearm",
    "sidecar_auto_sync",
    "wait_checks",
)

#: Every process of the machine has this in its environment.
_MACHINE_ENV = "REBOOT_TEST_MACHINE"

#: Runs when any Python process of the machine starts. The kernel says which boot
#: is running, and this says since when.
_SITECUSTOMIZE = """\
import os, sys
from datetime import UTC, datetime
from pathlib import Path

_root = Path(os.environ["REBOOT_TEST_MACHINE"])
with open(_root / "processes", "a", encoding="utf-8") as _ledger:
    _ledger.write("\\x1f".join([str(os.getpid()), *sys.orig_argv]).replace("\\n", " ") + "\\n")


def _note_target(pid):
    with open(_root / "signals", "a", encoding="utf-8") as stream:
        stream.write(f"{abs(pid)}\\n")


def _note_signal(event, args):
    if event in ("os.kill", "os.killpg") and args[1]:
        _note_target(args[0])


def _note_privileged(event, args):
    if event in ("subprocess.Popen", "os.exec", "os.posix_spawn"):
        argv = args[1] if isinstance(args[1], (list, tuple)) else [args[1]]
        words = [os.fsdecode(word) for word in (args[0], *argv) if word]
        if {"sudo", "reboot", "shutdown"} & {os.path.basename(w) for w in words[:2]}:
            with open(_root / "privileged", "a", encoding="utf-8") as stream:
                stream.write(" ".join(words) + "\\n")


sys.addaudithook(_note_signal)
sys.addaudithook(_note_privileged)

# Linux tree termination first tries a pidfd. There is no Python audit
# event for it, so count even an attempt to open a dead runner's pidfd.
if hasattr(os, "pidfd_open"):
    _open_pidfd = os.pidfd_open

    def _observed_pidfd_open(pid, flags=0):
        _note_target(pid)
        return _open_pidfd(pid, flags)

    os.pidfd_open = _observed_pidfd_open

from sase.core import process_identity


def _booted_at():
    return datetime.fromtimestamp(float((_root / "booted_at").read_text()), UTC)


process_identity.current_boot_time_utc = _booted_at

# Fakey is the machine's installed provider. Let the real continuation
# checks see it as a selectable target, including in child processes.
from sase.llm_provider import _registry_availability

_hidden = _registry_availability.model_picker_hidden_provider_names
_registry_availability.model_picker_hidden_provider_names = lambda: set(_hidden()) - {"fakey"}
"""

#: The scripted model. An agent with a ``<name>.sh`` file runs that first, and one
#: with a ``<name>.hold`` file works until the test lets it go on.
_MODEL = """\
#!{python} -S
import os, pathlib, subprocess, sys, time

root = pathlib.Path({root!r})
name = os.environ["SASE_AGENT_NAME"]
prompt = sys.stdin.read()
with open(root / "model", "a", encoding="utf-8") as ledger:
    ledger.write(name + "\\n")
(root / (name + ".prompt")).write_text(prompt, encoding="utf-8")
if (root / (name + ".sh")).exists():
    with open(root / (name + ".ran"), "w", encoding="utf-8") as log:
        subprocess.run(["sh", "-ex", root / (name + ".sh")], stdout=log, stderr=log)
deadline = time.monotonic() + {timeout!r}
while (root / (name + ".hold")).exists():
    if time.monotonic() > deadline:
        sys.exit("the test never let " + name + " go on")
    time.sleep(0.05)
sys.exit(subprocess.run([{fakey!r}, *sys.argv[1:]], input="", text=True).returncode)
"""

#: The service host. ``sase service run`` refuses to start in a test, because it
#: could reach the units of the real machine. This never does.
_SERVICE_HOST = "from sase.service.host import _ServiceHost; _ServiceHost().run()"

#: Runs a job that dies in the middle, right before it calls ``module:name``.
_DYING_JOB = """\
import importlib, os, sys
module, _, path = sys.argv[1].partition(":")
target = importlib.import_module(module)
*parents, name = path.split(".")
for parent in parents:
    target = getattr(target, parent)
setattr(target, name, lambda *_args, **_kwargs: os._exit(9))
from sase.reboot.recovery import recover
from sase.reboot.store import RebootStore
recover(RebootStore(), seconds=120)
"""


@dataclass(frozen=True)
class Identity:
    """What must be the same about an agent before and after a restart."""

    name: str
    start_id: str | None
    submitted_at: str | None
    model: str | None
    clan: tuple[str | None, str | None]
    session: str | None
    bead: str | None
    claim: tuple[int, str, str | None] | None


class RebootHarness(BeadChangeHarness):
    """One machine with one project, its beads, and its agents."""

    def __init__(
        self, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *, commits: bool = False
    ) -> None:
        super().__init__(tmp_path, monkeypatch, commits=commits)
        self.machine = tmp_path / "machine"
        site = self.machine / "site"
        site.mkdir(parents=True)
        (site / "sitecustomize.py").write_text(_SITECUSTOMIZE, encoding="utf-8")
        model = tmp_path / "held-model"
        model.write_text(
            _MODEL.format(
                python=sys.executable,
                root=str(self.machine),
                fakey=str(Path(sys.executable).with_name("fakey")),
                timeout=10 * LOAD_TOLERANT_TIMEOUT,
            ),
            encoding="utf-8",
        )
        model.chmod(0o755)
        monkeypatch.setenv("SASE_FAKEY_PATH", str(model))
        monkeypatch.setenv(_MACHINE_ENV, str(self.machine))
        path = [str(site), *os.environ.get("PYTHONPATH", "").split(os.pathsep)]
        monkeypatch.setenv("PYTHONPATH", os.pathsep.join(filter(None, path)))
        # No process of the machine gets to see what else is installed here, so
        # nothing can ever reach the CLI of a real provider.
        hidden = tmp_path / "hide-prettier"
        just_bin = tmp_path / "tools-bin"
        if (just := shutil.which("just")) is not None:
            just_bin.mkdir()
            (just_bin / "just").symlink_to(just)
        tools = [
            str(Path(sys.executable).parent),
            str(hidden),
            str(just_bin),
            "/usr/bin",
            "/bin",
        ]
        monkeypatch.setenv("PATH", os.pathsep.join(tools))
        # Launches of a person look up where the project is.
        spec = self.project_file.read_text(encoding="utf-8")
        remote = self.primary.with_name(f"{self.primary.name}.git")
        self.project_file.write_text(
            f"BARE_REPO_DIR: {remote}\n{spec}", encoding="utf-8"
        )
        self._boots = 0
        self._host: subprocess.Popen[bytes] | None = None
        self._booted(time.time() - 48 * _HOUR)
        # Its checkouts have another name than the project.
        self.person("project", "alias", "add", self.project, self.primary.name)

    def _configure(
        self, *, commits: bool, holds: bool, enforcement: str | None
    ) -> None:
        super()._configure(commits=commits, holds=holds, enforcement=enforcement)
        path = self.primary / "sase.yml"
        config = yaml.safe_load(path.read_text(encoding="utf-8"))
        # These belong to the machine, and the beads have to stay up to date.
        for name in ("max_running_agents", "sdd"):
            del config[name]
        config["repos"] = {
            "sidecar": {"builtin": {"beads": {"repo": "beads", "auto_sync": True}}}
        }
        path.write_text(yaml.safe_dump(config, sort_keys=False), encoding="utf-8")
        # Every workspace is cleaned before its first use.
        (self.primary / ".gitignore").write_text(
            ".sase/\nsase/repos/\n", encoding="utf-8"
        )
        git(self.primary, "add", ".gitignore")
        git(self.primary, "commit", "-am", "leave the machine's settings to it")
        git(self.primary, "push")
        git(self.workspace, "pull")
        self.configure()

    def configure(
        self, *, limit: int = 8, recover_agents: bool = True, opt_in: bool = False
    ) -> None:
        """Write the settings of this machine."""
        from sase.config import core as config_core

        config = {
            "max_running_agents": limit,
            "reboot": {
                "recover_agents": recover_agents,
                "continue_after_unplanned": opt_in,
            },
            "llm_provider": {
                "provider": "fakey",
                "model_aliases": {
                    "builtin": dict.fromkeys(_SIZES, "fakey/fakey-large")
                },
            },
            # The test runs each job itself, when it wants to.
            "service": {"procs": {"scheduler": {"enabled": False}}},
        }
        path = Path(config_core.CONFIG_DIR) / "sase.yml"
        path.write_text(yaml.safe_dump(config, sort_keys=False), encoding="utf-8")
        config_core.clear_config_cache()

    # --- Boots --------------------------------------------------------------

    def _booted(self, at: float) -> None:
        self.monkeypatch.setattr(
            "sase.reboot.store.current_boot_time_utc",
            lambda: datetime.fromtimestamp(at, UTC),
        )
        (self.machine / "booted_at").write_text(str(at), encoding="utf-8")

    def agree_to_pause(self, name: str) -> Turn:
        """Plan one pause against the exact live turn and its pre-pin claim."""
        directory = self.turn_dir(name)
        claim = self.claims()[directory.name]
        turn = replace(
            turn_of_process([read_turn_records(directory)]),
            claim=claim.to_line().strip(),
        )
        # The launcher exited. Register its detached runner with the test
        # termination guard only after checking this machine and launch.
        assert self.alive_runners(name) == [turn.pid] and turn.pid is not None
        LAUNCHED_RUNNER_PIDS.add(turn.pid)
        with RebootStore().change(None) as change:
            change.begin_restart(
                begin_planned_restart(
                    restart_id="planned",
                    host=change.state.host,
                    boot_id=current_boot_id(),
                    at=time.time(),
                    previous=None,
                )
            )
            (before,) = judge_before_restart([pause_facts(change.state, turn, None)])
            assert before["verdict"] == "pause", before
            change.advance(
                [
                    {"event": "agent_listed", "verdict": before, "name": name},
                    {"event": "pausing_began"},
                ],
                turns=[turn],
            )
        return turn

    def go_down(self, *, power_cut: bool = False) -> None:
        """Take every process down, and lose what is only kept until then.

        A shutdown asks each process to exit first, like systemd does. When the
        power fails, nobody gets to write anything.
        """
        if not power_cut:
            pids = self.running()
            runners = [pid for pid in pids if self._is_runner(pid)]
            for pid in pids:
                _send(pid, signal.SIGTERM)
            self.wait_until(
                lambda: not set(runners) & set(self.running()), "the runners to exit"
            )
        while pids := self.running():
            for pid in pids:
                _send(pid, signal.SIGKILL)
            time.sleep(0.02)  # sase-test-wait: killed processes take a moment
        if self._host is not None:
            self._host.wait()
            self._host = None
        shutil.rmtree(self.root / "tmp", ignore_errors=True)
        self._boots += 1
        _rename_boot(self.home, f"{self._boots:08x}-0000-4000-8000-000000000000")

    def begin_boot(self) -> None:
        """Begin the next boot without starting the service host yet."""
        self._booted(time.time())

    def boot(self) -> None:
        """Boot, and start the service host."""
        self.begin_boot()
        self.start_host()

    def restart(self, *, power_cut: bool = False) -> None:
        self.go_down(power_cut=power_cut)
        self.boot()

    def start_host(self) -> None:
        """Start the service host, and wait until it has looked around."""
        log = self.machine / "host.log"
        with log.open("ab") as output:
            self._host = subprocess.Popen(
                [sys.executable, "-c", _SERVICE_HOST],
                cwd=self.primary,
                stdin=subprocess.DEVNULL,
                stdout=output,
                stderr=output,
            )

        def is_up() -> bool:
            assert self._host is not None and self._host.poll() is None, log.read_text()
            seen = read_service_state().state.host
            return seen is not None and seen.pid == self._host.pid

        self.wait_until(is_up, "the service host")

    def restart_host(self) -> None:
        """Start the service host again within the same boot."""
        assert self._host is not None
        self._host.terminate()
        self._host.wait(timeout=LOAD_TOLERANT_TIMEOUT)
        self.start_host()

    @contextmanager
    def without_provider(self) -> Iterator[None]:
        """Hide the CLI of the provider."""
        with self.monkeypatch.context() as patch:
            patch.setenv("SASE_FAKEY_PATH", str(self.machine / "missing"))
            yield

    @contextmanager
    def without_git(self) -> Iterator[None]:
        """Move the remote of the project to a server that does not answer."""
        remote = git(self.primary, "remote", "get-url", "origin")
        away = "https://127.0.0.1:9/nobody/nothing.git"
        git(self.primary, "remote", "set-url", "origin", away)
        try:
            yield
        finally:
            git(self.primary, "remote", "set-url", "origin", remote)

    def let_timer_expire(self, name: str) -> None:
        """Move the end of a timer to an hour ago, as if that much time passed."""
        path = self.turn_dir(name) / "waiting.json"
        wait = _read(path)
        ends_at = datetime.fromisoformat(wait["wait_until"])
        assert ends_at > datetime.now(UTC)
        ended_at = datetime.now(ends_at.tzinfo) - timedelta(hours=1)
        path.write_text(
            json.dumps({**wait, "wait_until": ended_at.isoformat()}), encoding="utf-8"
        )

    def let_hours_pass(self, hours: float) -> None:
        """Move what the restarts saved back, as if they were longer ago."""
        for path in (self.home / "reboot").glob("*.json"):
            state = json.loads(path.read_text(encoding="utf-8"))
            path.write_text(
                json.dumps(_earlier(state, hours * _HOUR)), encoding="utf-8"
            )

    def running(self) -> list[int]:
        """Return the processes of this machine that are alive."""
        mark = f"{_MACHINE_ENV}={self.machine}".encode()
        found = []
        for entry in Path("/proc").iterdir():
            if not entry.name.isdigit() or int(entry.name) == os.getpid():
                continue
            try:
                if mark in (entry / "environ").read_bytes().split(b"\0"):
                    found.append(int(entry.name))
            except OSError:
                continue
        return found

    @staticmethod
    def _is_runner(pid: int) -> bool:
        try:
            command = Path(f"/proc/{pid}/cmdline").read_bytes()
        except OSError:
            return False
        return b"run_agent_runner.py" in command or b"run_agent_lean_wait.py" in command

    def close(self) -> None:
        # Claims can name PIDs from earlier boots. Only stop processes
        # carrying this test machine's marker, never a stale claim's PID.
        for pid in self.running():
            _send(pid, signal.SIGKILL)
        if self._host is not None:
            self._host.wait(timeout=LOAD_TOLERANT_TIMEOUT)

    def privileged_commands(self) -> list[str]:
        """Every attempt of SASE on this machine to get root, or to reboot."""
        path = self.machine / "privileged"
        return path.read_text().splitlines() if path.exists() else []

    def signaled_pids(self) -> set[int]:
        """Signal targets and pidfd attempts by SASE on this machine."""
        path = self.machine / "signals"
        return set(map(int, path.read_text().splitlines())) if path.exists() else set()

    # --- The person ---------------------------------------------------------

    def launch_prompts(self, *prompts: str) -> None:
        """Launch an agent from each prompt, all at the same time."""
        started = [
            self.person_starts("run", self._addressed(prompt)) for prompt in prompts
        ]
        for process in started:
            stdout, stderr = process.communicate(timeout=4 * LOAD_TOLERANT_TIMEOUT)
            assert process.returncode == 0, stdout + stderr

    def launch_swarm(self, *prompts: str, macros: dict[str, str]) -> None:
        """Launch agents that belong together. Only they know *macros*."""
        front = yaml.safe_dump({"macros": macros})
        body = "\n---\n".join(map(self._addressed, prompts))
        self.person("run", f"---\n{front}---\n{body}")

    def race_resumes(self, name: str) -> None:
        """Run two people asking for the same turn alongside a recovery job."""
        requests = [self.person_starts("reboot", "resume", name) for _ in range(2)]
        self.tick()
        results = [p.communicate(timeout=4 * LOAD_TOLERANT_TIMEOUT) for p in requests]
        for process, (stdout, stderr) in zip(requests, results, strict=True):
            if process.returncode:
                # A slower request can see a hold already changing or gone.
                assert (
                    process.returncode == 1 and "refused" in (stdout + stderr).lower()
                ), results
        assert any(
            "continued" in stdout or "queued" in stdout for stdout, _ in results
        ), results

    def _addressed(self, prompt: str) -> str:
        return f"#git:{self.project}\n%model:fakey-large\n{prompt}"

    def epic(self, *phases: str) -> str:
        """Create an epic whose later phases all depend on the first one."""
        store = self.primary / "sase" / "repos" / "beads"
        with open_store(store) as beads:
            epic = beads.create("Shared epic", IssueType.PLAN, tier=BeadTier.EPIC)
            ids = [
                beads.create(title, IssueType.PHASE, parent_id=epic.id).id
                for title in phases
            ]
            for later in ids[1:]:
                beads.add_dependency(later, ids[0])
        git(store, "add", ".")
        git(store, "commit", "-m", "an epic")
        git(store, "push")
        return str(epic.id)

    def cancel_elsewhere(self, bead: str) -> None:
        """Cancel *bead* on another machine, so that this one has to fetch it."""
        from sase.bead.changes import bead_event_origin

        clone = self.clone_store()
        with bead_event_origin("human"), open_store(clone) as beads:
            beads.close([bead], reason="Not needed", resolution="canceled")
        git(clone, "add", ".")
        git(clone, "commit", "-m", "cancel")
        git(clone, "push")

    # --- Jobs ---------------------------------------------------------------

    def start_job(self, name: str) -> subprocess.Popen[str]:
        # Two routines have this one.
        routine = ("-L", "hooks") if name == "stale_running_cleanup" else ()
        return self.person_starts("axe", "job", "run", *routine, name)

    def jobs(self, *names: str) -> dict[str, str]:
        """Run jobs side by side, and return what each of them printed."""
        started = [(name, self.start_job(name)) for name in names]
        printed: dict[str, str] = {}
        for name, process in started:
            stdout, stderr = process.communicate(timeout=4 * LOAD_TOLERANT_TIMEOUT)
            # Only one of two equal jobs gets to run.
            is_second = names.count(name) > 1 and "is already running" in stderr
            assert process.returncode == 0 or is_second, f"{name}:\n{stdout}{stderr}"
            printed[name] = printed.get(name, "") + stdout + stderr
        return printed

    def tick(self) -> str:
        """Run the job that brings agents back once."""
        return self.jobs("reboot_recovery")["reboot_recovery"]

    def busy_tick(self) -> dict[str, str]:
        """Run two ticks beside every job that they could get in the way of."""
        return self.jobs(*_OTHER_JOBS, "reboot_recovery", "reboot_recovery")

    def as_from_an_older_sase(self, *names: str) -> None:
        """Forget how agents can be started again, as if it was never saved."""
        for name in names:
            turn = self.turn_dir(name)
            (turn / "runner_start.json").unlink()
            meta = _read(turn / "agent_meta.json")
            del meta["runner_start_id"]
            (turn / "agent_meta.json").write_text(json.dumps(meta), encoding="utf-8")

    def tick_that_dies(self, before: str) -> None:
        """Run a tick that is killed right before it calls *before*."""
        done = subprocess.run(
            [sys.executable, "-c", _DYING_JOB, before],
            cwd=self.primary,
            capture_output=True,
            text=True,
            timeout=4 * LOAD_TOLERANT_TIMEOUT,
        )
        assert done.returncode == 9, done.stdout + done.stderr

    # --- The model ----------------------------------------------------------

    def keep_busy(self, name: str) -> None:
        """Let the model of an agent work until :meth:`let_finish`."""
        (self.machine / f"{name}.hold").touch()

    def script(self, name: str, *commands: str) -> None:
        """Let the model of an agent run *commands* before it answers."""
        (self.machine / f"{name}.sh").write_text("\n".join(commands), encoding="utf-8")

    def watches(self, command: str, *, next_step: str | None = None) -> str:
        """Return what an agent runs to leave *command* to a monitor."""
        follow_up = "" if next_step is None else f"--next {shlex.quote(next_step)} "
        return (
            f"sase monitor start -r 'see how it goes' {follow_up}"
            f"-s WATCHING -S WATCHED -- {shlex.quote(command)}"
        )

    def wait_until_watching(self, *names: str) -> None:
        """Wait until only a monitor is left of each agent, and has heard something.

        The workspace moves to the monitor shortly after its command starts.
        """

        def is_watching(name: str) -> bool:
            turn = self.agents().get(f"{name}--mon")
            log = None if turn is None else turn / MONITOR_LOG_FILENAME
            return (
                log is not None
                and log.exists()
                and log.stat().st_size > 0
                and self.is_done(f"{name}--0")
                and not self.alive_runners(f"{name}--0")
            )

        self.wait_until(lambda: all(map(is_watching, names)), f"{names} to watch")

    def let_finish(self, name: str) -> None:
        """Let the model of an agent answer."""
        (self.machine / f"{name}.hold").unlink()

    def model_turns(self) -> list[str]:
        """Return the agents that asked the model, one entry for each turn."""
        ledger = self.machine / "model"
        if not ledger.exists():
            return []
        return ledger.read_text(encoding="utf-8").splitlines()

    def prompt_of(self, name: str) -> str:
        """Return what the model was asked by an agent."""
        return (self.machine / f"{name}.prompt").read_text(encoding="utf-8")

    # --- Agents -------------------------------------------------------------

    def agents(self) -> dict[str, Path]:
        """Return the newest turn directory of each agent, by its name."""
        turns = iter_agent_artifact_dirs(self.project, newest_first=False)
        names = {turn: _read(turn / "agent_meta.json").get("name") for turn in turns}
        return {str(name): turn for turn, name in names.items() if name}

    def turn_dir(self, name: str) -> Path:
        return self.agents()[name]

    def meta(self, name: str) -> dict[str, Any]:
        return _read(self.turn_dir(name) / "agent_meta.json")

    def wait_marker(self, name: str) -> dict[str, Any]:
        """Return what an agent waits for, or its place in the queue."""
        return _read(self.turn_dir(name) / "waiting.json")

    def is_done(self, name: str) -> bool:
        turn = self.agents().get(name)
        return turn is not None and (turn / "done.json").exists()

    def claims(self) -> dict[str, WorkspaceClaim]:
        """Return the claims of agents, by the launch they were made for."""
        claims = [
            claim
            for claim in get_claimed_workspaces(str(self.project_file))
            # A job can lease a workspace for a moment.
            if claim.artifacts_timestamp
        ]
        found = {str(claim.artifacts_timestamp): claim for claim in claims}
        assert len(found) == len(claims), claims
        return found

    def alive_runners(self, name: str) -> list[int]:
        """Return the runner processes of an agent that are alive."""
        alive = self.running()
        return [pid for pid in self.runners(name) if pid in alive]

    def identity(self, name: str) -> Identity:
        meta = self.meta(name)
        claim = self.claims().get(self.turn_dir(name).name)
        return Identity(
            name=meta["name"],
            start_id=meta.get("runner_start_id"),
            submitted_at=meta.get("launch_submitted_at"),
            model=meta.get("model"),
            clan=(meta.get("agent_clan"), meta.get("agent_clan_generation")),
            session=meta.get("agent_session"),
            bead=meta.get("launch_bead_id") or meta.get("bead_id"),
            claim=(
                None
                if claim is None
                else (claim.workspace_num, claim.workflow, claim.cl_name)
            ),
        )

    def runners(self, name: str) -> list[int]:
        """Return each runner process that was ever created for an agent."""
        launch = self.turn_dir(name).name
        stamp = f"{launch[2:8]}_{launch[8:]}"
        lines = (self.machine / "processes").read_text(encoding="utf-8").splitlines()
        pids = [
            int(line.split("\x1f")[0])
            for line in lines
            if "run_agent_runner.py" in line and stamp in line.split("\x1f")
        ]
        # A runner that waits becomes the lean waiter and itself again.
        return list(dict.fromkeys(pids))

    def wait_until_waiting(self, *names: str) -> None:
        def waits(name: str) -> bool:
            return (
                name in self.agents()
                and (self.turn_dir(name) / "waiting.json").exists()
            )

        self.wait_until(lambda: all(map(waits, names)), f"{names} to wait")

    def wait_until_done(self, *names: str) -> None:
        """Wait for the end of agents, and release those whose wait is over."""

        def are_done() -> bool:
            if all(map(self.is_done, names)):
                return True
            self.jobs("wait_checks")
            return False

        self.wait_until(are_done, f"{names} to be done")

    def wait_until_working(self, name: str) -> None:
        def works() -> bool:
            asked = (self.machine / f"{name}.prompt").exists()
            assert asked or not self.is_done(name), f"{name} ended\n{self.report()}"
            return asked

        self.wait_until(works, f"{name} to work")

    def assert_is_back(self, before: Identity) -> None:
        """Check that one new process, and only one, goes on as that agent."""
        name = before.name
        # The runner writes its metadata in several steps when it boots.
        self.wait_until(
            lambda: self.identity(name) == before,
            f"{name} to be itself again: {before}\n{self.identity(name)}",
        )
        meta = self.meta(name)
        assert self.alive_runners(name) == [meta["pid"]]
        assert meta["process_identity"].startswith(f"{current_boot_id()}:")
        assert self.outcomes()[name][0] == "back"
        if before.claim is not None:
            assert self.claims()[self.turn_dir(name).name].pid == meta["pid"]

    # --- What SASE says about the restart -----------------------------------

    def state(self) -> dict[str, Any]:
        (path,) = (self.home / "reboot").glob("*.json")
        return _read(path)

    def outcomes(self) -> dict[str, tuple[str, str]]:
        """Return how each agent stands in the newest restart record, and why."""
        record = self.state()["record"]
        agents = {} if record is None else record["agents"]
        return {
            row["name"] or key: (row["state"], row["reason"])
            for key, row in agents.items()
        }

    def summaries(self) -> list[Notification]:
        rows = load_notifications(include_dismissed=True)
        return [row for row in rows if row.sender == "reboot_recovery"]

    # --- Waiting ------------------------------------------------------------

    def wait_until(self, condition: Callable[[], object], what: str) -> None:
        deadline = time.monotonic() + 2 * LOAD_TOLERANT_TIMEOUT
        while not condition():
            if time.monotonic() > deadline:
                raise TimeoutError(f"waited too long for {what}\n{self.report()}")
            time.sleep(0.05)  # sase-test-wait: polls real processes

    def report(self) -> str:
        """Return what there is to know when a test fails."""
        facts = [
            f"{name}: {sorted(path.name for path in turn.glob('*.json'))}"
            for name, turn in self.agents().items()
        ]
        logs = [
            f"-- {path.name} --\n{path.read_text(encoding='utf-8')[-2500:]}"
            for path in (
                *sorted((self.home / "workflows").rglob("*.txt")),
                *sorted(self.machine.glob("*.ran")),
            )
        ]
        return "\n".join([*facts, f"claims: {self.claims()}", *logs])


def _send(pid: int, signum: int) -> None:
    try:
        os.kill(pid, signum)
    except ProcessLookupError:
        pass


def _read(path: Path) -> dict[str, Any]:
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    assert isinstance(payload, dict)
    return payload


def _earlier(value: Any, seconds: float) -> Any:
    """Return *value* with every point in time in it moved back."""
    if isinstance(value, dict):
        return {key: _earlier(item, seconds) for key, item in value.items()}
    if isinstance(value, list):
        return [_earlier(item, seconds) for item in value]
    is_time = isinstance(value, float) and value > 1e9
    return value - seconds if is_time else value


def _rename_boot(home: Path, label: str) -> None:
    """Give the boot that ended another name than the one that runs now."""
    boot_id = current_boot_id()
    assert len(label) == len(boot_id)
    for path in home.rglob("*"):
        if path.is_symlink() or not path.is_file() or ".git" in path.parts:
            continue
        data = path.read_bytes()
        if data.startswith(b"SQLite format 3"):
            _rename_in_database(path, boot_id, label)
        elif boot_id.encode() in data:
            path.write_bytes(data.replace(boot_id.encode(), label.encode()))


def _rename_in_database(path: Path, old: str, new: str) -> None:
    with sqlite3.connect(path) as database:
        tables: Sequence[tuple[str]] = database.execute(
            "SELECT name FROM sqlite_master WHERE type = 'table' AND sql NOT LIKE '%VIRTUAL%'"
        ).fetchall()
        for (table,) in tables:
            for column in database.execute(f'PRAGMA table_info("{table}")').fetchall():
                name = column[1]
                database.execute(
                    f'UPDATE "{table}" SET "{name}" = replace("{name}", ?, ?) '
                    f'WHERE instr("{name}", ?)',
                    (old, new, old),
                )
    database.close()
