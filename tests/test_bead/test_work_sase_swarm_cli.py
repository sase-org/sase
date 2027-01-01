"""Tests for CLI selection, preclaim, and rollback of declared-swarm tasks."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from sase.agent.launch_validation import iter_explicit_launch_name_directives
from sase.agent.multi_prompt import split_segments_protecting_fences
from sase.bead.cli_work_task import TaskBeadWorkError, launch_task_bead_work
from sase.bead.model import Status
from sase.bead.project import BeadProject
from sase.bead.work_types import SASE_BEAD_ID_ENV
from tests.test_bead._work_sase_swarm_helpers import (
    NamedLaunchResult,
    install_swarm_fixture,  # noqa: F401 (registers the install_swarm fixture)
    swarm_cli_fixture,  # noqa: F401 (registers the swarm_cli fixture)
)
from tests.test_bead.cli_work_helpers import FakeLaunchResult, write_bead_agent_meta


def test_cli_dry_run_matches_launch_selection_and_ownership(
    swarm_cli: Callable[[str], str],
    project_dir: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    task_id = swarm_cli("#deep_dive(linker=true):: Frame")
    clan = f"study.{task_id.replace('.', '_')}"
    lead = f"{clan}.final"
    expected = {f"{clan}.alpha", lead, f"{clan}.linker"}

    with BeadProject(project_dir) as proj:
        dry = launch_task_bead_work(proj, task_id, dry_run=True, yes=True, no_push=True)
        assert dry.launch_state == "dry_run"
        assert proj.show(task_id).status is Status.READY
    out = capsys.readouterr().out
    assert f"3 agent(s) in clan {clan}" in out
    assert f"%id(!{lead}, bead={task_id})" in out
    assert out.count(f"bead={task_id}") == 1

    calls: list[dict[str, Any]] = []

    def _fake_launch(query: str, **kwargs: Any) -> list[Any]:
        calls.append({"query": query, **kwargs})
        return [
            NamedLaunchResult(name, 9 if name == lead else 5)
            for name in sorted(kwargs["expected_names"])
        ]

    monkeypatch.setattr(
        "sase.bead._cli_work_task_launch.launch_bead_work_agents", _fake_launch
    )
    with BeadProject(project_dir) as proj:
        result = launch_task_bead_work(
            proj, task_id, dry_run=False, yes=True, no_push=True
        )
        assert result.launched and result.agent_name == lead
        assert proj.show(task_id).assignee == lead
    [call] = calls
    assert call["expected_names"] == expected
    envs = call["segment_extra_env"]
    assert [SASE_BEAD_ID_ENV in env for env in envs] == [False, True, False]
    # Launch consumes the confirmed force-reuse markers but keeps every owner.
    launched = split_segments_protecting_fences(call["query"])
    assert {
        directive.name
        for segment in launched
        for directive in iter_explicit_launch_name_directives(segment)
    } == expected


def test_cli_partial_relaunch_and_rollback_use_declared_lead_ownership(
    swarm_cli: Callable[[str], str],
    project_dir: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    task_id = swarm_cli("#deep_dive(plan=true)")
    clan = f"study.{task_id.replace('.', '_')}"
    lead = f"{clan}.final"
    calls: list[dict[str, Any]] = []

    def _fake_launch(query: str, **kwargs: Any) -> list[Any]:
        calls.append({"query": query, **kwargs})
        return [NamedLaunchResult(name, 5) for name in sorted(kwargs["expected_names"])]

    monkeypatch.setattr(
        "sase.bead._cli_work_task_launch.launch_bead_work_agents", _fake_launch
    )
    fake_home = project_dir / "home"
    fake_home.mkdir()
    write_bead_agent_meta(
        fake_home,
        f"{clan}.alpha",
        done=False,
        agent_clan=clan,
        extra_meta={"launch_bead_id": task_id},
    )
    monkeypatch.setattr(Path, "home", lambda: fake_home)

    with BeadProject(project_dir) as proj:
        result = launch_task_bead_work(
            proj, task_id, dry_run=False, yes=True, no_push=True
        )
        assert result.launched and result.agent_name == lead
    assert calls[0]["expected_names"] == {lead, f"{clan}.plan"}
    assert len(split_segments_protecting_fences(calls[0]["query"])) == 2
    assert len(calls[0]["segment_extra_env"]) == 2

    monkeypatch.setattr(
        "sase.bead._cli_work_task_launch.launch_bead_work_agents",
        lambda *_a, **_k: [FakeLaunchResult()],
    )
    rollbacks: list[str] = []
    monkeypatch.setattr(
        "sase.bead._cli_work_task_launch.rollback_task_work_launch",
        lambda _p, tid, **_k: rollbacks.append(tid),
    )
    with BeadProject(project_dir) as proj:
        with pytest.raises(TaskBeadWorkError, match="expected 2 task agent"):
            launch_task_bead_work(proj, task_id, dry_run=False, yes=True, no_push=True)
    assert rollbacks == [task_id]


def test_cli_refusal_mutates_nothing(
    swarm_cli: Callable[[str], str],
    project_dir: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    task_id = swarm_cli("#deep_dive\n#plan")
    touched: list[str] = []

    def _record_checkpoint(*_args: object, **_kwargs: object) -> None:
        touched.append("checkpoint")

    def _record_launch(*_args: object, **_kwargs: object) -> list[Any]:
        touched.append("launch")
        return []

    monkeypatch.setattr(
        "sase.bead._cli_work_task_launch.checkpoint_task_work_launch",
        _record_checkpoint,
    )
    monkeypatch.setattr(
        "sase.bead._cli_work_task_launch.launch_bead_work_agents", _record_launch
    )
    with BeadProject(project_dir) as proj:
        with pytest.raises(TaskBeadWorkError, match="plan=true"):
            launch_task_bead_work(proj, task_id, dry_run=False, yes=True, no_push=True)
        assert proj.show(task_id).status is Status.READY
        assert proj.show(task_id).assignee == ""
    assert touched == []
