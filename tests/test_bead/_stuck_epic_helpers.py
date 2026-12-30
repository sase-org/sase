"""An epic whose earlier agents are still around, for the ``bead work`` tests.

Everything that matters is real: the bead store is in a Git repository, waiting
and running agents are processes, and unfinished work lies in a clone of a
repository with a remote.
"""

from __future__ import annotations

import json
import subprocess
from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pytest

from sase.agent.names import rebuild_name_registry
from sase.bead.model import IssueType
from sase.bead.project import BeadProject
from sase.core.process_identity import process_identity_token
from sase.procs.submission import reconcile_named_procs
from sase.running_field import WorkspaceClaim, get_claimed_workspaces
from tests.monitor._fixtures import DEAD_PID, make_starter_agent, write_project_file
from tests.monitor._ghost_fixtures import seed_monitor
from tests.monitor._retention_fixtures import write_monitor_baselines

from .cli_work_helpers import FakeLaunchResult

WORKSPACE = 10
RAN = {"run_started_at": "2026-09-06T11:00:00Z"}


def git(repo: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-C", str(repo), *args], check=True, capture_output=True, text=True
    ).stdout


@dataclass
class Origin:
    """A bare repository with one commit, and clones of it."""

    root: Path
    bare: Path = field(init=False)

    def __post_init__(self) -> None:
        self.bare = self.root / "bob-cli.git"
        self.root.mkdir(parents=True)
        subprocess.run(
            ["git", "init", "-q", "--bare", "-b", "main", str(self.bare)], check=True
        )
        first = self.clone("first")
        (first / "tracked.txt").write_text("base\n", encoding="utf-8")
        (first / "image.bin").write_bytes(bytes(range(256)))
        self.commit(first, "base", push=True)

    def clone(self, name: str) -> Path:
        path = self.root / name
        subprocess.run(["git", "clone", "-q", str(self.bare), str(path)], check=True)
        git(path, "checkout", "-q", "-B", "main")
        return path

    @staticmethod
    def commit(repo: Path, message: str, *, push: bool = False) -> None:
        git(repo, "add", "-A")
        git(repo, "commit", "-q", "-m", message)
        if push:
            git(repo, "push", "-q", "origin", "main")

    def dirty_clone(self, name: str) -> Path:
        """Return a clone with every kind of unfinished work."""
        repo = self.clone(name)
        (repo / "committed.txt").write_text("not pushed\n", encoding="utf-8")
        self.commit(repo, "local")
        (repo / "tracked.txt").write_text("edited\n", encoding="utf-8")
        (repo / "image.bin").write_bytes(bytes(reversed(range(256))))
        (repo / "new.txt").write_text("untracked\n", encoding="utf-8")
        return repo


