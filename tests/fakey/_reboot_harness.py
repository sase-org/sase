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

from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from dataclasses import replace
from datetime import UTC, datetime, timedelta
import json
from pathlib import Path
import shutil
import signal
import sqlite3
import subprocess
import sys
import time
from typing import Any

import yaml  # type: ignore[import-untyped]

from sase.bead.model import BeadTier, IssueType
from sase.core.machine_restart_facade import begin_planned_restart, judge_before_restart
from sase.core.process_identity import current_boot_id
from sase.reboot.facts import pause_facts, turn_of_process
from sase.reboot.records import read_turn_records
from sase.reboot.state import Turn
from sase.reboot.store import RebootStore
from sase.service.state import read_service_state
from tests._agent_process_tree_helpers import LAUNCHED_RUNNER_PIDS
from tests._load_tolerant import LOAD_TOLERANT_TIMEOUT
from tests.fakey._bead_change_harness import git, open_store
from tests.fakey._reboot_agents import Identity, RebootAgents, read_marker
from tests.fakey._reboot_machine import HOUR, send_signal

__all__ = ["Identity", "RebootHarness"]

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


class RebootHarness(RebootAgents):
    """One machine with one project, its beads, and its agents."""

    # --- Boots --------------------------------------------------------------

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
                send_signal(pid, signal.SIGTERM)
            self.wait_until(
                lambda: not set(runners) & set(self.running()), "the runners to exit"
            )
        while pids := self.running():
            for pid in pids:
                send_signal(pid, signal.SIGKILL)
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
        wait = read_marker(path)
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
            path.write_text(json.dumps(_earlier(state, hours * HOUR)), encoding="utf-8")

    @staticmethod
    def _is_runner(pid: int) -> bool:
        try:
            command = Path(f"/proc/{pid}/cmdline").read_bytes()
        except OSError:
            return False
        return b"run_agent_runner.py" in command or b"run_agent_lean_wait.py" in command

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
            meta = read_marker(turn / "agent_meta.json")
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

    def wait_until_done(self, *names: str) -> None:
        """Wait for the end of agents, and release those whose wait is over."""

        def are_done() -> bool:
            if all(map(self.is_done, names)):
                return True
            self.jobs("wait_checks")
            return False

        self.wait_until(are_done, f"{names} to be done")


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
        if path.name.endswith(("-wal", "-shm")):
            # They have checksums. SQLite changes these rows with their database.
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
