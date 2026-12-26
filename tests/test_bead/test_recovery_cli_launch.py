"""``sase bead work`` run with a recovery proc's own environment.

A recovery proc runs in a leased checkout of the epic's project, where bead
routing finds the epic locally and names no project. These tests take the
environment from the proc request itself, run the CLI entry point in such a
checkout, and stub only the final process spawn, so they cover the guard, the
work plan, and what a launched agent inherits.
"""

from __future__ import annotations

import os
import shutil
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from sase.bead import cli as bead_cli
from sase.bead._recovery_submit_rearm import _rearm_proc_request
from sase.bead._recovery_submit_zombie import _recovery_proc_request
from sase.bead.model import BeadTier, IssueType
from sase.bead.project import BeadProject
from sase.bead.recovery_submit import (
    SASE_RECOVERY_CLOSE_TOKEN_ENV,
    SASE_RECOVERY_PROJECT_ENV,
    SASE_RECOVERY_REARM_BOOT_ID_ENV,
)
from sase.bead.work import SASE_BEAD_ID_ENV
from sase.bead.zombie import load_zombie_report
from sase.running_field import ClaimResult

from ._epic_rearm_helpers import (
    BOOT_NOW,
    PROJECT,
    land_name,
    pin_boot,
    route_home,
    route_store,
    write_slot,
)
from .cli_work_helpers import make_args, seed_diamond
from .resolution_test_helpers import isolate_bead_store_resolution
from .test_epic_rearm_guard import (
    _forbid_every_mutation,
    _route_zombie_ownership_to_disk,
)

pytestmark = pytest.mark.usefixtures("fake_cli_work_macros")


class _Spawns:
    """Runs the real spawn path of every launched segment, minus the process."""

    def __init__(self, home: Path) -> None:
        self.names: set[str] = set()
        self.envs: list[dict[str, str]] = []
        self._project_file = home / ".sase" / "projects" / PROJECT / f"{PROJECT}.sase"
        self._workspace = home / "agent-workspace"
        self._workspace.mkdir()

    def launch(
        self,
        _query: str,
        *,
        segment_extra_env: tuple[dict[str, str], ...],
        expected_names: set[str],
        launch_context: object,
    ) -> list[Any]:
        from sase.agent.launch_spawn import spawn_agent_subprocess

        del launch_context
        self.names |= expected_names
        return [
            spawn_agent_subprocess(
                cl_name=PROJECT,
                project_file=str(self._project_file),
                project_name=PROJECT,
                workspace_dir=str(self._workspace),
                workspace_num=3,
                workflow_name=f"ace(run)-{index}",
                prompt="Do the work.",
                timestamp=f"261215_12000{index}",
                extra_env=extra_env,
            )
            for index, extra_env in enumerate(segment_extra_env)
        ]

    def spawn(self, *_args: Any, env: dict[str, str], **_kwargs: Any) -> int:
        self.envs.append(dict(env))
        return 4321


