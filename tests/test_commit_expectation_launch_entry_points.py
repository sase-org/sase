"""Every stamped and excluded launch entry point for the expected-commit stamp."""

from __future__ import annotations

import json
from collections.abc import Iterator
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
from sase.feature_flags import override_flags
from tests._agent_restart_helpers import (
    dummy_plan,
    make_restartable_agent,
    successful_kill,
)


@pytest.fixture
def policy_on() -> Iterator[None]:
    with override_flags(expected_commit_policy=True):
        yield


@pytest.fixture
def policy_off() -> Iterator[None]:
    with override_flags(expected_commit_policy=False):
        yield


def _request(env: dict[str, str] | None) -> CommitExpectationRequest | None:
    return _decode_commit_expectation_request(
        (env or {}).get(SASE_COMMIT_EXPECTATION_ENV)
    )


def _epic_plan() -> EpicWorkPlan:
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
                    size=PhaseSize.MEDIUM,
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


@pytest.mark.usefixtures("policy_on")
def test_phase_workers_are_stamped_and_the_lander_is_not() -> None:
    phase_one, phase_two, land = epic_work_segment_env(
        _epic_plan(), plan_ref="sdd/plans/e1.md"
    )

    for env in (phase_one, phase_two):
        request = _request(env)
        assert request is not None
        assert request.source == SOURCE_WORK_PHASE_BEAD
        assert request.assignment_id is None
    assert SASE_COMMIT_EXPECTATION_ENV not in land


@pytest.mark.usefixtures("policy_on")
def test_phase_relaunched_by_bead_id_is_stamped() -> None:
    (env,) = epic_work_segment_env(
        _epic_plan(), plan_ref="sdd/plans/e1.md", launch_names=frozenset({"e1.2"})
    )

    request = _request(env)
    assert request is not None and request.source == SOURCE_WORK_PHASE_BEAD


@pytest.mark.usefixtures("policy_on")
def test_task_workers_are_stamped() -> None:
    (env,) = task_work_segment_env("sase-42")

    request = _request(env)
    assert request is not None and request.source == SOURCE_WORK_TASK_BEAD


@pytest.mark.usefixtures("policy_off")
def test_bead_work_env_is_unchanged_with_the_flag_off() -> None:
    envs = (
        *epic_work_segment_env(_epic_plan(), plan_ref="sdd/plans/e1.md"),
        *task_work_segment_env("sase-42"),
    )

    assert all(SASE_COMMIT_EXPECTATION_ENV not in env for env in envs)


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


@pytest.mark.usefixtures("policy_on")
def test_direct_approval_and_fallback_coders_are_stamped(tmp_path: Path) -> None:
    request = _request(_direct_approval_env(tmp_path))

    assert request is not None and request.source == SOURCE_ROLE_CODE


@pytest.mark.usefixtures("policy_off")
def test_direct_approval_coder_is_unstamped_with_the_flag_off(
    tmp_path: Path,
) -> None:
    assert SASE_COMMIT_EXPECTATION_ENV not in _direct_approval_env(tmp_path)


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


@pytest.mark.usefixtures("policy_on")
def test_restarted_phase_worker_starts_a_new_assignment(tmp_path: Path) -> None:
    stamp = _new_commit_expectation(SOURCE_WORK_PHASE_BEAD, mode=MODE_OPTIONAL)

    (env,) = _restart_envs(tmp_path, {"name": "e1.1", COMMIT_EXPECTATION_FIELD: stamp})

    request = _request(env)
    assert request == CommitExpectationRequest(
        source=SOURCE_WORK_PHASE_BEAD, mode=MODE_OPTIONAL
    )


@pytest.mark.usefixtures("policy_on")
def test_restarting_an_unstamped_agent_adds_nothing(tmp_path: Path) -> None:
    assert _restart_envs(tmp_path, {"name": "02p"}) == [None]


@pytest.mark.usefixtures("policy_off")
def test_restart_adds_nothing_with_the_flag_off(tmp_path: Path) -> None:
    stamp = _new_commit_expectation(SOURCE_WORK_PHASE_BEAD)

    assert _restart_envs(
        tmp_path, {"name": "e1.1", COMMIT_EXPECTATION_FIELD: stamp}
    ) == [None]


# -- spawn-on-retry ----------------------------------------------------------


@pytest.mark.usefixtures("policy_on")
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


@pytest.mark.usefixtures("policy_off")
def test_spawned_retry_env_is_empty_with_the_flag_off(tmp_path: Path) -> None:
    from sase.axe.run_agent_retry_spawn import _commit_expectation_retry_env

    stamp = _new_commit_expectation(SOURCE_ROLE_CODE)
    (tmp_path / "agent_meta.json").write_text(
        json.dumps({"name": "a--code", COMMIT_EXPECTATION_FIELD: stamp}),
        encoding="utf-8",
    )

    assert _commit_expectation_retry_env(str(tmp_path), "a--code") == {}
