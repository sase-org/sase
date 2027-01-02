"""Urgency levels for job-proposed launches, Bob dispatch, and reviewed runs."""

from __future__ import annotations

from collections.abc import Iterator, Mapping
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import patch

import pytest

from sase.agent._launch_spawn_env import runner_process_env
from sase.axe._run_agent_runner_bootstrap_meta import write_bootstrap_agent_meta
from sase.axe.chop_agents import build_chop_launch_env, extract_chop_launch_env
from sase.axe.chop_proposal_launch import launch_chop_proposals
from sase.axe.chop_proposals import prepare_chop_proposals
from sase.axe.chop_script_env import script_job_env
from sase.axe.config import ChopConfig
from sase.axe.run_agent_helpers import create_followup_artifacts
from sase.axe.run_agent_successor_admission import prompt_urgency
from sase.axe.standing_reviewed import _recipe
from sase.chops.sdk import with_worker_role
from sase.core.agent_launch_wire import AgentLaunchPreparedWire
from sase.core.runner_slots.urgency import (
    configured_job_level,
    job_urgency_level,
    read_urgency_level,
    set_urgency_profile,
)
from sase.linked_repos import LinkedRepoResolution
from sase.macro.directives import has_urgency_directive
from tests._axe_chop_proposal_launch_helpers import (
    known_project_resolver,
    patch_condition_workspace_lease,
)
from tests._queue_role_weight_helpers import (
    attach_plan,
    boot_turn,
    finish,
    machine,
    read_turn,
    turn_dir,
)
from tests._urgency_helpers import (
    CODER,
    LIMIT,
    Runner,
    UrgentMachine,
    busy,
    levels_with,
    worker,
)

pytest_plugins = ["tests.axe_chop_runner_fixtures"]

_MACHINE, _U2, _U3, _U5 = 32, 28, 24, 16


@pytest.fixture
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("SASE_HOME", str(tmp_path / ".sase"))
    return tmp_path / ".sase"


@pytest.fixture(autouse=True)
def urgent(home: Path, monkeypatch: pytest.MonkeyPatch) -> UrgentMachine:
    return UrgentMachine(monkeypatch)


@pytest.fixture(autouse=True)
def _limit() -> Iterator[None]:
    with machine(LIMIT):
        yield


def _shape_spawn_env(
    ambient: Mapping[str, str],
    extra_env: dict[str, str],
) -> dict[str, str]:
    """Shape the child runner env the same way ``spawn_agent_subprocess`` does."""
    prepared = AgentLaunchPreparedWire(
        schema_version=1,
        argv=["python", "runner.py"],
        cwd="/workspace",
        env_delta={},
        output_path="/tmp/out.txt",
        prompt_file="/tmp/prompt.txt",
        safe_name="agent",
    )
    return runner_process_env(
        ambient,
        prepared,
        workspace_dir="/workspace",
        workspace_num=1,
        timestamp="261229_120100",
        extra_env=extra_env,
        chop_launch_env=extract_chop_launch_env(extra_env),
        linked_repos=LinkedRepoResolution(()),
    )


def _launch_toobig_proposal(
    prompt: str,
    *,
    typed: bool = False,
    tmp_path: Path | None = None,
    monkeypatch: pytest.MonkeyPatch | None = None,
) -> tuple[str, dict[str, str]]:
    """Run a toobig_split proposal through ``launch_chop_proposals``."""
    raw_prompt = f"%if::\n```bash\nexit 0\n```\n{prompt}" if typed else prompt
    prepared = prepare_chop_proposals(
        "toobig_split",
        {
            "proposed_launches": [
                {
                    "id": "split-big",
                    "prompt": raw_prompt,
                    "workspace": "git:sase",
                    "agent_name": "big",
                    **({"clan": "toobig-x"} if typed else {}),
                }
            ]
        },
    )
    captured: list[tuple[str, dict[str, str]]] = []

    def _capture_one(
        launched_prompt: str,
        *,
        extra_env: dict[str, str],
        **_kwargs: object,
    ) -> SimpleNamespace:
        captured.append((launched_prompt, dict(extra_env)))
        return SimpleNamespace(pid=701, agent_name="big", timestamp="261229_120100")

    def _capture_many(
        launched_prompt: str,
        *,
        extra_env: dict[str, str],
        **_kwargs: object,
    ) -> list[SimpleNamespace]:
        captured.append((launched_prompt, dict(extra_env)))
        return [
            SimpleNamespace(
                pid=701,
                agent_name="toobig-x.big",
                workspace_num=1,
                workspace_dir="/workspace",
                project_name="sase",
                workflow_name="ace(run)-261229_120100",
                cl_name="sase",
                timestamp="261229_120100",
                artifacts_dir="/artifacts",
            )
        ]

    if typed:
        assert tmp_path is not None and monkeypatch is not None
        repo = tmp_path / "repo"
        repo.mkdir(exist_ok=True)
        monkeypatch.setattr(
            "sase.agent.launch_cwd_common.resolve_known_project_vcs_launch_ref",
            lambda _prompt: known_project_resolver(repo),
        )
        patch_condition_workspace_lease(monkeypatch, repo)
        with patch("sase.notifications.senders.notify_workflow_complete"):
            launch_chop_proposals(
                lumberjack_name="run_every",
                chop_name="toobig_split",
                run_id="run-toobig-typed",
                proposals=prepared,
                launch_agent_from_cwd_fn=None,
                launch_agents_from_cwd_fn=_capture_many,
            )
    else:
        launch_chop_proposals(
            lumberjack_name="run_every",
            chop_name="toobig_split",
            run_id="run-toobig",
            proposals=prepared,
            launch_agent_from_cwd_fn=_capture_one,
        )

    assert len(captured) == 1
    return captured[0]


