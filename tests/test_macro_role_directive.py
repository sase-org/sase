"""``%role`` from the prompt through the launch check to the turn's metadata."""

from __future__ import annotations

from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest

from sase.agent.launch_executor import LaunchExecutionContext, execute_launch_plan
from sase.axe.queue_weight_stamp import choose_turn_role
from sase.core.agent_launch_facade import plan_fake_fanout, plan_typed_launch_units
from sase.core.agent_launch_wire import (
    AgentUnitWire,
    agent_launch_wire_to_json_dict,
    launch_plan_from_dict,
)
from sase.macro._exceptions import DirectiveError
from sase.macro.directives import extract_prompt_directives
from sase.macro.processor import process_macro_references
from sase.macro.role_directive import require_project_role
from tests._queue_role_weight_helpers import (
    PHASE,
    attach_plan,
    boot_turn,
    direct_phase_request,
    planner,
    read_turn,
    role_weights,
)

ROOT = "20261229120000"
NEXT = "20261229120100"


@pytest.fixture(autouse=True)
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    path = tmp_path / ".sase"
    monkeypatch.setenv("SASE_HOME", str(path))
    return path


@pytest.mark.parametrize(
    "prompt",
    [
        "%role:planner do work",
        "%role(planner) do work",
        "%role:`planner` do work",
        "%role:planner %role(planner) do work",
    ],
)
def test_role_forms_and_repeats(prompt: str) -> None:
    cleaned, directives = extract_prompt_directives(prompt)
    assert directives.agent_role == "planner"
    assert cleaned.strip() == "do work"


@pytest.mark.parametrize(
    "prompt",
    [
        "%role do",
        "%role+ do",
        "%role() do",
        "%role(planner do",
        "%role:Planner do",
        "%role:2nd do",
        "%role(a, b) do",
        "%role:a,b do",
        "%role(name=planner) do",
    ],
)
def test_malformed_roles_are_refused(prompt: str) -> None:
    with pytest.raises(DirectiveError, match="takes one role name"):
        extract_prompt_directives(prompt)


def test_two_different_roles_stop_the_launch() -> None:
    with pytest.raises(DirectiveError, match="%role:planner and %role:worker disagree"):
        extract_prompt_directives("%role:planner\n%role:worker\ndo work")


def test_role_is_refused_on_a_proc() -> None:
    with pytest.raises(DirectiveError, match="stand-alone %proc"):
        extract_prompt_directives('%role:worker %proc("echo hi")')
    with pytest.raises(ValueError, match="%role is not valid on %proc"):
        plan_typed_launch_units('%role:worker\n%proc("echo hi")', launch_kind="auto")


def test_role_inside_a_fence_is_text() -> None:
    prompt = "```\n%role:nope\n```"
    cleaned, directives = extract_prompt_directives(prompt)
    assert (cleaned, directives.agent_role) == (prompt, None)


def test_typed_units_carry_the_role() -> None:
    plan = plan_typed_launch_units("%role:planner\nDo work", launch_kind="auto")
    unit = launch_plan_from_dict(agent_launch_wire_to_json_dict(plan)).units[0].payload
    assert isinstance(unit, AgentUnitWire)
    assert (unit.agent_role, unit.prompt) == ("planner", "Do work")


def test_the_plan_macro_names_the_planner() -> None:
    for prompt in ("#plan", "%role:planner\nSplit this. #plan"):
        expanded = process_macro_references(prompt)
        cleaned, directives = extract_prompt_directives(expanded)
        assert directives.agent_role == "planner"
        assert "Think this through" in cleaned


def _launch(prompt: str, project: str) -> list[Any]:
    spawned: list[Any] = []

    def spawn(request: Any) -> Any:
        spawned.append(request)
        raise RuntimeError("spawned")

    with pytest.raises((DirectiveError, RuntimeError)) as caught:
        execute_launch_plan(
            plan_fake_fanout("single", [prompt]),
            LaunchExecutionContext(
                cl_name=project,
                project_file=f"/{project}.sase",
                project_name=project,
                update_target="",
                history_sort_key="",
                workspace_num=7,
                workspace_dir="/workspace/7",
                use_preallocated_workspace=True,
            ),
            spawn=spawn,
            base_timestamp="ts",
        )
    return [*spawned, caught.value]


