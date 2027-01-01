"""Tests for declared swarms whose planner owns the task bead."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest

from sase.agent.multi_prompt import split_segments_protecting_fences
from sase.bead.cli_work_task import TaskBeadWorkError, launch_task_bead_work
from sase.bead.model import Status
from sase.bead.project import BeadProject
from sase.bead.work_types import SASE_BEAD_ID_ENV
from sase.macro.directives import extract_prompt_directives
from sase.macro.models import Macro
from tests.test_bead._work_sase_swarm_helpers import (
    SWARM_CONTENT,
    NamedLaunchResult,
    compile_swarm,
    install_swarm_fixture,  # noqa: F401 (registers the install_swarm fixture)
    swarm_cli_fixture,  # noqa: F401 (registers the swarm_cli fixture)
    swarm_macro,
)
from tests.test_bead.cli_work_helpers import write_bead_agent_meta

# The same swarm with its bead binding and clan declaration on the planner
# whenever it plans, as the shipped research swarm renders it.
_PLANNER_OWNED_CONTENT = SWARM_CONTENT.replace(
    "%clan({{ clan }}, tribe=research, summary=[[[bold]STUDY {{ bead_id }}[/bold]]]) "
    "%id(!{{ clan }}.final, bead={{ bead_id }})",
    "{% if plan %}%id(!final, clan={{ clan }}){% else %}"
    "%clan({{ clan }}, tribe=research, summary=[[[bold]STUDY {{ bead_id }}[/bold]]]) "
    "%id(!{{ clan }}.final, bead={{ bead_id }}){% endif %}",
).replace(
    "%id(!plan, clan={{ clan }})",
    "%clan({{ clan }}, tribe=research, summary=[[[bold]STUDY {{ bead_id }}[/bold]]]) "
    "%id(!{{ clan }}.plan, bead={{ bead_id }})",
)


@dataclass
class _PlannerCli:
    project_dir: Path
    home: Path
    task_id: str
    calls: list[dict[str, Any]]

    @property
    def clan(self) -> str:
        return f"study.{self.task_id.replace('.', '_')}"

    def assign(self, assignee: str) -> None:
        with BeadProject(self.project_dir) as proj:
            proj.update(
                self.task_id, status=Status.IN_PROGRESS.value, assignee=assignee
            )

    def member(self, suffix: str, *, bound: bool = False, **fields: Any) -> None:
        """Write a member that only its clan generation ties to the bound one."""
        write_bead_agent_meta(
            self.home,
            f"{self.clan}.{suffix}",
            bead_id=self.task_id if bound else None,
            agent_clan=self.clan,
            agent_clan_generation="g-study",
            **fields,
        )

    def launch(self, *, dry_run: bool = False) -> Any:
        with BeadProject(self.project_dir) as proj:
            return launch_task_bead_work(
                proj,
                self.task_id,
                dry_run=dry_run,
                yes=True,
                yes_to_all=True,
                no_push=True,
            )

    def saved(self) -> tuple[Status, str]:
        with BeadProject(self.project_dir) as proj:
            issue = proj.show(self.task_id)
            return issue.status, issue.assignee


@pytest.fixture
def planner_cli(
    install_swarm: Callable[[Macro], None],
    swarm_cli: Callable[[str], str],
    project_dir: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> _PlannerCli:
    """A planner-owned swarm task whose launches are captured, never spawned."""
    install_swarm(swarm_macro(_PLANNER_OWNED_CONTENT))
    home = project_dir / "home"
    home.mkdir()
    monkeypatch.setattr(Path, "home", lambda: home)
    calls: list[dict[str, Any]] = []

    def _fake_launch(query: str, **kwargs: Any) -> list[Any]:
        calls.append({"query": query, **kwargs})
        return [NamedLaunchResult(name, 5) for name in sorted(kwargs["expected_names"])]

    monkeypatch.setattr(
        "sase.bead._cli_work_task_launch.launch_bead_work_agents", _fake_launch
    )
    task_id = swarm_cli("#deep_dive(plan=true, linker=true)")
    return _PlannerCli(project_dir, home, task_id, calls)


def test_planning_swarm_compiles_with_the_planner_as_bead_owner(
    install_swarm: Callable[[Macro], None],
) -> None:
    install_swarm(swarm_macro(_PLANNER_OWNED_CONTENT))
    planned = compile_swarm("#deep_dive(plan=true, linker=true)").swarm_plan
    assert planned.lead_name == f"{planned.clan}.plan"
    assert planned.former_lead_name == f"{planned.clan}.final"
    declared = [
        name
        for name, segment in zip(planned.segment_names, planned.segments, strict=True)
        if extract_prompt_directives(segment)[1].clan_declared
    ]
    assert declared == [planned.lead_name]

    unplanned = compile_swarm("#deep_dive(linker=true)").swarm_plan
    assert unplanned.lead_name == f"{unplanned.clan}.final"
    assert unplanned.former_lead_name is None


def test_cli_assigns_a_planning_swarm_to_its_planner(planner_cli: _PlannerCli) -> None:
    owner = f"{planner_cli.clan}.plan"
    result = planner_cli.launch()
    assert result.launched and result.agent_name == owner
    assert planner_cli.saved() == (Status.IN_PROGRESS, owner)

    [call] = planner_cli.calls
    names = [
        extract_prompt_directives(segment)[1].name
        for segment in split_segments_protecting_fences(call["query"])
    ]
    bound = {
        name: env[SASE_BEAD_ID_ENV]
        for name, env in zip(names, call["segment_extra_env"], strict=True)
        if SASE_BEAD_ID_ENV in env
    }
    assert bound == {owner: planner_cli.task_id}


def test_cli_retry_moves_a_finished_lead_owned_swarm_to_its_planner(
    planner_cli: _PlannerCli,
) -> None:
    """Registered siblings used to block this retry; an assignee alone did not."""
    clan = planner_cli.clan
    planner_cli.assign(f"{clan}.final")
    for suffix in ("alpha", "linker", "plan"):
        planner_cli.member(suffix, done=True, outcome="completed")
    planner_cli.member("final", bound=True, done=True, outcome="completed")

    result = planner_cli.launch()
    assert result.launched and result.agent_name == f"{clan}.plan"
    assert planner_cli.saved() == (Status.IN_PROGRESS, f"{clan}.plan")
    assert planner_cli.calls[0]["expected_names"] == {
        f"{clan}.{suffix}" for suffix in ("alpha", "final", "linker", "plan")
    }


@pytest.mark.parametrize("live", ["final", "linker", "plan"])
def test_cli_retry_never_takes_the_bead_from_a_live_former_swarm(
    planner_cli: _PlannerCli,
    capsys: pytest.CaptureFixture[str],
    live: str,
) -> None:
    clan = planner_cli.clan
    former = f"{clan}.final"
    planner_cli.assign(former)
    for suffix in ("alpha", "final", "linker", "plan"):
        planner_cli.member(suffix, bound=suffix == "final", done=suffix != live)
    kept = sorted(planner_cli.home.rglob("agent_meta.json"))

    for dry_run, state in ((True, "dry_run"), (False, "already_running")):
        result = planner_cli.launch(dry_run=dry_run)
        assert result.launch_state == state
        assert result.agent_name == former
        assert f"is running ({clan}.{live})" in capsys.readouterr().out.replace(
            "\n", " "
        )
        # The old assignment and every old artifact stay until it is safe.
        assert planner_cli.saved() == (Status.IN_PROGRESS, former)
        assert sorted(planner_cli.home.rglob("agent_meta.json")) == kept
    assert planner_cli.calls == []


@pytest.mark.parametrize("done", [True, False])
def test_cli_retry_refuses_a_member_that_only_has_the_name(
    planner_cli: _PlannerCli, done: bool
) -> None:
    clan = planner_cli.clan
    planner_cli.assign(f"{clan}.final")
    planner_cli.member("final", bound=True, done=True)
    namesake = write_bead_agent_meta(planner_cli.home, f"{clan}.alpha", done=done)

    with pytest.raises(TaskBeadWorkError, match="does not say that it was launched"):
        planner_cli.launch()
    assert (namesake / "agent_meta.json").exists()
    assert planner_cli.saved() == (Status.IN_PROGRESS, f"{clan}.final")
    assert planner_cli.calls == []


def test_cli_retry_ignores_a_live_former_researcher(planner_cli: _PlannerCli) -> None:
    clan = planner_cli.clan
    planner_cli.assign(f"{clan}.final")
    planner_cli.member("alpha", done=False)
    planner_cli.member("final", bound=True, done=True)

    assert planner_cli.launch().launched
    assert planner_cli.saved() == (Status.IN_PROGRESS, f"{clan}.plan")
    assert f"{clan}.alpha" not in planner_cli.calls[0]["expected_names"]


@pytest.mark.parametrize("foreign", ["assignee", "bead"])
def test_cli_retry_still_refuses_foreign_owners(
    planner_cli: _PlannerCli, foreign: str
) -> None:
    clan = planner_cli.clan
    assignee = "someone-else" if foreign == "assignee" else f"{clan}.final"
    planner_cli.assign(assignee)
    planner_cli.member("final", bound=True, done=True)
    if foreign == "assignee":
        planner_cli.member("alpha", done=True)
    else:
        write_bead_agent_meta(
            planner_cli.home, f"{clan}.alpha", bead_id="other-9", done=True
        )

    with pytest.raises(TaskBeadWorkError, match="does not match|not associated"):
        planner_cli.launch()
    assert planner_cli.saved() == (Status.IN_PROGRESS, assignee)
    assert planner_cli.calls == []