def _boot_with_env(
    home: Path,
    monkeypatch: pytest.MonkeyPatch,
    prompt: str,
    spawn_env: Mapping[str, str],
    *,
    timestamp: str = CODER,
    seed_bootstrap: bool = True,
) -> Path:
    """Boot a turn with *spawn_env* in ``os.environ``, matching real runner boot."""
    with monkeypatch.context() as env_ctx:
        for key in list(spawn_env):
            if key.startswith(("SASE_CHOP_", "SASE_JOB_")):
                env_ctx.setenv(key, spawn_env[key])
        for key in (
            "SASE_CHOP_LUMBERJACK",
            "SASE_CHOP_NAME",
            "SASE_CHOP_RUN_ID",
            "SASE_JOB_ROUTINE",
            "SASE_JOB_NAME",
            "SASE_JOB_RUN_ID",
        ):
            if key not in spawn_env:
                env_ctx.delenv(key, raising=False)
        if seed_bootstrap:
            path = turn_dir(home, timestamp)
            path.mkdir(parents=True, exist_ok=True)
            write_bootstrap_agent_meta(
                str(path), output_path="/tmp/out.txt", refreshed=False
            )
        return boot_turn(home, timestamp, prompt=prompt)


# -- Release-blocking test 1: toobig_split agent (with & without role) + coder -


@pytest.mark.parametrize(
    ("proposal_prompt", "expected_role", "typed"),
    [
        ("Split big.py.", "default", False),
        (with_worker_role("Split big.py."), "worker", False),
        ("%role:planner\nSplit big.py.", "planner", False),
        ("Split big.py.", "default", True),
        (with_worker_role("Split big.py."), "worker", True),
    ],
    ids=[
        "no-role",
        "worker-role",
        "planner-role",
        "typed-no-role",
        "typed-worker-role",
    ],
)
def test_toobig_split_agent_and_its_later_coder_are_u5(
    home: Path,
    temp_state_dir: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    proposal_prompt: str,
    expected_role: str,
    typed: bool,
) -> None:
    if typed:
        pytest.importorskip("sase_core_rs")
    launched_prompt, extra_env = _launch_toobig_proposal(
        proposal_prompt,
        typed=typed,
        tmp_path=tmp_path,
        monkeypatch=monkeypatch,
    )
    spawn_env = _shape_spawn_env({}, extra_env)
    busy(home, 48)

    turn_path = _boot_with_env(home, monkeypatch, launched_prompt, spawn_env)
    turn = Runner(turn_path)
    assert turn.meta["agent_role"] == expected_role
    assert read_urgency_level(turn.meta) == {
        "urgency_level": 5,
        "urgency_source": "job",
    }
    assert not turn.poll()
    assert turn.admission_limit() == _U5
    assert turn.marker()["wait_priority"] == 30

    # Switching to Sleeping raises U5 from 16 to 24.
    set_urgency_profile("sleeping", source="test")
    assert turn.admission_limit() == 24
    set_urgency_profile("active", source="test")

    # Its later coder (in-process) keeps U5 and the job source.
    coder_dir = create_followup_artifacts(
        "proj",
        read_turn(turn_path),
        "--code",
        turn_path.name,
        agent_name_override="big--code",
        workflow_name="big",
        prev_artifacts_dir=str(turn_path),
        prompt_urgency=prompt_urgency("Implement the split."),
    )
    coder = Runner(Path(coder_dir))
    assert coder.meta["agent_role"] == "worker"
    assert read_urgency_level(coder.meta) == {
        "urgency_level": 5,
        "urgency_source": "job",
    }
    if expected_role != "worker":
        # Weight grew (1 -> 4), so the in-process coder re-enters the queue at U5.
        assert not coder.poll()
        assert coder.admission_limit() == _U5
        assert coder.marker()["wait_priority"] == 30
    finish(Path(coder_dir))

    # A session-attached coder in a separate process also keeps U5 and queues at U5.
    attached_path = boot_turn(
        home,
        "20261229120500",
        prompt="Implement the split.",
        plan=attach_plan(turn_path, role="code"),
    )
    attached = Runner(attached_path)
    assert attached.meta["agent_role"] == "worker"
    assert read_urgency_level(attached.meta) == {
        "urgency_level": 5,
        "urgency_source": "job",
    }
    assert not attached.poll()
    assert attached.admission_limit() == _U5
    assert attached.marker()["wait_priority"] == 30


