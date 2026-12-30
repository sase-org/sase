"""A machine whose boots the test decides, and agents that a boot cut off."""

from __future__ import annotations

import json
import os
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from sase.agent.runner_start import (
    RUNNER_START_ID_ENV,
    complete_runner_start,
    confirm_runner_start,
    save_runner_start,
)
from sase.axe.run_agent_runner_setup import write_submitted_prompt_artifact
from sase.core.paths import sase_projects_dir, sase_subdir
from sase.reboot.scan import ScanResult, scan_for_cut_off_agents
from sase.reboot.state import RebootState
from sase.reboot.store import RebootStore
from sase.running_field import WorkspaceClaim

START = 1_800_000_000.0
DAY = 86_400.0
PROJECT = "proj"
PID = 4242


class Machine:
    """A machine whose boots the test decides."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch, *, now: float = START) -> None:
        self.boot_id = ""
        self.now = now
        self._booted_at: datetime | None = None
        for module in ("sase.reboot.store", "sase.core.process_identity"):
            monkeypatch.setattr(f"{module}.current_boot_id", lambda: self.boot_id)
        for module in ("sase.reboot.store", "sase.ace.scheduler.stale_running_sweep"):
            monkeypatch.setattr(
                f"{module}.current_boot_time_utc", lambda: self._booted_at
            )
        monkeypatch.setattr("time.time", lambda: self.now)
        # Whoever only asks the store finds the same file.
        monkeypatch.setattr("socket.gethostname", lambda: "athena")

    @property
    def store(self) -> RebootStore:
        """A new object each time, as every process has its own."""
        return RebootStore(host="athena")

    def boot(self, boot_id: str, *, after: float = DAY) -> None:
        self.now += after
        self.boot_id = boot_id
        self._booted_at = datetime.fromtimestamp(self.now, UTC)
        self.now += 20

    def restart(self, boot_id: str, *, after: float = DAY) -> RebootState:
        """Boot, and start the service host."""
        self.boot(boot_id, after=after)
        return self.store.observe_boot()

    def forget_boot_time(self) -> None:
        self._booted_at = None

    def state(self) -> RebootState:
        state = self.store.read()
        assert state is not None
        return state

    def scan(self, *, seconds: float = 60.0) -> ScanResult:
        return scan_for_cut_off_agents(self.store, seconds=seconds)

    def advance(self, *events: dict[str, Any]) -> None:
        """Apply *events* to the newest restart."""
        record = self.state().record
        assert record is not None
        with self.store.change(record["restart_id"]) as change:
            change.advance(events)

    def rows(self) -> dict[str, dict[str, Any]]:
        """Return the agents in the newest restart record, by name."""
        record = self.state().record
        assert record is not None
        return {row["name"] or key: row for key, row in record["agents"].items()}

    def outcomes(self) -> dict[str, tuple[str, str]]:
        """Return the state of each agent in the record, and why."""
        return {n: (row["state"], row["reason"]) for n, row in self.rows().items()}


class Agents:
    """Agents that run on a :class:`Machine`, as their files show them."""

    def __init__(self, machine: Machine, root: Path) -> None:
        self.machine = machine
        self.workspace = root / "workspace"
        self.workspace.mkdir()
        self._count = 0

    # --- Agents -------------------------------------------------------------

    def waiting(self, name: str, **options: Any) -> Path:
        """Write an agent that waits for another one."""
        files = {"waiting.json": {"waiting_for": ["nobody"]}}
        return self.agent(name, files=files, lifecycle_phase="booting", **options)

    def working(self, name: str, **options: Any) -> Path:
        meta = {"run_started_at": "2027-01-15T12:00:00+00:00", **options}
        meta.setdefault("lifecycle_phase", "provider_running")
        return self.agent(name, **meta)

    def agent(
        self,
        name: str,
        *,
        project: str = PROJECT,
        files: dict[str, dict[str, Any]] | None = None,
        workspace: int | None = 12,
        saved_start: bool = True,
        launched: bool = True,
        **meta: Any,
    ) -> Path:
        """Write a turn of the running boot, and its claim on *workspace*.

        Without *launched* it is a later turn of a process that runs already.
        """
        from sase.artifacts import launch_artifacts_dir

        self._count += 1
        timestamp = f"270115_12{self._count:04d}"
        directory = Path(launch_artifacts_dir(project, timestamp))
        directory.mkdir(parents=True)
        project_file = sase_projects_dir() / project / f"{project}.sase"
        if not project_file.exists():
            project_file.write_text(f"NAME: {project}\n\nRUNNING:\n", encoding="utf-8")
        full_meta = {
            "name": name,
            "pid": PID,
            "process_identity": f"{self.machine.boot_id}:{1000 + self._count}",
            **({} if workspace is None else {"workspace_num": workspace}),
            **meta,
        }
        saves_start = launched and saved_start
        if saves_start:
            full_meta["runner_start_id"] = self._save_start(
                directory, project_file, timestamp, workspace
            )
        for filename, payload in (files or {}).items():
            write_json(directory / filename, {"timestamp": timestamp, **payload})
        write_json(directory / "agent_meta.json", full_meta)
        if saves_start:
            write_submitted_prompt_artifact(str(directory), "Do the work")
            complete_runner_start(
                str(directory),
                start_id=full_meta["runner_start_id"],
                arguments={},
                prompt="Do the work",
                local_macros={},
            )
        if launched and workspace is not None:
            self.claim(directory, workspace, pid=full_meta["pid"])
        self.touch(directory)
        return directory

    def claim(self, directory: Path, workspace: int, *, pid: int) -> None:
        claim = WorkspaceClaim(workspace, "ace(run)", PROJECT, pid, directory.name)
        with project_file_of(directory).open("a", encoding="utf-8") as stream:
            stream.write(claim.to_line() + "\n")

    def touch(self, directory: Path) -> None:
        """Give the files of a turn the time of the machine."""
        for path in (*directory.iterdir(), directory):
            os.utime(path, (self.machine.now, self.machine.now))

    def _save_start(
        self,
        directory: Path,
        project_file: Path,
        timestamp: str,
        workspace: int | None,
    ) -> str:
        """Save a start file the way a launch does, and return its ID."""
        project = project_file.parent.name
        arguments = (
            PROJECT,
            str(project_file),
            str(self.workspace),
            str(sase_subdir("workflows") / f"{PROJECT}_ace-run-{timestamp}.txt"),
            str(workspace or 0),
            "ace(run)",
            "/tmp/prompt.md",
            timestamp,
            "",
            project,
            "",
            "1" if project == "home" else "",
        )
        env = save_runner_start(
            str(directory),
            arguments=arguments,
            deferred_workspace=workspace == 0,
            vcs_ref=None,
            values={},
        )
        confirm_runner_start(str(directory), env)
        return env[RUNNER_START_ID_ENV]


def project_file_of(directory: Path) -> Path:
    project = directory.relative_to(sase_projects_dir()).parts[0]
    return sase_projects_dir() / project / f"{project}.sase"


def build_index() -> None:
    """Index every turn as it is on disk now."""
    from sase.core.agent_scan_facade import (
        default_agent_artifact_index_path,
        rebuild_agent_artifact_index,
    )

    rebuild_agent_artifact_index(
        default_agent_artifact_index_path(), sase_projects_dir()
    )


def write_json(path: Path, payload: object) -> None:
    path.write_text(json.dumps(payload), encoding="utf-8")


def change_json(path: Path, change: Callable[[dict[str, Any]], None]) -> None:
    payload = json.loads(path.read_text(encoding="utf-8"))
    change(payload)
    write_json(path, payload)
