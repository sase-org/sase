"""Forced name-reuse cleanup abort tests for epic ``sase bead work``."""

from __future__ import annotations

from pathlib import Path

import pytest

from sase.bead import cli as bead_cli
from sase.bead.model import Status
from sase.bead.project import BeadProject

from .cli_work_helpers import (
    FakeLaunchResult,
    make_args,
    seed_diamond,
    write_bead_agent_meta,
)

pytestmark = pytest.mark.usefixtures("fake_cli_work_macros")


@pytest.mark.parametrize("conflict_target", ["phase", "land"])
def test_work_expected_name_container_conflict_leaves_out_its_slot(
    project_dir: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    conflict_target: str,
) -> None:
    """A name that a clan holds blocks its own slot and what waits for it."""
    epic_id, phase_ids = seed_diamond(project_dir)
    is_phase = conflict_target == "phase"
    conflict_name = phase_ids[0] if is_phase else f"{epic_id}.land"
    fake_home = project_dir / "home"
    fake_home.mkdir()
    write_bead_agent_meta(
        fake_home,
        f"{conflict_name}.member",
        bead_id=phase_ids[0] if is_phase else epic_id,
        agent_clan=conflict_name,
    )
    monkeypatch.setattr(Path, "home", lambda: fake_home)
    launched: list[str] = []
    monkeypatch.setattr(
        "sase.agent.launcher.launch_agent_from_cwd",
        lambda query, extra_env=None, segment_extra_env=None, origin=None: (
            launched.append(query) or FakeLaunchResult()
        ),
    )

    with pytest.raises(SystemExit) as excinfo:
        bead_cli.handle_bead_work(make_args(epic_id, yes_to_all=True))
    assert excinfo.value.code == 1

    err = capsys.readouterr().err
    assert (
        f"agent name '{conflict_name}' is reserved by a populated clan container" in err
    )
    assert "cannot be force-reused" in err
    with BeadProject(project_dir) as proj:
        phases = [proj.show(phase_id) for phase_id in phase_ids]
        epic = proj.show(epic_id)
    assert epic.assignee == ""
    if is_phase:
        # Every other phase waits for the first one, and the land agent too.
        assert launched == [] and not epic.is_ready_to_work
        assert "5 agents were not started" in err
        assert {phase.status for phase in phases} == {Status.OPEN}
    else:
        [query] = launched
        assert f"#bd/land_epic:{epic_id}" not in query
        assert "1 agent was not started" in err
        assert [phase.assignee for phase in phases] == phase_ids


