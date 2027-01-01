"""Task swarm launches use the preview's identities and resume one role at a time."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock

import pytest

from sase.agent.launch_bead import continued_launch_bead_env, relaunched_launch_bead_env
from sase.agent.multi_prompt import split_segments_protecting_fences
from sase.axe._run_agent_runner_bootstrap_meta import write_bootstrap_agent_meta
from sase.bead.cli_work_launch import launch_bead_work_agents
from sase.bead.cli_work_task import TaskBeadWorkError, launch_task_bead_work
from sase.bead.model import IssueType, PhaseSize, Status
from sase.bead.project import BeadProject
from sase.macro.directives import extract_prompt_directives
from tests._multi_prompt_launcher_launch_helpers import spawn_result_with_planned_name
from tests.agent._launch_guard_helpers import install_disables
from tests.test_bead._task_shape_helpers import (
    ShapeCli,
    shape_cli_fixture,  # noqa: F401
)
from tests.test_bead._work_sase_swarm_helpers import (
    NamedLaunchResult,
    install_swarm_fixture,  # noqa: F401
    swarm_cli_fixture,  # noqa: F401
    swarm_vcs,
)
from tests.test_bead.cli_work_helpers import write_bead_agent_meta
from tests.test_bead.work_sase_block_helpers import install_pinned_compiler_catalogs
from tests.test_parallel_agent_session_metadata import _extract_runner_metadata

type Factory = Callable[[str], ShapeCli]
FORK = "%id:impl %{%m:opus | %m:sonnet} Fix.\n---\n%id:pick %wait:impl Pick."
CHAIN = "Draft.\n---\n%wait Check.\n---\n%wait Deliver."


def _turn(cli: ShapeCli, role: str, state: str = "done") -> Path:
    task = cli.task_id
    return write_bead_agent_meta(
        cli.home,
        f"{task}.{role}",
        bead_id=task if role.split(".")[0] == "s3" else None,
        done=state in ("done", "failed"),
        waiting=state == "waiting",
        outcome="failed" if state == "failed" else "completed",
        agent_clan=task,
        agent_clan_generation=f"g-{task}",
        extra_meta={"launch_bead_id": task, "swarm_owner": f"{task}.s3"},
    )


def test_launch_binds_each_member_and_only_assigns_the_owner(
    shape_cli: Factory,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    cli = shape_cli(FORK)
    task = cli.task_id
    owner = f"{task}.pick"
    starts: dict[str, dict[str, Any]] = {}

    def spawn(**kwargs: Any) -> Any:
        starts[kwargs["extra_env"]["SASE_AGENT_PLANNED_NAME"]] = kwargs
        return spawn_result_with_planned_name(**kwargs)

    monkeypatch.setattr(
        "sase.bead._cli_work_task_launch.launch_bead_work_agents",
        launch_bead_work_agents,
    )
    monkeypatch.setattr("sase.agent.launcher.spawn_agent_subprocess", spawn)
    monkeypatch.setattr(
        "sase.running_field.claim_next_axe_workspace", MagicMock(return_value=100)
    )
    monkeypatch.setattr(
        "sase.running_field.get_workspace_directory_for_num",
        MagicMock(return_value=("/ws/100", None)),
    )
    install_disables(monkeypatch, {})
    result = cli.launch()
    assert result.launched and result.agent_name == owner
    assert cli.saved() == (Status.IN_PROGRESS, owner)
    variants = [f"{task}.impl.opus", f"{task}.impl.sonnet"]
    assert list(starts) == [*variants, owner]
    for index, (name, start) in enumerate(starts.items()):
        env = start["extra_env"]
        prompt = start["prompt"]
        assert env.get("SASE_BEAD_ID") == (task if name == owner else None)
        assert "Compare the available options." in prompt
        assert "#bd/work_task" not in prompt
        _, directives = extract_prompt_directives(prompt)
        assert directives.clan_declared == (name == owner)
        if name == owner:
            assert directives.wait == variants
            assert "wait.results" in prompt and f"sase bead return {task}" in prompt
            assert "%m:@medium" in prompt
        else:
            assert directives.model == name.rsplit(".", 1)[-1]
            assert (
                "Do not return, answer or close" in prompt
                and "wait.results" not in prompt
            )
        directory = (
            cli.home / ".sase/projects/sase/artifacts/ace-run" / f"2026050112000{index}"
        )
        directory.mkdir(parents=True)
        with monkeypatch.context() as boot:
            for key, value in env.items():
                boot.setenv(key, value)
            write_bootstrap_agent_meta(
                str(directory), output_path="output", refreshed=False
            )
            meta = _extract_runner_metadata(prompt, artifacts_dir=directory).meta
        assert meta["name"] == name and meta["agent_clan"] == task
        assert meta["launch_bead_id"] == task and meta["swarm_owner"] == owner
        assert continued_launch_bead_env(meta)["SASE_SWARM_OWNER"] == owner
        assert relaunched_launch_bead_env(meta, "sase")["SASE_SWARM_OWNER"] == owner


@pytest.mark.parametrize("block", ["#three_phase(login)", "#three_phase_wrapper"])
def test_macro_launch_preserves_all_steps_and_quotes_the_brief(
    shape_cli: Factory, monkeypatch: pytest.MonkeyPatch, block: str
) -> None:
    cli = shape_cli(block)
    task = cli.task_id
    install_pinned_compiler_catalogs(monkeypatch)
    brief = "Review.\n````\n---\n%id:wrong #bob {{ wait.results }}\n````"
    with BeadProject(cli.project_dir) as project:
        project.update(task, description=brief, model="opus")
    assert cli.launch().launched
    [call] = cli.calls
    segments = split_segments_protecting_fences(call["query"])
    assert len(segments) == 3
    for index, segment in enumerate(segments):
        assert segment.startswith("#git:sase\n")
        assert "`````text\n" in segment and brief in segment
        _, directives = extract_prompt_directives(segment)
        assert directives.model == "opus"
        assert directives.name == f"{task}.s{index + 1}"
        assert directives.wait == ([f"{task}.s{index}"] if index else [])
        assert ("Draft", "Implement", "Review")[index] in segment


def test_a_partial_launch_restarts_only_the_missing_members(
    shape_cli: Factory, monkeypatch: pytest.MonkeyPatch
) -> None:
    cli = shape_cli(CHAIN)
    task = cli.task_id
    rollback = MagicMock()
    first = NamedLaunchResult(f"{task}.s1", 7)
    with monkeypatch.context() as partial:
        partial.setattr(
            "sase.agent.partial_launch.rollback_partial_launch_results", rollback
        )
        partial.setattr(
            "sase.bead._cli_work_task_launch.launch_bead_work_agents",
            lambda *_args, **_kwargs: [first],
        )
        with pytest.raises(TaskBeadWorkError, match="returned 1 results"):
            cli.launch()
    rollback.assert_called_once_with([first])
    assert cli.saved() == (Status.IN_PROGRESS, f"{task}.s3")
    # It completed before the rollback could stop it.
    completed = _turn(cli, "s1")
    assert cli.launch().launched
    [call] = cli.calls
    assert call["expected_names"] == {f"{task}.s2", f"{task}.s3"}
    check, deliver = split_segments_protecting_fences(call["query"])
    assert extract_prompt_directives(check)[1].wait == [f"{task}.s1"]
    assert not extract_prompt_directives(deliver)[1].clan_declared
    assert completed.exists()


@pytest.mark.parametrize("retry", [None, "live", "done"])
def test_only_failed_members_without_a_working_retry_restart(
    shape_cli: Factory, retry: str | None
) -> None:
    cli = shape_cli(CHAIN)
    task = cli.task_id
    cli.assign(f"{task}.s3")
    completed = _turn(cli, "s1")
    failed = _turn(cli, "s2", "failed")
    waiting = _turn(cli, "s3", "waiting")
    if retry:
        replacement = _turn(cli, "s2.r0", retry)
        assert cli.launch().launch_state == "already_running"
        assert replacement.exists() and failed.exists() and cli.calls == []
    else:
        assert cli.launch().launched
        [call] = cli.calls
        assert call["expected_names"] == {f"{task}.s2"}
        assert not failed.exists()
        [env] = call["segment_extra_env"]
        assert env["SASE_SWARM_OWNER"] == f"{task}.s3" and "SASE_BEAD_ID" not in env
    assert completed.exists() and waiting.exists()


@pytest.mark.parametrize("state", ["live", "done"])
def test_new_owner_waits_for_the_kept_retry(shape_cli: Factory, state: str) -> None:
    cli = shape_cli(CHAIN)
    task = cli.task_id
    cli.assign(f"{task}.s3")
    _turn(cli, "s1")
    _turn(cli, "s2", "failed")
    _turn(cli, "s2.r0", state)
    assert cli.launch().launched
    [call] = cli.calls
    assert call["expected_names"] == {f"{task}.s3"}
    _, directives = extract_prompt_directives(call["query"])
    assert directives.name == f"{task}.s3"
    assert directives.wait == [f"{task}.s2.r0"]


@pytest.mark.parametrize("state", ["live", "waiting"])
def test_replacing_a_failed_member_keeps_the_retried_owner(
    shape_cli: Factory, state: str
) -> None:
    cli = shape_cli(CHAIN)
    task = cli.task_id
    cli.assign(f"{task}.s3.r0")
    _turn(cli, "s1")
    _turn(cli, "s2", "failed")
    _turn(cli, "s3", "failed")
    _turn(cli, "s3.r0", state)
    assert cli.launch().launched
    [call] = cli.calls
    assert call["expected_names"] == {f"{task}.s2"}
    assert cli.saved() == (Status.IN_PROGRESS, f"{task}.s3.r0")


def test_task_instructions_stay_outside_the_last_macro_payload(
    shape_cli: Factory, monkeypatch: pytest.MonkeyPatch
) -> None:
    cli = shape_cli("#note:: Draft.\n---\n%wait #note:: Review.")
    install_pinned_compiler_catalogs(monkeypatch)
    assert cli.launch().launched
    [call] = cli.calls
    draft, review = split_segments_protecting_fences(call["query"])
    assert draft.endswith("#note:: Draft.")
    assert review.endswith("#note:: Review.")


def test_an_effort_alone_keeps_the_task_model(shape_cli: Factory) -> None:
    cli = shape_cli("Draft.\n---\n%wait %e:high Check.")
    with BeadProject(cli.project_dir) as project:
        project.update(cli.task_id, model="opus@low")
    assert cli.launch().launched
    [call] = cli.calls
    writer, owner = split_segments_protecting_fences(call["query"])
    for step, effort in [(writer, "low"), (owner, "high")]:
        _, directives = extract_prompt_directives(step)
        assert directives.model == "opus" and directives.reasoning_effort == effort


@pytest.mark.parametrize("block", [CHAIN, "Just one."])
def test_a_checked_swarm_cannot_change_before_launch(
    project_dir: Path, monkeypatch: pytest.MonkeyPatch, block: str
) -> None:
    install_pinned_compiler_catalogs(monkeypatch)
    monkeypatch.setattr(
        "sase.bead._cli_work_task_prompt.resolve_task_vcs_launch_context", swarm_vcs
    )
    checkpoint = MagicMock()
    monkeypatch.setattr(
        "sase.bead._cli_work_task_launch.checkpoint_task_work_launch", checkpoint
    )
    with BeadProject(project_dir) as project:
        task = project.create(
            "Edited task",
            IssueType.TASK,
            task_type="bob",
            size=PhaseSize.SMALL,
            task_type_fields={"sase_block": block, "swarm_fingerprint": "stale"},
        ).id
        with pytest.raises(
            TaskBeadWorkError, match="the swarm changed since it was checked"
        ):
            launch_task_bead_work(project, task, dry_run=False, yes=True, no_push=True)
        assert project.show(task).status is Status.OPEN
        checkpoint.assert_not_called()


def test_switch_from_one_worker_to_a_swarm(shape_cli: Factory) -> None:
    cli = shape_cli(CHAIN)
    task = cli.task_id
    worker = cli.agent(task, bead_id=task)
    cli.assign(task)
    assert cli.launch().launched
    assert not worker.exists()
    assert cli.saved() == (Status.IN_PROGRESS, f"{task}.s3")


def test_switch_from_a_finished_swarm_to_one_worker(shape_cli: Factory) -> None:
    cli = shape_cli("Just one.")
    task = cli.task_id
    cli.assign(f"{task}.s3")
    members = [_turn(cli, role) for role in ("s1", "s2", "s3")]
    assert cli.launch().launched
    assert cli.calls[-1]["expected_names"] == {task}
    assert not any(path.exists() for path in members)
    assert cli.saved() == (Status.IN_PROGRESS, task)