def test_a_level_in_the_proposals_own_prompt_wins_and_keeps_job_source(
    home: Path,
    temp_state_dir: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    launched_prompt, extra_env = _launch_toobig_proposal(
        "%u:2\n%role:planner\nUrgent split."
    )
    spawn_env = _shape_spawn_env({}, extra_env)
    busy(home, 48)

    turn = Runner(_boot_with_env(home, monkeypatch, launched_prompt, spawn_env))
    assert read_urgency_level(turn.meta) == {
        "urgency_level": 2,
        "urgency_source": "job",
    }
    assert not turn.poll()
    assert turn.admission_limit() == _U2
    assert turn.marker()["wait_priority"] == 8


def test_job_proposal_without_urgency_or_with_broken_config_runs_normally(
    home: Path,
    temp_state_dir: Path,
    urgent: UrgentMachine,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    for block in (None, levels_with(job_level=None), levels_with(default_level=9)):
        urgent.write(block)
        launched_prompt, extra_env = _launch_toobig_proposal("Split big.py.")
        spawn_env = _shape_spawn_env({}, extra_env)
        turn_path = _boot_with_env(
            home,
            monkeypatch,
            launched_prompt,
            spawn_env,
            timestamp=f"2026122912010{0 if block is None else 1}",
        )
        assert read_urgency_level(read_turn(turn_path)) == {}


def test_reexec_preserves_edited_level_instead_of_reapplying_job_level(
    home: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    chop_env = build_chop_launch_env(
        lumberjack_name="run_every",
        chop_name="toobig_split",
        prompt="Split big.py.",
        run_id="run-reexec",
    )
    spawn_env = _shape_spawn_env({}, chop_env)
    turn_path = _boot_with_env(home, monkeypatch, "Split big.py.", spawn_env)
    assert read_urgency_level(read_turn(turn_path)) == {
        "urgency_level": 5,
        "urgency_source": "job",
    }

    # Simulate a wait-editor change to U2 (typed) before a runner refresh.
    edited = read_turn(turn_path)
    edited["urgency_level"] = 2
    edited["urgency_source"] = "typed"
    import json

    (turn_path / "agent_meta.json").write_text(json.dumps(edited), encoding="utf-8")
    reexec_path = _boot_with_env(
        home,
        monkeypatch,
        "Split big.py.",
        spawn_env,
        seed_bootstrap=False,
    )
    assert read_urgency_level(read_turn(reexec_path)) == {
        "urgency_level": 2,
        "urgency_source": "typed",
    }


# -- Release-blocking test 2: Bob task dispatched by a job is U3, not U5 -------


def test_bob_task_dispatched_by_a_job_runs_worker_at_u3_not_u5(
    home: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # bob_dispatch runs inside script_job_env, which exports SASE_CHOP_* / SASE_JOB_*.
    bob_job_env = script_job_env(
        "bob_dispatch",
        ChopConfig(name="dispatch_tick", description=""),
        run_id="run-bob-tick",
        result_path=tmp_path / "result.json",
        source="scheduled",
        dry_run=False,
        verbose=False,
    )
    assert bob_job_env["SASE_CHOP_NAME"] == "dispatch_tick"
    assert bob_job_env["SASE_JOB_NAME"] == "dispatch_tick"

    # Bob launches agents via `sase bead work` / `sase run` without chop proposal env.
    bob_agent_env = _shape_spawn_env(bob_job_env, {})
    assert not any(key.startswith(("SASE_CHOP_", "SASE_JOB_")) for key in bob_agent_env)

    busy(home, 48)
    with monkeypatch.context() as env_ctx:
        for key in (
            "SASE_CHOP_LUMBERJACK",
            "SASE_CHOP_NAME",
            "SASE_CHOP_RUN_ID",
            "SASE_JOB_ROUTINE",
            "SASE_JOB_NAME",
            "SASE_JOB_RUN_ID",
        ):
            env_ctx.delenv(key, raising=False)
        bob_worker = Runner(
            worker(home, "Implement the Bob task.", timestamp="20261229120101")
        )
        bob_planner = Runner(
            boot_turn(
                home,
                "20261229120102",
                prompt="%role:planner\nPlan the Bob task.",
            )
        )
        bob_plain = Runner(boot_turn(home, "20261229120103", prompt="Quick Bob note."))

    assert read_urgency_level(bob_worker.meta) == {}
    assert not bob_worker.poll()
    assert bob_worker.admission_limit() == _U3
    assert bob_worker.marker()["wait_priority"] == 10

    assert read_urgency_level(bob_planner.meta) == {}
    assert not bob_planner.poll()
    assert bob_planner.admission_limit() == _MACHINE

    assert read_urgency_level(bob_plain.meta) == {}
    assert not bob_plain.poll()
    assert bob_plain.admission_limit() == _MACHINE


# -- Standing runs that you review (`_recipe` in axe/standing_reviewed.py) ----


def _single_proposal(
    prompt: str, *, model: str | None = "opus", effort: str | None = "high"
) -> list[Any]:
    return prepare_chop_proposals(
        "files",
        {
            "proposed_launches": [
                {
                    "prompt": prompt,
                    "workspace": "git:sase",
                    **({"model": model} if model else {}),
                    **({"effort": effort} if effort else {}),
                }
            ]
        },
    )


def test_reviewed_standing_recipe_adds_job_level_unless_prompt_has_one(
    home: Path,
) -> None:
    recipe = _recipe(_single_proposal(with_worker_role("Split large.py.")))
    assert recipe == "%model:opus\n%effort:high\n%u:5\n%role:worker\nSplit large.py."

    # When that reviewed Bob task runs later, its worker gets U5.
    busy(home, 48)
    turn = Runner(boot_turn(home, CODER, prompt=recipe))
    assert read_urgency_level(turn.meta) == {
        "urgency_level": 5,
        "urgency_source": "typed",
    }
    assert not turn.poll()
    assert turn.admission_limit() == _U5
    assert turn.marker()["wait_priority"] == 30


@pytest.mark.parametrize(
    "prompt",
    [
        "%u:2\nSplit large.py.",
        "%u(2)\nSplit large.py.",
        "%urgency:2\nSplit large.py.",
        "%urgency(0)\nSplit large.py.",
    ],
)
def test_reviewed_standing_recipe_keeps_existing_prompt_level(prompt: str) -> None:
    recipe = _recipe(_single_proposal(prompt, model=None, effort=None))
    assert recipe == prompt
    assert "%u:5" not in recipe


@pytest.mark.parametrize(
    "prompt",
    [
        "Explain `%u:2` in docs.",
        "```\n%u:2\n```\nSplit large.py.",
        "%macros_enabled:false\n%u:2\n%macros_enabled:true\nSplit large.py.",
    ],
)
def test_reviewed_standing_recipe_ignores_non_directive_mentions(prompt: str) -> None:
    assert not has_urgency_directive(prompt)
    recipe = _recipe(_single_proposal(prompt, model=None, effort=None))
    assert recipe == f"%u:5\n{prompt}"


def test_reviewed_standing_recipe_handles_zero_missing_and_broken_job_level(
    urgent: UrgentMachine,
) -> None:
    urgent.write(levels_with(job_level=0))
    assert _recipe(_single_proposal("Split.", model=None, effort=None)) == (
        "%u:0\nSplit."
    )

    for block in (None, levels_with(job_level=None), levels_with(default_level=9)):
        urgent.write(block)
        assert configured_job_level() is None
        assert job_urgency_level() == {}
        assert _recipe(_single_proposal("Split.", model=None, effort=None)) == "Split."
