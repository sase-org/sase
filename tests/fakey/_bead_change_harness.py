"""A person and an agent sharing one bead, with every process real.

The agent runs in the detached runner that ``sase run`` starts, and the person
runs ``sase`` in the primary checkout. Each has its own clone of the bead store,
and they meet through its remote. Only the model is scripted: a small program
stands in for the ``fakey`` binary, runs the shell commands a test wrote for
that turn with the environment an agent's commands get, then lets the real
``fakey`` reply.
"""

from __future__ import annotations

from dataclasses import dataclass
import json
import os
from pathlib import Path
import shlex
import subprocess
import sys
import tempfile
from typing import Any

import pytest
import yaml  # type: ignore[import-untyped]

from sase.agent.launch_types import AgentLaunchResult
from sase.bead.model import BeadTier, IssueType
from sase.bead.project import BEADS_DIRNAME_ROOT, BeadProject
from sase.core.agent_artifact_paths import iter_agent_artifact_dirs
from sase.core.bead_changes_facade import read_change_signal
from sase.env_contracts import SASE_HOST_PATH_SNAPSHOT_ENV
from sase.sdd.store import ensure_beads_sidecar_clone, write_sdd_store_record
from tests._load_tolerant import LOAD_TOLERANT_TIMEOUT
from tests.fakey._agent_hijack_canary_harness import CanaryHarness, _git
from tests.fakey._agent_hijack_canary_support import WORKSPACE_NUM, read_json
from tests.fakey.harness import _wait_for_condition

AGENT = "worker"
_REPO = Path(__file__).resolve().parents[2]

#: The scripted model. ``turns/<n>.json`` holds the steps of the n-th provider
#: run in this world, whichever runner asks for it.
_SCRIPTED_MODEL = """\
#!{python}
import json, os, pathlib, subprocess, sys, time

root = pathlib.Path({root!r})
prompt = sys.stdin.read()
number = 1
while True:
    try:
        with open(root / f"{{number}}.prompt", "x", encoding="utf-8") as stream:
            stream.write(prompt)
        break
    except FileExistsError:
        number += 1
steps_path = root / f"{{number}}.json"
steps = json.loads(steps_path.read_text()) if steps_path.exists() else []
for step in steps:
    if "signal" in step:
        (root / step["signal"]).touch()
    elif "wait_for" in step:
        deadline = time.monotonic() + {timeout!r}
        while not (root / step["wait_for"]).exists():
            if time.monotonic() > deadline:
                sys.exit("scripted turn waited too long for " + step["wait_for"])
            time.sleep(0.02)
    else:
        done = subprocess.run(
            step["run"], shell=True, text=True, capture_output=True,
            stdin=subprocess.DEVNULL,
        )
        with open(root / f"{{number}}.log", "a", encoding="utf-8") as log:
            log.write(json.dumps({{
                "command": step["run"], "code": done.returncode,
                "stdout": done.stdout, "stderr": done.stderr}}) + "\\n")
sys.exit(subprocess.run([{fakey!r}, *sys.argv[1:]], input="", text=True).returncode)
"""

#: Declare a commit for every repository the context lists: ``submit`` does it
#: now, and ``prepare`` leaves it to a monitor that runs ``just check``.
_DECLARE = """\
import json, subprocess, sys

def sase(*argv, **kwargs):
    done = subprocess.run(["sase", *argv], text=True, stdout=subprocess.PIPE, **kwargs)
    sys.stdout.write(done.stdout)
    if done.returncode:
        sys.exit(done.returncode)
    return done.stdout

action, bead_action = sys.argv[1:]
manifest = json.loads(sase("final", "context", "-f", "json"))["manifest_template"]
for payload in manifest["payloads"]:
    for repository in payload["payload"].get("repositories", []):
        repository.update(action="commit", message="fix: do the work",
                          bead_action=bead_action)
if action == "submit":
    sase("final", "submit", "-", input=json.dumps(manifest))
else:
    wrapper = {"success_message": "Done.", "declaration": manifest,
               "verification": {"command": ["just", "check"]}}
    prepared = json.loads(sase("final", "prepare", "-", "-j", input=json.dumps(wrapper)))
    sase("monitor", "start", "-p", "verify", "-f", prepared["intent_ref"],
         "-r", "verify", "--", "just", "check")
"""

#: The project's check. It reports the required stages, as a real one does, and
#: ends when the test releases it.
_JUSTFILE = """\
check:
    @{run_silent} formatting true
    @{run_silent} ruff true
    @{run_silent} mypy true
    @{run_silent} validation true
    @{run_silent} scoped_tests sh -c '{hold}'
"""