@dataclass
class StuckEpic:
    """``a`` and ``b`` run, ``c`` ended in a monitor, and the rest waits for it.

    ``d`` and ``e`` wait for ``c``, ``f`` waits for ``d``, and the land agent
    for all of them.
    """

    project_dir: Path
    origin: Origin
    epic_id: str
    phases: dict[str, str]
    launches: list[dict[str, Any]] = field(default_factory=list)
    dirs: dict[str, Path] = field(default_factory=dict)
    processes: dict[str, subprocess.Popen[bytes]] = field(default_factory=dict)
    checkout: Path = field(init=False)
    monitor: Path = field(init=False)
    starter: Path = field(init=False)

    @property
    def land(self) -> str:
        return f"{self.epic_id}.land"

    @property
    def monitor_name(self) -> str:
        return f"{self.phases['c']}--mon"

    def agent(self, key: str, *, waits: bool, timestamp: str) -> Path:
        """Start a real process for one agent of the epic."""
        name = self.phases.get(key, self.land)
        process = subprocess.Popen(["sleep", "300"], start_new_session=True)
        self.processes[key] = process
        path = Path(
            make_starter_agent(
                "proj",
                timestamp,
                name,
                pid=process.pid,
                process_identity=process_identity_token(process.pid),
                **self._bead_fields(key),
                **({} if waits else RAN),
            )
        )
        if waits:
            (path / "waiting.json").write_text(
                json.dumps({"waiting_for": [self.phases["c"]]}), encoding="utf-8"
            )
        self.dirs[key] = path
        return path

    def _bead_fields(self, key: str) -> dict[str, str]:
        fields = {
            "bead_id": self.phases.get(key, self.epic_id),
            "epic_bead_id": self.epic_id,
            "agent_clan": self.epic_id,
            "agent_clan_generation": "g1",
        }
        if key in self.phases:
            fields["phase_bead_id"] = self.phases[key]
        return fields

    def stopped_monitor(self, tmp_path: Path) -> None:
        """Give ``c`` a starter with a baseline and a monitor that was killed."""
        session = self.phases["c"]
        self.checkout = self.origin.dirty_clone("bob-cli_10")
        workspace = {
            "workspace_num": WORKSPACE,
            "workspace_dir": f"{self.checkout}/",
            "cl_name": "acme",
        }
        self.starter = Path(
            make_starter_agent(
                "proj",
                "20260906115900",
                f"{session}--0",
                pid=DEAD_PID,
                agent_session=session,
                agent_session_role="root",
                **RAN,
                **workspace,
                **self._bead_fields("c"),
            )
        )
        (self.starter / "done.json").write_text(
            json.dumps({"name": f"{session}--0", "outcome": "completed"}),
            encoding="utf-8",
        )
        write_monitor_baselines(str(self.starter), [("primary", self.checkout)])
        self.monitor = seed_monitor(tmp_path, status="killed")
        self.amend(
            self.monitor,
            name=self.monitor_name,
            agent_session=session,
            monitor_starter_artifacts_dir=str(self.starter),
            parent_timestamp=self.starter.name,
            pid=DEAD_PID,
            agent_clan=self.epic_id,
            agent_clan_generation="g1",
            **RAN,
            **workspace,
        )
        reconcile_named_procs()
        self.claim(pinned=True)

    def claim(
        self, *, pinned: bool, turn: Path | None = None, workflow: str = "ace-monitor"
    ) -> None:
        write_project_file(
            "proj",
            running_claims=[
                WorkspaceClaim(
                    WORKSPACE,
                    workflow,
                    "acme",
                    pid=DEAD_PID,
                    artifacts_timestamp=(turn or self.monitor).name,
                    pinned=pinned,
                )
            ],
        )

    @property
    def claims(self) -> list[WorkspaceClaim]:
        from sase.workflows.utils import get_project_file_path

        return get_claimed_workspaces(get_project_file_path("proj"))

    @staticmethod
    def amend(path: Path, **fields: Any) -> None:
        meta = path / "agent_meta.json"
        loaded = json.loads(meta.read_text(encoding="utf-8"))
        meta.write_text(json.dumps({**loaded, **fields}), encoding="utf-8")

    def is_running(self, key: str) -> bool:
        return self.processes[key].poll() is None

    def cannot_be_saved(self) -> None:
        """Break ``c``'s repository, so that nothing can be read from it."""
        head = self.checkout / ".git" / "HEAD"
        head.rename(head.with_name("HEAD.away"))

    def can_be_saved_again(self) -> None:
        head = self.checkout / ".git" / "HEAD"
        head.with_name("HEAD.away").rename(head)

    def notes(self, bead_id: str) -> str:
        with BeadProject(self.project_dir) as proj:
            return proj.show(bead_id).notes_text

    def assignees(self) -> dict[str, str]:
        with BeadProject(self.project_dir) as proj:
            return {
                key: proj.show(bead_id).assignee
                for key, bead_id in {**self.phases, "land": self.epic_id}.items()
            }

    def launched_names(self) -> set[str]:
        [launch] = self.launches
        return launch["names"]


@pytest.fixture(name="epic")
def stuck_epic(
    project_dir: Path,
    tmp_path_factory: pytest.TempPathFactory,
    monkeypatch: pytest.MonkeyPatch,
) -> Iterator[StuckEpic]:
    home = tmp_path_factory.mktemp("home")
    monkeypatch.setattr(Path, "home", lambda: home)
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("SASE_HOME", str(home / ".sase"))
    monkeypatch.delenv("SASE_AGENT_NAME", raising=False)
    monkeypatch.setattr("sase.bead.cli_work_cleanup_loop._RETRY_DELAY_SECONDS", 0.0)
    with BeadProject(project_dir) as proj:
        root = proj.create("Bob CLI epic", IssueType.PLAN)
        phases = {
            key: proj.create(key.upper(), IssueType.PHASE, parent_id=root.id).id
            for key in "abcdef"
        }
        for waiter, blocker in (("d", "c"), ("e", "c"), ("f", "d")):
            proj.add_dependency(phases[waiter], phases[blocker])
        proj.mark_ready_to_work(root.id)
        proj.preclaim_epic_work(
            root.id, [(bead, bead) for bead in phases.values()], f"{root.id}.land"
        )
    git(project_dir, "init", "-q", "-b", "main")
    (project_dir / ".gitignore").write_text(".sase/\nbeads.db*\n", encoding="utf-8")
    Origin.commit(project_dir, "beads")
    epic = StuckEpic(project_dir, Origin(home / "origin"), root.id, phases)
    epic.agent("a", waits=False, timestamp="20260906100000")
    epic.agent("b", waits=False, timestamp="20260906100100")
    epic.agent("d", waits=True, timestamp="20260906100200")
    epic.agent("e", waits=True, timestamp="20260906100300")
    epic.agent("f", waits=True, timestamp="20260906100400")
    epic.agent("land", waits=True, timestamp="20260906100500")
    epic.stopped_monitor(home)
    rebuild_name_registry()

    def launch(
        query: str,
        *,
        segment_extra_env: tuple[dict[str, str], ...],
        expected_names: set[str],
        launch_context: Any,
    ) -> list[FakeLaunchResult]:
        del launch_context
        epic.launches.append(
            {"query": query, "env": segment_extra_env, "names": set(expected_names)}
        )
        return [FakeLaunchResult() for _name in expected_names]

    monkeypatch.setattr(
        "sase.bead.cli_work_handler_publish.launch_bead_work_agents", launch
    )
    yield epic
    for process in epic.processes.values():
        process.kill()
        process.wait()