@pytest.fixture
def home(project_dir: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    pin_boot(monkeypatch)
    route_store(monkeypatch, project_dir)
    routed = route_home(monkeypatch, project_dir)
    _write_project_spec(routed, PROJECT)
    isolate_bead_store_resolution(monkeypatch, project_dir, project_name=PROJECT)
    for name in list(os.environ):
        if name.startswith("SASE_RECOVERY_"):
            monkeypatch.delenv(name)
    return routed


@pytest.fixture
def spawns(home: Path, monkeypatch: pytest.MonkeyPatch) -> _Spawns:
    recorder = _Spawns(home)
    monkeypatch.setattr(
        "sase.bead.cli_work_handler_publish.checkpoint_epic_work_launch",
        lambda *_args, **_kwargs: False,
    )
    monkeypatch.setattr(
        "sase.bead.cli_work_handler_publish.launch_bead_work_agents", recorder.launch
    )
    monkeypatch.setattr(
        "sase.core.agent_launch_facade.spawn_prepared_agent_process", recorder.spawn
    )
    monkeypatch.setattr(
        "sase.running_field.claim_workspace",
        lambda *_args, **_kwargs: ClaimResult(success=True),
    )
    monkeypatch.setattr(
        "sase.config.require_agent_owner_identity", lambda: SimpleNamespace()
    )
    return recorder


def _write_project_spec(home: Path, project: str) -> None:
    spec = home / ".sase" / "projects" / project / f"{project}.sase"
    spec.parent.mkdir(parents=True, exist_ok=True)
    spec.write_text("", encoding="utf-8")


def _seed_zombie(project_dir: Path, home: Path) -> tuple[str, str]:
    """Return a stranded epic whose land agent ended, and its closed phase."""
    with BeadProject(project_dir) as project:
        epic = project.create("Landing epic", IssueType.PLAN, tier=BeadTier.EPIC)
        project.update(epic.id, status="in_progress", assignee=land_name(epic.id))
        phase = project.create("Phase", IssueType.PHASE, parent_id=epic.id)
        project.close([phase.id], reason="done")
    write_slot(home, land_name(epic.id), epic_id=epic.id, waiting=False, done=True)
    return epic.id, phase.id


def _close_token(epic_id: str) -> str:
    (row,) = load_zombie_report(PROJECT).report.rows
    assert (row.plan_id, row.state) == (epic_id, "zombie")
    assert row.close_token
    return row.close_token


def _run_proc(monkeypatch: pytest.MonkeyPatch, request: Any, **env: str) -> None:
    """Run the proc's logical command with its environment in this process."""
    for name, value in {**(request.env or {}), **env}.items():
        monkeypatch.setenv(name, value)
    assert request.command[:3] == ["sase", "bead", "work"]
    bead_cli.handle_bead_work(make_args(request.command[3], yes_to_all=True))


def test_zombie_recovery_proc_launches_only_the_land_agent(
    project_dir: Path, home: Path, spawns: _Spawns, monkeypatch: pytest.MonkeyPatch
) -> None:
    epic_id, _phase_id = _seed_zombie(project_dir, home)
    _route_zombie_ownership_to_disk(monkeypatch)
    request = _recovery_proc_request(
        project=PROJECT, epic_id=epic_id, close_token=_close_token(epic_id)
    )

    _run_proc(monkeypatch, request)

    assert spawns.names == {land_name(epic_id)}
    (child,) = spawns.envs
    assert child[SASE_BEAD_ID_ENV] == epic_id
    assert not [name for name in child if name.startswith("SASE_RECOVERY_")]
    # The proc's own command kept its guard; only the agents lose it.
    assert os.environ[SASE_RECOVERY_CLOSE_TOKEN_ENV]


def test_rearm_proc_launches_the_eligible_waiters(
    project_dir: Path, home: Path, spawns: _Spawns, monkeypatch: pytest.MonkeyPatch
) -> None:
    epic_id, (first, *waiting) = seed_diamond(project_dir)
    with BeadProject(project_dir) as project:
        project.close([first], reason="done")
    for phase_id in waiting:
        write_slot(home, phase_id, epic_id=epic_id, phase_bead_id=phase_id)
    write_slot(home, land_name(epic_id), epic_id=epic_id)
    request = _rearm_proc_request(project=PROJECT, epic_id=epic_id, boot_id=BOOT_NOW)

    _run_proc(monkeypatch, request)

    assert spawns.names == {*waiting, land_name(epic_id)}
    assert {env[SASE_BEAD_ID_ENV] for env in spawns.envs} == {*waiting, epic_id}
    assert not [
        name for env in spawns.envs for name in env if name.startswith("SASE_RECOVERY_")
    ]


@pytest.mark.parametrize("kind", ["zombie", "rearm"])
@pytest.mark.parametrize(
    ("claimed_project", "checkout", "message"),
    [
        ("beta", PROJECT, "this checkout belongs to 'alpha'"),
        (PROJECT, "beta", "this checkout belongs to 'beta'"),
        ("", PROJECT, "the project identity is unknown"),
    ],
)
def test_recovery_proc_with_a_wrong_or_unknown_project_is_refused(
    project_dir: Path,
    home: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    kind: str,
    claimed_project: str,
    checkout: str,
    message: str,
) -> None:
    epic_id, _phase_ids = seed_diamond(project_dir)
    _write_project_spec(home, "beta")
    isolate_bead_store_resolution(monkeypatch, project_dir, project_name=checkout)
    _forbid_every_mutation(monkeypatch)
    request = (
        _recovery_proc_request(project=PROJECT, epic_id=epic_id, close_token="t:1")
        if kind == "zombie"
        else _rearm_proc_request(project=PROJECT, epic_id=epic_id, boot_id=BOOT_NOW)
    )

    with pytest.raises(SystemExit) as excinfo:
        _run_proc(monkeypatch, request, **{SASE_RECOVERY_PROJECT_ENV: claimed_project})

    assert excinfo.value.code == 1
    assert message in capsys.readouterr().err


def test_zombie_recovery_refuses_a_phase_reopened_in_the_leased_store(
    project_dir: Path,
    home: Path,
    tmp_path_factory: pytest.TempPathFactory,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """The guard reads the primary store, which has not seen the reopen yet."""
    epic_id, phase_id = _seed_zombie(project_dir, home)
    primary = tmp_path_factory.mktemp("primary")
    shutil.copytree(project_dir / "sdd", primary / "sdd")
    route_store(monkeypatch, primary)
    _route_zombie_ownership_to_disk(monkeypatch)
    token = _close_token(epic_id)
    with BeadProject(project_dir) as leased:
        leased.update(phase_id, status="open")
    _forbid_every_mutation(monkeypatch)

    with pytest.raises(SystemExit) as excinfo:
        _run_proc(
            monkeypatch,
            _recovery_proc_request(project=PROJECT, epic_id=epic_id, close_token=token),
        )

    assert excinfo.value.code == 1
    error = capsys.readouterr().err
    assert f"still has open phases ({phase_id})" in error
    assert "launches only the land agent" in error


def test_a_manual_run_beside_a_leftover_project_variable_is_unguarded(
    project_dir: Path, home: Path, spawns: _Spawns, monkeypatch: pytest.MonkeyPatch
) -> None:
    epic_id, phase_ids = seed_diamond(project_dir)
    monkeypatch.setenv(SASE_RECOVERY_PROJECT_ENV, "beta")
    assert SASE_RECOVERY_REARM_BOOT_ID_ENV not in os.environ

    bead_cli.handle_bead_work(make_args(epic_id, yes_to_all=True))

    assert spawns.names == {*phase_ids, land_name(epic_id)}