def test_an_unknown_role_stops_the_launch_and_lists_the_projects_own() -> None:
    roles = {"mine": {"reviewer": {"weight": 2}}, "other": {}}
    with patch(
        "sase.core.runner_slots._queue_weight._role_config",
        side_effect=lambda project: roles.get(project, {}),
    ):
        assert len(_launch("%role:reviewer do", "mine")) == 2
        [error] = _launch("%role:reviewer do", "other")
        assert isinstance(error, DirectiveError)
        assert "%role:reviewer is not a role of other" in str(error)
        assert "default, planner, researcher, worker" in str(error)
        # Text that only shows the directive launches as before.
        assert len(_launch("Explain `%role:reviewer`", "other")) == 2
        require_project_role(None, "other")


@pytest.mark.parametrize(
    ("host", "prompt", "expected"),
    [
        ("worker", "planner", "worker"),
        ("worker", None, "worker"),
        (None, "planner", "planner"),
        (None, None, None),
        # Neither of these was the host's choice, so an edited prompt replaces it.
        ("default", "planner", "planner"),
        ("planner", "researcher", "researcher"),
        ("planner", None, "planner"),
    ],
)
def test_who_names_the_role(
    host: str | None, prompt: str | None, expected: str | None
) -> None:
    assert choose_turn_role(host, prompt) == expected


def test_a_job_launched_for_a_heavy_project_weighs_4(home: Path) -> None:
    from sase.chops.sdk import with_worker_role

    with role_weights({"worker": 4.0}):
        turn = boot_turn(home, ROOT, prompt=with_worker_role("Refresh the docs"))
    meta = read_turn(turn)
    assert (meta["agent_role"], meta["queue_weight"]) == ("worker", 4.0)


def test_a_direct_phase_stays_a_worker_and_a_planning_one_plans(home: Path) -> None:
    prompt = "%role:planner\nDo work"
    with role_weights({"worker": 4.0}):
        direct = boot_turn(
            home,
            ROOT,
            prompt=prompt,
            epic_work=PHASE,
            commit_request=direct_phase_request(),
        )
        plans = boot_turn(home, NEXT, prompt=prompt, epic_work=PHASE)
    assert read_turn(direct)["agent_role"] == "worker"
    assert read_turn(plans)["agent_role"] == "planner"
    assert read_turn(plans)["queue_weight"] == 1.0


def test_a_turn_attached_by_hand_can_take_a_lighter_role(home: Path) -> None:
    root = planner(home, agent_role="worker", queue_weight=4.0)
    with role_weights({"worker": 4.0}):
        turn = boot_turn(
            home,
            NEXT,
            prompt="%role:planner\nPlan the rest",
            plan=attach_plan(root, role="more", host_composed=False),
        )
    meta = read_turn(turn)
    assert (meta["agent_role"], meta["queue_weight"]) == ("planner", 1.0)
    # Its own claim, so the live session's heavier one is not a conflict.
    assert meta["runner_claim_owner_key"] == NEXT


def test_an_inprocess_successor_can_name_its_role(home: Path) -> None:
    from sase.axe.run_agent_helpers import create_followup_artifacts
    from sase.axe.run_agent_successor_admission import prompt_role

    root = planner(home, agent_role="planner")
    with role_weights({"worker": 4.0}):
        role = prompt_role("%role:worker\nBuild it", "proj")
        turn = create_followup_artifacts(
            "proj",
            read_turn(root),
            "--next",
            root.name,
            prev_artifacts_dir=str(root),
            prompt_role=role,
        )
        with pytest.raises(DirectiveError, match="not a role of proj"):
            prompt_role("%role:nope\nBuild it", "proj")
    assert read_turn(turn)["agent_role"] == "worker"
    assert read_turn(turn)["queue_weight"] == 4.0
