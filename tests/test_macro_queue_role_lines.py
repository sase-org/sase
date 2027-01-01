"""``role=`` on ``%queue``: what the prompt parser and the launch check accept."""

from __future__ import annotations

from typing import Any
from unittest.mock import patch

import pytest

from sase.core.agent_launch_facade import plan_typed_launch_units
from sase.core.agent_launch_wire import (
    AgentUnitWire,
    agent_launch_wire_to_json_dict,
    launch_plan_from_dict,
)
from sase.core.runner_slots.queue_roles import queue_role_lines
from sase.macro._exceptions import DirectiveError
from sase.macro.directives import (
    extract_prompt_directives,
    has_runner_threshold_directive,
)
from sase.macro.role_directive import require_known_prompt_role

HALF = {"queue_capacity_multiplier": 0.5}


@pytest.mark.parametrize(
    ("prompt", "plain", "roles"),
    [
        ("%q(6, role=worker) go", None, {"worker": {"queue_capacity": 6}}),
        ("%q:10 %q(20, role=worker) go", 10, {"worker": {"queue_capacity": 20}}),
        ("%q(0.5x, p=20, role=worker) go", None, {"worker": {**HALF, "priority": 20}}),
        (
            "%queue(role=worker, capacity=1.5x) go",
            None,
            {"worker": {"queue_capacity_multiplier": 1.5}},
        ),
        (
            "%q(20, role=worker) %q(p=5, role=worker) go",
            None,
            {"worker": {"queue_capacity": 20, "priority": 5}},
        ),
        (
            "%q(w=2, role=planner) %q(1/2, role=worker) go",
            None,
            {"planner": {"weight": 2.0}, "worker": HALF},
        ),
    ],
)
def test_role_lines_stay_apart_from_the_plain_fields(
    prompt: str, plain: int | None, roles: dict[str, Any]
) -> None:
    cleaned, directives = extract_prompt_directives(prompt)
    assert cleaned.strip() == "go"
    assert directives.queue_capacity == plain
    assert directives.wait_priority is None and directives.queue_weight is None
    assert directives.queue_roles == roles
    # The lines read back as the same fields.
    again = "\n".join([*queue_role_lines(roles), "go"])
    assert extract_prompt_directives(again)[1].queue_roles == roles


@pytest.mark.parametrize(
    ("prompt", "message"),
    [
        ("%q(20, role=worker) %q(30, role=worker)", "capacity for role=worker"),
        ("%q(role=worker)", "sets nothing.*%role:worker"),
        ("%q(5, role=Worker)", "takes one role name"),
        ("%q(5, role=)", "takes one role name"),
        ('%q(5, role=worker)\n%proc("echo hi")', "a proc has no role"),
    ],
)
def test_lines_that_make_no_sense_are_refused(prompt: str, message: str) -> None:
    with pytest.raises(DirectiveError, match=message):
        extract_prompt_directives(prompt)


def test_a_typed_proc_unit_refuses_a_role_line() -> None:
    with pytest.raises(
        ValueError, match=r"%queue\(role=\.\.\.\) is not valid on %proc"
    ):
        plan_typed_launch_units(
            '%q(5, role=worker)\n%proc("echo hi")', launch_kind="auto"
        )


def test_typed_units_carry_the_lines() -> None:
    plan = plan_typed_launch_units("%q(0.5x, role=worker)\nDo work", launch_kind="auto")
    wire = agent_launch_wire_to_json_dict(plan)
    unit = launch_plan_from_dict(wire).units[0].payload
    assert isinstance(unit, AgentUnitWire)
    assert (unit.queue_roles, unit.prompt) == ({"worker": HALF}, "Do work")
    plain = agent_launch_wire_to_json_dict(
        plan_typed_launch_units("Do work", launch_kind="auto")
    )
    assert "queue_roles" not in plain["units"][0]["payload"]


def test_an_unknown_role_lists_the_projects_own() -> None:
    with patch(
        "sase.core.runner_slots._queue_weight._role_config",
        return_value={"reviewer": {"weight": 2}},
    ):
        for prompt in ("%q(5, role=reviewer) go", "%q:5 a role=wroker here", "go"):
            require_known_prompt_role(prompt, None)
        with pytest.raises(DirectiveError) as refused:
            require_known_prompt_role("%queue(20, role=wroker) go", None)
    message = str(refused.value)
    assert "%queue(role=wroker) is not a role" in message
    assert "default, planner, researcher, reviewer, worker" in message


@pytest.mark.parametrize(
    ("prompt", "budgets_this_launch"),
    [
        ("%q:6 go", True),
        ("%q(p=2, capacity=6) go", True),
        ("%q(6, role=worker) go", False),
        ("%q(role=worker, capacity=6) go", False),
        ("%q(6, role=worker) %q(5) go", True),
    ],
)
def test_a_role_line_is_not_this_launchs_budget(
    prompt: str, budgets_this_launch: bool
) -> None:
    assert has_runner_threshold_directive(prompt) is budgets_this_launch
