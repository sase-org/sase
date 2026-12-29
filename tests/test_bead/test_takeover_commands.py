"""The commands that a refused takeover names do what it says they do."""

from __future__ import annotations

import re
import shlex
from collections.abc import Iterator
from pathlib import Path
from unittest.mock import patch

import pytest

from sase.agent.bead_takeover import (
    SASE_AGENT_BEAD_TAKEOVER_ENV,
    BeadTakeoverRefusedError,
    refuse_or_stamp_takeover,
)
from sase.agent.launch_executor import (
    LaunchExecutionContext,
    LaunchSpawnRequest,
    execute_launch_plan,
)
from sase.agent.launch_types import AgentLaunchResult
from sase.bead import cli as bead_cli
from sase.bead.model import Issue, Status
from sase.bead.project import BeadProject
from sase.core.agent_launch_facade import plan_fake_fanout
from sase.main.parser import create_parser
from sase.scripts._agent_chat_from_name_sources import _resolve_agent_fork_source
from tests._bead_cancel_helpers import PROJECT, CancelWorld, cancel_store
from tests._bead_stop_helpers import index_turns
from tests._bead_takeover_helpers import failed_close
from tests._launch_admission_helpers import agent_result

HOLDER = "earlier_agent"


@pytest.fixture(name="world")
def command_world(
    project_dir: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> Iterator[CancelWorld]:
    monkeypatch.chdir(project_dir)
    with BeadProject(project_dir) as store:
        yield cancel_store(store, tmp_path, monkeypatch)


def _launch(bead_id: str) -> dict[str, str]:
    return refuse_or_stamp_takeover(PROJECT, f"%id(newcomer, bead={bead_id}) Go", {})


def _commands(bead_id: str) -> list[list[str]]:
    """Return the ``sase`` commands of the refusal, split like a shell would."""
    with pytest.raises(BeadTakeoverRefusedError) as refused:
        _launch(bead_id)
    return [
        shlex.split(found)
        for found in re.findall(r": (sase .+)$", str(refused.value), re.MULTILINE)
    ]


def _run_bead_command(command: list[str]) -> None:
    program, *argv = command
    assert program == "sase"
    args = create_parser().parse_args(argv)
    {"open": bead_cli.handle_bead_open, "update": bead_cli.handle_bead_update}[
        args.bead_subcommand
    ](args)


def _show(project_dir: Path, bead_id: str) -> Issue:
    with BeadProject(project_dir) as project:
        return project.show(bead_id)


def test_giving_up_an_unfinished_close_frees_the_bead(
    world: CancelWorld, project_dir: Path
) -> None:
    bead = failed_close(world, HOLDER)
    _recover, give_up = _commands(bead)

    _run_bead_command(give_up)

    issue = _show(project_dir, bead)
    assert (issue.assignee, issue.completion_failure) == ("", None)
    assert _launch(bead) == {}


def test_recovering_an_unfinished_close_continues_in_its_session(
    world: CancelWorld,
) -> None:
    bead = failed_close(world, HOLDER)
    recover, _give_up = _commands(bead)
    args = create_parser().parse_args(recover[1:])
    assert args.command == "run"
    [prompt] = recover[2:]
    [fork] = re.findall(r"#fork:(\S+)", prompt)
    assert _resolve_agent_fork_source(fork) is not None
    spawned: list[LaunchSpawnRequest] = []

    def spawn(request: LaunchSpawnRequest) -> AgentLaunchResult:
        spawned.append(request)
        return agent_result(Path("/tmp"))

    with (
        patch("sase.running_field.claim_next_axe_workspace", return_value=10),
        patch(
            "sase.running_field.get_workspace_directory_for_num",
            return_value=("/workspace/10", None),
        ),
    ):
        execute_launch_plan(
            plan_fake_fanout("single", [prompt]),
            LaunchExecutionContext(
                cl_name="change", project_file="/project.sase", project_name=PROJECT
            ),
            spawn=spawn,
        )

    [request] = spawned
    env = request.extra_env
    assert env is not None
    assert f'"parent_base": "{HOLDER}"' in env["SASE_AGENT_SESSION_ATTACH"].replace(
        '":"', '": "'
    )
    # It is the session's own bead, so there is nothing to take over.
    assert SASE_AGENT_BEAD_TAKEOVER_ENV not in env


def test_releasing_a_bead_of_an_unknown_agent_frees_it(
    world: CancelWorld, project_dir: Path
) -> None:
    index_turns()
    bead = world.task()
    world.store.update(bead, status="in_progress", assignee="somebody")
    *_look, release = _commands(bead)

    _run_bead_command(release)

    assert _show(project_dir, bead).status is Status.OPEN
    assert _launch(bead) == {}