@dataclass(frozen=True)
class Ran:
    """One command and what it printed."""

    command: str
    code: int
    stdout: str
    stderr: str


NEXT = "Fix what the check reports."


def open_store(root: Path) -> BeadProject:
    return BeadProject(root, beads_dirname=BEADS_DIRNAME_ROOT)


def git(root: Path, *args: str) -> str:
    return _git(root, *args)


def run(command: str) -> dict[str, str]:
    return {"run": command}


def signal(name: str) -> dict[str, str]:
    return {"signal": name}


def wait_for(name: str) -> dict[str, str]:
    return {"wait_for": name}


class BeadChangeHarness(CanaryHarness):
    """An isolated project whose bead ``self.bead`` an agent works on."""

    def __init__(
        self,
        tmp_path: Path,
        monkeypatch: pytest.MonkeyPatch,
        *,
        commits: bool = False,
        holds: bool = False,
        enforcement: str | None = None,
    ) -> None:
        """*commits* runs the commit finalizer; *holds* one the test releases."""
        # The host runs ``sase`` by name too, for example to check the bead a
        # declaration closes. A CI machine has none on its PATH, and any other
        # would test the installed one. Launches put the snapshot first.
        checkout_bin = str(Path(sys.executable).parent)
        monkeypatch.setenv("PATH", os.pathsep.join((checkout_bin, os.environ["PATH"])))
        monkeypatch.delenv(SASE_HOST_PATH_SNAPSHOT_ENV, raising=False)
        super().__init__(tmp_path, monkeypatch)
        self.launched = False
        self._holds: list[str] = []
        self.turns = tmp_path / "turns"
        self.turns.mkdir()
        self._configure(commits=commits, holds=holds, enforcement=enforcement)
        self.bead = self._create_store()
        model = tmp_path / "scripted-model"
        model.write_text(
            _SCRIPTED_MODEL.format(
                python=sys.executable,
                root=str(self.turns),
                fakey=str(Path(sys.executable).with_name("fakey")),
                timeout=LOAD_TOLERANT_TIMEOUT,
            ),
            encoding="utf-8",
        )
        model.chmod(0o755)
        monkeypatch.setenv("SASE_FAKEY_PATH", str(model))
        declare = tmp_path / "declare.py"
        declare.write_text(_DECLARE, encoding="utf-8")
        self._declare = f"{sys.executable} {declare}"

    def _configure(
        self, *, commits: bool, holds: bool, enforcement: str | None
    ) -> None:
        path = self.primary / "sase.yml"
        config = yaml.safe_load(path.read_text(encoding="utf-8"))
        config["finalizers"] = {"defaults": ["commit"] if commits else []}
        if holds:
            config["finalizers"] = {
                "defaults": ["hold"],
                "instances": {
                    "hold": {
                        "use": "builtin@command",
                        "config": {
                            "command": [
                                "sh",
                                "-c",
                                self.hold("finalizing", "finalized"),
                            ],
                            "cwd": "primary",
                            "submission": "none",
                        },
                    }
                },
            }
        config["tools"] = {
            "check": {
                "description": "Check the work",
                "argv": ["just", "check"],
                "stages": "run_silent",
            }
        }
        (self.primary / "Justfile").write_text(
            _JUSTFILE.format(
                hold=self.hold("checking", "checked"),
                run_silent=_REPO / "tools" / "run_silent",
            ),
            encoding="utf-8",
        )
        # A refresh in the background could deliver a change by itself.
        config["sdd"] = {"bead_refresh": {"mode": "off"}}
        if enforcement is not None:
            config["bead"] = {"changes": {"enforcement": enforcement}}
        path.write_text(yaml.safe_dump(config, sort_keys=False), encoding="utf-8")
        _git(self.primary, "add", ".")
        _git(self.primary, "commit", "-m", "bead change config")
        _git(self.primary, "push")
        _git(self.workspace, "pull")

    def _create_store(self) -> str:
        """Publish a one-bead store and clone it into both checkouts."""
        remote = self.root / "beads.git"
        seed = self.root / "beads-seed"
        for path in (remote, seed):
            path.mkdir()
        _git(remote, "init", "--bare", "-b", "main")
        _git(seed, "init", "-b", "main")
        _git(seed, "config", "user.name", "Seed")
        _git(seed, "config", "user.email", "seed@example.invalid")
        (seed / ".gitignore").write_text("beads.db*\nissues.jsonl\n", encoding="utf-8")
        with BeadProject.init(seed, beads_dirname=BEADS_DIRNAME_ROOT) as project:
            bead = project.create("Shared work", IssueType.PLAN, tier=BeadTier.EPIC)
        _git(seed, "add", ".")
        _git(seed, "commit", "-m", "seed beads")
        _git(seed, "remote", "add", "origin", str(remote))
        _git(seed, "push", "-u", "origin", "main")
        write_sdd_store_record(
            self.primary,
            {
                "schema_version": 3,
                "storage": "sidecar_repos",
                "provider": "bare_git",
                "sidecars": {
                    "plans": {"repo": "plans", "remote_url": str(remote)},
                    "beads": {"repo": "beads", "remote_url": str(remote)},
                },
            },
        )
        ensure_beads_sidecar_clone(self.primary, 0)
        ensure_beads_sidecar_clone(self.workspace, WORKSPACE_NUM)
        return bead.id

    def hold(self, started: str, release: str) -> str:
        """Return a shell command that signals, then waits for the test.

        It gives up by itself in the end, in case the test was killed.
        """
        self._holds.append(release)
        return (
            f"touch {self.turns / started}; n=0; "
            f"while [ ! -e {self.turns / release} ] && [ $n -lt 9000 ]; "
            "do sleep 0.02; n=$((n+1)); done"
        )

    def close(self) -> None:
        # A monitored command outlives its supervisor, which is killed below.
        for name in self._holds:
            self.release(name)
        super().close()

    # The agent

    def turn(self, number: int, *steps: dict[str, str]) -> None:
        """Script the *number*-th provider run in this world."""
        (self.turns / f"{number}.json").write_text(json.dumps(steps), encoding="utf-8")

    def read_bead(self) -> dict[str, str]:
        return run(f"sase bead read {self.bead} -r 'Review bead changes' -p never")

    def edit(self) -> dict[str, str]:
        """Leave work that only a commit can keep."""
        return run("echo done > work.txt")

    def declare(self, bead_action: str = "keep") -> dict[str, str]:
        return run(f"{self._declare} submit {bead_action}")

    def prepare(self, bead_action: str = "close") -> dict[str, str]:
        """Hand the declaration to a monitor that commits if the check passes."""
        return run(f"{self._declare} prepare {bead_action}")

    def monitor(
        self, command: str, *, next_action: str | None = NEXT
    ) -> dict[str, str]:
        """Wait on *command* in a monitor instead of finishing."""
        follow = f"-n {shlex.quote(next_action)}" if next_action else ""
        return run(
            f"sase monitor start -r 'check the work' {follow} "
            f"-s TESTING -S TESTED -- {shlex.quote(command)}"
        )

    def launch(self) -> AgentLaunchResult:
        launch = self.spawn(
            f"%id({AGENT}, bead={self.bead})\n%model:fakey-large\nDo the work.\n",
            extra_env={"SASE_AGENT_PLANNED_NAME": AGENT},
        )
        self.wait_meta(launch)
        self.launched = True
        return launch

    def wait_signal(self, name: str) -> None:
        """Wait for a scripted turn to send *name*; fail once no run could."""

        def sent() -> bool:
            if (self.turns / name).exists():
                return True
            if self.launched and all(
                (run["_dir"] / "done.json").exists() for run in self.runs()
            ):
                raise AssertionError(
                    f"every run ended without {name!r}\n{self.dump_all_artifacts()}"
                )
            return False

        _wait_for_condition(sent, LOAD_TOLERANT_TIMEOUT, f"the agent's {name!r}")

    def wait_running(self) -> None:
        """Wait until the agent's turn is over and its monitor runs."""

        def running() -> bool:
            runs = self.runs()
            return (runs[0]["_dir"] / "done.json").exists() and any(
                item.get("monitor_state") == "running" for item in runs
            )

        try:
            _wait_for_condition(running, LOAD_TOLERANT_TIMEOUT, "a running monitor")
        except TimeoutError as exc:
            raise TimeoutError(
                f"{exc}\n{self.ran(1)}\n{self.dump_all_artifacts()}"
            ) from exc

    def release(self, name: str) -> None:
        (self.turns / name).touch()

    def wait_for_all(self, turns: int) -> None:
        """Wait until *turns* provider runs were asked for and nothing is left.

        A monitor writes ``done.json`` after it has decided its follow-up, and a
        follow-up's own directory exists before its launch returns, so once
        every run has ended no more can start.
        """

        def settled() -> bool:
            runs = self.runs()
            return self.turn_count() >= turns and all(
                (item["_dir"] / "done.json").exists() for item in runs
            )

        try:
            _wait_for_condition(
                settled, 2 * LOAD_TOLERANT_TIMEOUT, f"{turns} provider runs to settle"
            )
        except TimeoutError as exc:
            raise TimeoutError(f"{exc}\n{self.dump_all_artifacts()}") from exc
        assert self.turn_count() == turns, self.dump_all_artifacts()

    def turn_count(self) -> int:
        """Return how many times a runner asked the model for anything."""
        return len(list(self.turns.glob("*.prompt")))

    def prompt(self, number: int) -> str:
        return (self.turns / f"{number}.prompt").read_text(encoding="utf-8")

    def ran(self, number: int) -> list[Ran]:
        """Return what the commands of the *number*-th provider run printed."""
        path = self.turns / f"{number}.log"
        if not path.exists():
            return []
        return [
            Ran(**json.loads(line))
            for line in path.read_text(encoding="utf-8").splitlines()
        ]

    # The person

    def person(self, *argv: str, check: bool = True) -> Ran:
        """Run one ``sase`` command from a terminal in the primary checkout."""
        process = self.person_starts(*argv)
        stdout, stderr = process.communicate(timeout=2 * LOAD_TOLERANT_TIMEOUT)
        done = Ran(" ".join(argv), process.returncode, stdout, stderr)
        if check:
            assert done.code == 0, done.stdout + done.stderr
        return done

    @staticmethod
    def person_env() -> dict[str, str]:
        """Return the environment of a terminal that no agent has started."""
        return {
            key: value
            for key, value in os.environ.items()
            if not key.startswith(("SASE_AGENT", "SASE_ARTIFACTS", "SASE_BEAD"))
            and key not in {"SASE_PHASE_BEAD_ID", "SASE_MONITOR_ID"}
        }

    def person_starts(self, *argv: str) -> subprocess.Popen[str]:
        return subprocess.Popen(
            [sys.executable, "-m", "sase", *argv],
            cwd=self.primary,
            env=self.person_env(),
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )

    def note(self, text: str, *flags: str, check: bool = True) -> Ran:
        return self.person("bead", "note", *flags, self.bead, text, check=check)

    def note_is_saved(self, text: str) -> bool:
        """Return whether the person's own clone holds *text* yet."""
        streams = self.primary / "sase" / "repos" / "beads" / "events" / "streams"
        return any(text in path.read_text("utf-8") for path in streams.glob("*.jsonl"))

    def note_is_announced(self) -> bool:
        """Return whether a follow-up that starts now leads with the note.

        It goes by the bead's change signal, which comes after the push.
        """
        return bool(read_change_signal(self.bead))

    def shown(self) -> str:
        """Return what the person sees on the bead."""
        return self.person("bead", "show", self.bead, "-p", "never").stdout

    # What happened

    def status(self) -> str:
        """Return the bead's status in the shared store."""
        with open_store(self.clone_store()) as project:
            return project.show(self.bead).status.value

    def clone_store(self) -> Path:
        """Clone the shared store, as another machine would."""
        clone = Path(tempfile.mkdtemp(dir=self.root, prefix="elsewhere-"))
        _git(self.root, "clone", str(self.root / "beads.git"), str(clone))
        _git(clone, "config", "user.name", "Elsewhere")
        _git(clone, "config", "user.email", "elsewhere@example.invalid")
        return clone

    def commits(self) -> int:
        """Return how many commits of the agent's work reached the remote."""
        remote = self.primary.with_name(f"{self.primary.name}.git")
        return _git(remote, "log", "--all", "--format=%s").count("fix: do the work")

    def monitor_run(self) -> dict[str, Any]:
        [found] = [item for item in self.runs() if item.get("monitor_state")]
        return found

    def follow_ups(self) -> int:
        """Return how many agents started after the first one."""
        agents = [item for item in self.runs() if not item.get("monitor_state")]
        return len(agents) - 1

    def runs(self) -> list[dict[str, Any]]:
        """Return the metadata of every run in this world, oldest first."""
        found = []
        for artifacts in iter_agent_artifact_dirs(self.project, newest_first=False):
            meta = artifacts / "agent_meta.json"
            if meta.is_file():
                found.append({**read_json(meta), "_dir": artifacts})
        return found


__all__ = [
    "AGENT",
    "NEXT",
    "git",
    "open_store",
    "BeadChangeHarness",
    "Ran",
    "run",
    "signal",
    "wait_for",
]
