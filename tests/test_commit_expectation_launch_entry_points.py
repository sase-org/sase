"""Every stamped and excluded launch entry point for the expected-commit stamp."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest

from sase.agent.launch_types import AgentLaunchResult
from sase.agent.restart import execute_agent_restart
from sase.axe.commit_expectation_stamp import (
    COMMIT_EXPECTATION_FIELD,
    MODE_OPTIONAL,
    SASE_COMMIT_EXPECTATION_ENV,
    SOURCE_ROLE_CODE,
    SOURCE_WORK_PHASE_BEAD,
    SOURCE_WORK_TASK_BEAD,
    CommitExpectationRequest,
    _decode_commit_expectation_request,
    _new_commit_expectation,
)
from sase.bead.model import PhaseSize
from sase.bead.work import epic_work_segment_env, task_work_segment_env
from sase.bead.work_plan import EpicWorkPlan, _PhaseAssignment
from tests._agent_restart_helpers import (
    dummy_plan,
    make_restartable_agent,
    successful_kill,
)


def _request(env: dict[str, str] | None) -> CommitExpectationRequest | None:
    return _decode_commit_expectation_request(
        (env or {}).get(SASE_COMMIT_EXPECTATION_ENV)
    )


def _epic_plan(
    *, phase_size: PhaseSize | None = PhaseSize.MEDIUM, expect_commit: bool = True
) -> EpicWorkPlan:
    return EpicWorkPlan(
        epic_id="e1",
        launch_tag_id="e1",
        total_phase_count=2,
        phase_bead_ids=("e1.1", "e1.2"),
        waves=(
            (
                _PhaseAssignment(
                    bead_id="e1.1",
                    agent_name="e1.1",
                    waits_on=(),
                    blocker_bead_ids=(),
                    wave=0,
                    size=phase_size,
                    expect_commit=expect_commit,
                ),
            ),
            (
                _PhaseAssignment(
                    bead_id="e1.2",
                    agent_name="e1.2",
                    waits_on=("e1.1",),
                    blocker_bead_ids=("e1.1",),
                    wave=1,
                    size=PhaseSize.LARGE,
                ),
            ),
        ),
        land_agent_name="e1.land",
        land_waits_on=("e1.1", "e1.2"),
    )


# -- sase bead work ----------------------------------------------------------


@pytest.mark.parametrize(
    ("size", "stamped"),
    [
        (PhaseSize.XSMALL, True),
        (PhaseSize.SMALL, True),
        (PhaseSize.MEDIUM, True),
        (None, True),
        (PhaseSize.LARGE, False),
        (PhaseSize.XLARGE, False),
    ],
)
def test_phase_stamp_policy_tracks_direct_implementation_size(
    size: PhaseSize | None, stamped: bool
) -> None:
    phase, _planning_phase, land = epic_work_segment_env(
        _epic_plan(phase_size=size), plan_ref="sdd/plans/e1.md"
    )

    request = _request(phase)
    if stamped:
        assert request is not None
        assert request.source == SOURCE_WORK_PHASE_BEAD
        assert request.assignment_id is None
    else:
        assert request is None
    assert SASE_COMMIT_EXPECTATION_ENV not in land


@pytest.mark.parametrize("size", [PhaseSize.LARGE, PhaseSize.XLARGE])
def test_targeted_planning_phase_is_unstamped_even_when_opted_out(
    size: PhaseSize,
) -> None:
    (env,) = epic_work_segment_env(
        _epic_plan(phase_size=size, expect_commit=False),
        plan_ref="sdd/plans/e1.md",
        launch_names=frozenset({"e1.1"}),
    )

    assert _request(env) is None
    assert SASE_COMMIT_EXPECTATION_ENV not in env


@pytest.mark.parametrize(
    ("size", "stamped"),
    [
        (None, True),
        (PhaseSize.XSMALL, True),
        (PhaseSize.SMALL, True),
        (PhaseSize.MEDIUM, True),
        (PhaseSize.LARGE, False),
        (PhaseSize.XLARGE, False),
    ],
)
def test_task_stamp_policy_tracks_direct_implementation_size(
    size: PhaseSize | None, stamped: bool
) -> None:
    (env,) = task_work_segment_env("sase-42", size=size)

    request = _request(env)
    if stamped:
        assert request is not None and request.source == SOURCE_WORK_TASK_BEAD
    else:
        assert request is None


# -- direct-approval coder ladder --------------------------------------------


def _launch_result() -> AgentLaunchResult:
    return AgentLaunchResult(
        pid=1,
        workspace_num=1,
        workspace_dir="/tmp/ws",
        output_path="/tmp/out",
        artifacts_dir="/tmp/art",
        agent_name="coder",
    )


def _direct_approval_env(tmp_path: Path) -> dict[str, str]:
    from sase.main.plan_direct_approval_launch import launch_coder_once

    seen: list[dict[str, str]] = []

    def _fake_launch(prompt: str, extra_env: Any = None, **_kwargs: Any) -> Any:
        seen.append(dict(extra_env or {}))
        return [_launch_result()]

    with patch(
        "sase.agent.launch_cwd.launch_agents_from_cwd", side_effect=_fake_launch
    ):
        launch_coder_once("+demo #coder(plan:202612/work.md)", tmp_path / "work.md")
    assert len(seen) == 1
    return seen[0]


def test_direct_approval_and_fallback_coders_are_stamped(tmp_path: Path) -> None:
    request = _request(_direct_approval_env(tmp_path))

    assert request is not None and request.source == SOURCE_ROLE_CODE


# -- sase agent restart ------------------------------------------------------


@pytest.fixture(autouse=True)
def _isolate_sase_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SASE_HOME", str(tmp_path / "sase-home"))


def _restart_envs(tmp_path: Path, meta: dict[str, Any]) -> list[Any]:
    artifacts = make_restartable_agent(tmp_path)
    plan = dummy_plan(artifacts, meta=meta)
    launched: list[Any] = []

    def _launch(*_args: object, **kwargs: Any) -> list[AgentLaunchResult]:
        launched.append(kwargs.get("segment_extra_env"))
        return [_launch_result()]

    with (
        patch(
            "sase.agent.running.kill_named_agent",
            return_value=successful_kill(),
        ),
        patch("sase.agent.force_reuse_launch.apply_force_reuse_launch"),
        patch("sase.agent.launch_cwd.launch_agents_from_cwd", side_effect=_launch),
    ):
        execute_agent_restart(plan)
    assert len(launched) == 1
    return list(launched[0])


def test_restarted_phase_worker_starts_a_new_assignment(tmp_path: Path) -> None:
    stamp = _new_commit_expectation(SOURCE_WORK_PHASE_BEAD, mode=MODE_OPTIONAL)

    (env,) = _restart_envs(tmp_path, {"name": "e1.1", COMMIT_EXPECTATION_FIELD: stamp})

    request = _request(env)
    assert request == CommitExpectationRequest(
        source=SOURCE_WORK_PHASE_BEAD, mode=MODE_OPTIONAL
    )


def test_restarting_an_unstamped_agent_adds_nothing(tmp_path: Path) -> None:
    assert _restart_envs(tmp_path, {"name": "02p"}) == [None]


# -- spawn-on-retry ----------------------------------------------------------


def test_spawned_retry_child_continues_the_assignment(tmp_path: Path) -> None:
    from sase.axe.run_agent_retry_spawn import _commit_expectation_retry_env

    stamp = _new_commit_expectation(SOURCE_ROLE_CODE)
    (tmp_path / "agent_meta.json").write_text(
        json.dumps({"name": "a--code", COMMIT_EXPECTATION_FIELD: stamp}),
        encoding="utf-8",
    )

    request = _request(_commit_expectation_retry_env(str(tmp_path), "a--code"))

    assert request == CommitExpectationRequest(
        source=SOURCE_ROLE_CODE,
        assignment_id=stamp["assignment_id"],
        inherited_from="a--code",
    )