@pytest.mark.parametrize(
    "failure_mode",
    [
        pytest.param("member-errors", id="member-wipe-errors"),
        pytest.param("residual-agent-session", id="residual-agent-session-reservation"),
    ],
)
def test_work_agent_session_cleanup_failure_aborts_before_mutation(
    project_dir: Path,
    monkeypatch: pytest.MonkeyPatch,
    failure_mode: str,
) -> None:
    from sase.agent.names import AgentNameWipeResult

    epic_id, phase_ids = seed_diamond(project_dir)
    fake_home = project_dir / "home"
    fake_home.mkdir()
    agent_session_name = phase_ids[0]
    plan_name = f"{agent_session_name}--plan"
    code_name = f"{agent_session_name}--code"
    write_bead_agent_meta(
        fake_home,
        plan_name,
        bead_id=phase_ids[0],
        done=True,
        outcome="completed",
        agent_session=agent_session_name,
        agent_session_role="plan",
    )
    write_bead_agent_meta(
        fake_home,
        code_name,
        bead_id=phase_ids[0],
        done=True,
        outcome="failed",
        agent_session=agent_session_name,
        agent_session_role="code",
    )
    monkeypatch.setattr(Path, "home", lambda: fake_home)

    def fake_wipe(name: str) -> AgentNameWipeResult:
        if name == plan_name and failure_mode == "member-errors":
            return AgentNameWipeResult(
                target_name=name,
                found=True,
                errors=("kaboom",),
            )
        if name in {plan_name, code_name}:
            if failure_mode == "residual-agent-session":
                return AgentNameWipeResult(
                    target_name=name,
                    found=True,
                    registry_names_removed=(),
                )
            return AgentNameWipeResult(
                target_name=name,
                found=True,
                registry_names_removed=(name,),
            )
        return AgentNameWipeResult(target_name=name, found=False)

    monkeypatch.setattr("sase.agent.names.wipe_agent_name_for_reuse", fake_wipe)
    monkeypatch.setattr(
        "sase.agent.names.rebuild_name_registry",
        lambda: {
            "entries": {agent_session_name: {}}
            if failure_mode == "residual-agent-session"
            else {}
        },
    )
    launched: list[str] = []
    monkeypatch.setattr(
        "sase.agent.launcher.launch_agent_from_cwd",
        lambda query, extra_env=None, segment_extra_env=None, origin=None: (
            launched.append(query) or FakeLaunchResult()
        ),
    )
    monkeypatch.setattr(
        "sase.bead.sync.commit_epic_graph_checkpoint",
        lambda *args, **kwargs: pytest.fail("aborted launch must not commit"),
    )

    with pytest.raises(SystemExit) as excinfo:
        bead_cli.handle_bead_work(make_args(epic_id, yes_to_all=True))
    assert excinfo.value.code == 1
    assert launched == []
    with BeadProject(project_dir) as proj:
        assert proj.show(epic_id).is_ready_to_work is False
        for phase_id in phase_ids:
            phase = proj.show(phase_id)
            assert phase.status == Status.OPEN
            assert phase.assignee == ""


@pytest.mark.parametrize(
    "failure_mode",
    [
        pytest.param("raise", id="wipe-raises"),
        pytest.param("errors", id="wipe-reports-errors"),
        pytest.param("residual", id="name-still-reserved"),
    ],
)
def test_work_force_reuse_cleanup_failure_aborts_before_mutation(
    project_dir: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    failure_mode: str,
) -> None:
    """A failed forced-reuse wipe aborts before any bead mutation or launch."""
    from sase.agent.names import AgentNameWipeResult

    epic_id, phase_ids = seed_diamond(project_dir)
    fake_home = project_dir / "home"
    fake_home.mkdir()
    write_bead_agent_meta(
        fake_home,
        phase_ids[0],
        bead_id=phase_ids[0],
        waiting=True,
    )
    monkeypatch.setattr(Path, "home", lambda: fake_home)

    def fake_wipe(name: str) -> AgentNameWipeResult:
        if failure_mode == "raise":
            raise RuntimeError("kaboom")
        if failure_mode == "errors":
            return AgentNameWipeResult(target_name=name, found=True, errors=("kaboom",))
        # residual: found but never removed from the registry.
        return AgentNameWipeResult(
            target_name=name, found=True, registry_names_removed=()
        )

    monkeypatch.setattr("sase.agent.names.wipe_agent_name_for_reuse", fake_wipe)

    launched: list[str] = []
    monkeypatch.setattr(
        "sase.agent.launcher.launch_agent_from_cwd",
        lambda query, extra_env=None, segment_extra_env=None, origin=None: (
            launched.append(query) or FakeLaunchResult()
        ),
    )
    monkeypatch.setattr(
        "sase.bead.sync.commit_epic_graph_checkpoint",
        lambda *args, **kwargs: pytest.fail("aborted launch must not commit"),
    )

    with pytest.raises(SystemExit) as excinfo:
        bead_cli.handle_bead_work(make_args(epic_id, yes_to_all=True))
    assert excinfo.value.code == 1

    err = capsys.readouterr().err
    assert "forced reuse cleanup" in err
    assert launched == []
    with BeadProject(project_dir) as proj:
        assert proj.show(epic_id).is_ready_to_work is False
        for pid in phase_ids:
            phase = proj.show(pid)
            assert phase.status == Status.OPEN
            assert phase.assignee == ""
