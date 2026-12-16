"""Shared helpers for wait_checks chop script tests."""

import json
import sys
from dataclasses import dataclass
from pathlib import Path

import pytest

from sase.axe.chop_script_context import ChopScriptContext, write_chop_context
from sase.bead.model import IssueType
from sase.bead.project import BeadProject
from sase.scripts.sase_chop_wait_checks import main as wait_checks_main

from tests._agent_names_fixtures import make_agent
from tests.test_bead._epic_rearm_helpers import (
    PROJECT,
    land_name,
    pin_boot,
    route_store,
    write_slot,
)
from tests.test_bead.resolution_test_helpers import isolate_bead_store_resolution


def write_context(tmp_path: Path) -> Path:
    path = tmp_path / "context.json"
    write_chop_context(
        ChopScriptContext(
            max_hook_runners=3,
            max_agent_runners=3,
            zombie_timeout_seconds=600,
            query="status:Ready",
            lumberjack_name="wait_checks",
            state_dir=str(tmp_path / "state"),
            all_patches_file=str(tmp_path / "all.json"),
            filtered_patches_file=str(tmp_path / "filtered.json"),
        ),
        str(path),
    )
    return path


def make_waiting_agent(
    base: Path,
    *waiting_for: str,
    suffix: str = "waiter",
    wait_for_artifacts: list[dict[str, str]] | None = None,
    wait_for_fork_sources: list[dict[str, object]] | None = None,
    wait_for_beads: list[str] | None = None,
    wait_for_epics_of: list[str] | None = None,
    wait_epic_follows: list[dict] | None = None,
) -> Path:
    artifact_dir = base / ".sase/projects/proj/artifacts/ace-run" / suffix
    artifact_dir.mkdir(parents=True)
    marker = {
        "waiting_for": list(waiting_for),
        "cl_name": "waiter-cl",
        "timestamp": "waiter",
    }
    if wait_for_artifacts is not None:
        marker["wait_for_artifacts"] = wait_for_artifacts
    if wait_for_fork_sources is not None:
        marker["wait_for_fork_sources"] = wait_for_fork_sources
    if wait_for_beads is not None:
        marker["wait_for_beads"] = wait_for_beads
    if wait_for_epics_of is not None:
        marker["wait_for_epics_of"] = wait_for_epics_of
    if wait_epic_follows is not None:
        marker["wait_epic_follows"] = wait_epic_follows
    (artifact_dir / "waiting.json").write_text(
        json.dumps(marker),
        encoding="utf-8",
    )
    return artifact_dir


def make_submitted_planner(
    base: Path,
    timestamp: str,
    name: str,
    *,
    plan_path: str | None = "sdd/plans/202606/example.md",
    role_suffix: str = "--plan",
    write_plan_path_json: bool = True,
    promoted: bool = True,
    agent_name: str | None = None,
) -> Path:
    """Create a submitted-and-waiting planner artifact (no done.json)."""
    artifact_dir = make_agent(
        base,
        "proj",
        timestamp,
        agent_name or name,
        workflow_name=name if promoted else None,
        agent_session=name if promoted else None,
        role_suffix=role_suffix,
    )
    meta_path = artifact_dir / "agent_meta.json"
    meta = json.loads(meta_path.read_text(encoding="utf-8"))
    meta["plan"] = True
    meta["plan_submitted_at"] = ["2026-06-25T18:47:16+00:00"]
    if plan_path is not None:
        meta["plan_path"] = plan_path
    meta_path.write_text(json.dumps(meta), encoding="utf-8")
    if write_plan_path_json and plan_path is not None:
        (artifact_dir / "plan_path.json").write_text(
            json.dumps({"plan_path": plan_path}), encoding="utf-8"
        )
    return artifact_dir


def write_workflow_state(
    artifact_dir: Path,
    *,
    status: str = "completed",
    step_status: str = "completed",
    marker_status: str = "completed",
) -> None:
    (artifact_dir / "workflow_state.json").write_text(
        json.dumps(
            {
                "workflow_name": "run",
                "status": status,
                "current_step_index": 0,
                "steps": [
                    {
                        "name": "main",
                        "status": step_status,
                        "error": None,
                        "traceback": None,
                    }
                ],
                "appears_as_agent": True,
            }
        ),
        encoding="utf-8",
    )
    (artifact_dir / "prompt_step_main.json").write_text(
        json.dumps(
            {
                "step_name": "main",
                "status": marker_status,
                "error": None,
                "traceback": None,
            }
        ),
        encoding="utf-8",
    )


def run_wait_checks(tmp_path: Path, monkeypatch) -> None:
    context_path = write_context(tmp_path)
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    monkeypatch.setattr(
        sys,
        "argv",
        ["sase_chop_wait_checks", "--context", str(context_path)],
    )
    wait_checks_main()


@dataclass(frozen=True)
class RearmEpic:
    """An open epic with one open phase in a routed bead store.

    ``home`` is the patched home whose ``.sase/projects/<project>`` holds the
    epic's agent artifact dirs; ``repo`` holds the bead store.
    """

    home: Path
    repo: Path
    project: str
    epic_id: str
    phase_id: str

    @property
    def land_name(self) -> str:
        return land_name(self.epic_id)


def seed_rearm_epic(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> RearmEpic:
    """Seed an open epic with one open phase; pin the current boot.

    Home, the bead store, and the current boot ID (``boot-now``) are routed
    for both ``wait_checks`` and the ``epic_rearm`` fact collection.
    """
    repo = tmp_path / "repo"
    repo.mkdir()
    with BeadProject.init(repo):
        pass
    isolate_bead_store_resolution(monkeypatch, repo)
    pin_boot(monkeypatch)
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    route_store(monkeypatch, repo)
    with BeadProject(repo) as project:
        epic = project.create("Rearm epic", IssueType.PLAN)
        phase = project.create("P1", IssueType.PHASE, parent_id=epic.id)
    return RearmEpic(
        home=tmp_path,
        repo=repo,
        project=PROJECT,
        epic_id=epic.id,
        phase_id=phase.id,
    )


def make_reboot_killed_epic_waiters(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> tuple[RearmEpic, Path, Path]:
    """Seed an epic whose phase and land waiters died with a previous boot.

    Each waiter holds a pending ``waiting.json`` and a ``process_identity``
    from the foreign boot ``boot-old``. Returns the epic and the phase and
    land artifact dirs.
    """
    epic = seed_rearm_epic(tmp_path, monkeypatch)
    phase_dir = write_slot(
        epic.home, epic.phase_id, epic_id=epic.epic_id, phase_bead_id=epic.phase_id
    )
    land_dir = write_slot(epic.home, epic.land_name, epic_id=epic.epic_id)
    return epic, phase_dir, land_dir
