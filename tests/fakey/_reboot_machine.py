"""The isolated machine of :mod:`tests.fakey._reboot_harness`, and its processes."""

from __future__ import annotations

from datetime import UTC, datetime
import os
from pathlib import Path
import shutil
import signal
import subprocess
import sys
import time

import pytest
import yaml  # type: ignore[import-untyped]

from tests._load_tolerant import LOAD_TOLERANT_TIMEOUT
from tests.fakey._bead_change_harness import BeadChangeHarness, git

HOUR = 3600.0

_SIZES = ("xsmall", "small", "medium", "large", "xlarge")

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


class RebootMachine(BeadChangeHarness):
    """One machine with one project, its settings, and its real processes."""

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
        self._booted(time.time() - 48 * HOUR)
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
            # Every agent holds one unit, so the limit counts agents.
            "roles": {"worker": {"weight": 1}},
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

    def _booted(self, at: float) -> None:
        self.monkeypatch.setattr(
            "sase.reboot.store.current_boot_time_utc",
            lambda: datetime.fromtimestamp(at, UTC),
        )
        (self.machine / "booted_at").write_text(str(at), encoding="utf-8")

    # --- Processes ----------------------------------------------------------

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

    def close(self) -> None:
        # Claims can name PIDs from earlier boots. Only stop processes
        # carrying this test machine's marker, never a stale claim's PID.
        for pid in self.running():
            send_signal(pid, signal.SIGKILL)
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


def send_signal(pid: int, signum: int) -> None:
    try:
        os.kill(pid, signum)
    except ProcessLookupError:
        pass
