"""``%urgency`` from the prompt through the launch check to the turn's metadata."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from sase.axe.run_agent_helpers import create_followup_artifacts
from sase.axe.run_agent_successor_admission import prompt_urgency
from sase.core.agent_launch_facade import plan_typed_launch_units
from sase.core.agent_launch_wire import (
    AgentUnitWire,
    agent_launch_wire_to_json_dict,
    launch_plan_from_dict,
)
from sase.core.runner_slots.urgency import read_urgency_level
from sase.macro._exceptions import DirectiveError
from sase.macro.directives import extract_prompt_directives
from sase.macro.urgency_directive import require_urgency_level
from tests._queue_role_weight_helpers import attach_plan, boot_turn, planner, read_turn
from tests._urgency_helpers import CODER, LEVELS, UrgentMachine, levels_with
from tests.test_macro_role_directive import _launch

_TYPED = {"urgency_level": 2, "urgency_source": "typed"}
_JOB = {"urgency_level": 5, "urgency_source": "job"}


@pytest.fixture(autouse=True)
def home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("SASE_HOME", str(tmp_path / ".sase"))
    return tmp_path / ".sase"


@pytest.fixture(autouse=True)
def urgent(home: Path, monkeypatch: pytest.MonkeyPatch) -> UrgentMachine:
    return UrgentMachine(monkeypatch)


# -- the directive ------------------------------------------------------------


@pytest.mark.parametrize(
    "prompt",
    [
        "%u:2 do work",
        "%u(2) do work",
        "%urgency:2 do work",
        "%urgency(2) do work",
        "%u:2 %urgency:2 do work",
    ],
)
def test_forms_and_repeats(prompt: str) -> None:
    cleaned, directives = extract_prompt_directives(prompt)
    assert directives.urgency_level == 2
    assert cleaned.strip() == "do work"


@pytest.mark.parametrize(
    "prompt",
    ["%u do", "%u+ do", "%u() do", "%u:-1 do", "%u:high do", "%u:2.5 do", "%u(1, 2)"],
)
def test_malformed_levels_are_refused(prompt: str) -> None:
    with pytest.raises(DirectiveError, match="takes one whole number"):
        extract_prompt_directives(prompt)


def test_two_different_levels_stop_the_launch() -> None:
    with pytest.raises(DirectiveError, match="%u:2 and %u:3 disagree"):
        extract_prompt_directives("%u:2\n%u:3\ndo work")


def test_a_proc_has_no_level() -> None:
    with pytest.raises(DirectiveError, match="stand-alone %proc"):
        extract_prompt_directives('%u:2 %proc("echo hi")')


def test_a_level_in_a_fence_or_in_code_is_text() -> None:
    for prompt in ("```\n%u:2\n```", "Explain `%u:2`"):
        cleaned, directives = extract_prompt_directives(prompt)
        assert (cleaned, directives.urgency_level) == (prompt, None)


def test_typed_units_carry_the_level() -> None:
    plan = plan_typed_launch_units("%u:2\nDo work", launch_kind="auto")
    unit = launch_plan_from_dict(agent_launch_wire_to_json_dict(plan)).units[0].payload
    assert isinstance(unit, AgentUnitWire)
    assert (unit.urgency_level, unit.prompt) == (2, "Do work")


# -- the launch check ---------------------------------------------------------


def _refusal(prompt: str) -> str:
    [error] = _launch(prompt, "proj")
    assert isinstance(error, DirectiveError)
    return str(error)


def test_a_known_level_launches() -> None:
    assert len(_launch("%u:2 do", "proj")) == 2
    assert len(_launch("Explain `%u:9`", "proj")) == 2
    require_urgency_level(None)


def test_an_unknown_level_is_refused_with_the_levels_there_are() -> None:
    message = _refusal("%u:9 do")
    assert "%u:9 is not an urgency level of this machine" in message
    assert "%u:2 Next up." in message


def test_without_levels_the_refusal_names_the_key(urgent: UrgentMachine) -> None:
    urgent.write(None)
    message = _refusal("%u:2 do")
    assert "this machine has none" in message
    assert "`urgency.levels`" in message
    assert len(_launch("do", "proj")) == 2


def test_a_broken_block_refuses_a_typed_level_with_the_problem(
    urgent: UrgentMachine,
) -> None:
    urgent.write(levels_with(default_level=9))
    message = _refusal("%u:2 do")
    assert "default_level" in message
    assert len(_launch("do", "proj")) == 2


def test_an_unreadable_config_file_is_a_problem_too(urgent: UrgentMachine) -> None:
    urgent.write_text("urgency: [unclosed\n")
    assert "cannot be read" in _refusal("%u:2 do")


def test_another_machine_checks_its_own_levels(urgent: UrgentMachine) -> None:
    from sase.macro.urgency_directive import require_known_prompt_urgency

    urgent.write(None)
    require_known_prompt_urgency("%dispatch:apollo %u:2 do")
    with pytest.raises(DirectiveError, match="this machine has none"):
        require_known_prompt_urgency("%u:2 do")


# -- what a turn saves --------------------------------------------------------


def test_a_turn_saves_its_level_and_keeps_it_through_a_re_exec(home: Path) -> None:
    assert read_urgency_level(read_turn(boot_turn(home, CODER))) == {}
    for prompt in ("%u:2 do", "do"):
        turn = read_turn(boot_turn(home, CODER, prompt=prompt))
        assert read_urgency_level(turn) == _TYPED


@pytest.mark.parametrize("before", [{}, _TYPED, _JOB])
def test_an_attached_turn_takes_the_level_of_the_turn_before(
    home: Path, before: dict[str, Any]
) -> None:
    parent = planner(home, **before)
    turn = boot_turn(home, CODER, plan=attach_plan(parent, role="code"))
    assert read_urgency_level(read_turn(turn)) == before


@pytest.mark.parametrize(
    ("before", "prompt", "saved"),
    [
        ({}, "Implement", {}),
        (_TYPED, "Implement", _TYPED),
        (_JOB, "Implement", _JOB),
        (_TYPED, "%u:4 Implement", {"urgency_level": 4, "urgency_source": "typed"}),
        # It still covers every turn of a session that a job started.
        (_JOB, "%u:4 Implement", {"urgency_level": 4, "urgency_source": "job"}),
    ],
)
def test_an_in_process_successor_takes_the_level_of_the_turn_before(
    home: Path, before: dict[str, Any], prompt: str, saved: dict[str, Any]
) -> None:
    root = planner(home, **before)
    coder = create_followup_artifacts(
        "proj",
        read_turn(root),
        "--code",
        root.name,
        agent_name_override="s--code",
        workflow_name="s",
        prev_artifacts_dir=str(root),
        prompt_urgency=prompt_urgency(prompt),
    )
    assert read_urgency_level(read_turn(coder)) == saved


def test_the_loop_passes_a_successor_the_level_in_its_prompt(home: Path) -> None:
    from sase.axe.run_agent_successor_inprocess import continue_as_inprocess_successor
    from sase.axe.run_agent_successor_types import SuccessorRequest

    root = planner(home)
    for prompt, expected in (("Implement", None), ("%u:0\nImplement", 0)):
        calls: list[dict[str, Any]] = []
        continue_as_inprocess_successor(
            SimpleNamespace(  # type: ignore[arg-type]
                artifacts_dir=str(root),
                agent_name="s",
                agent_meta={},
                project_name="proj",
                timestamp="261229_120000",
                workspace_num=None,
                agent_session_attach_plan=None,
            ),
            SimpleNamespace(  # type: ignore[arg-type]
                current_artifacts_dir=str(root), agent_step=2, current_role_suffix=None
            ),
            SuccessorRequest(prompt=prompt, base_meta={}, suffix="--code"),
            create_artifacts=lambda *_args, _calls=calls, **kwargs: (
                _calls.append(kwargs) or str(root)
            ),
            store_prompt=lambda *_args, **_kwargs: None,
        )
        assert calls[0].get("prompt_urgency") == expected


# -- the configuration --------------------------------------------------------


def _schema_errors(block: object) -> list[str]:
    from jsonschema import Draft7Validator

    from tests._config_schema_helpers import format_schema_error, schema

    return [
        format_schema_error(error)
        for error in Draft7Validator(schema()).iter_errors({"urgency": block})
    ]


def _edited(*path: str, value: object) -> dict[str, Any]:
    block = levels_with()
    at: Any = block
    for key in path[:-1]:
        at = at[key]
    if value is None:
        del at[path[-1]]
    else:
        at[path[-1]] = value
    return block


def test_the_schema_takes_the_levels() -> None:
    assert _schema_errors(LEVELS) == []
    assert _schema_errors({}) == []


@pytest.mark.parametrize(
    "block",
    [
        _edited("levels", "u2", "description", value=None),
        _edited("profiles", "sleeping", "description", value=None),
        _edited("levels", "2", value={"description": "x", "keep_free": 1}),
        _edited("levels", "u01", value={"description": "x", "keep_free": 1}),
        _edited("levels", "u2", "capacity", value="1x"),
        _edited("levels", "u2", "keep_free", value=None),
        _edited("levels", "u2", "keep_free", value=-1),
        _edited("levels", "u0", "capacity", value="0x"),
        _edited("levels", "u0", "applies_to", value="planners"),
        _edited("levels", "u0", "weight", value=4),
        _edited("profiles", "sleeping", "hours", value="0:00-6:00"),
        _edited("profiles", "sleeping", "priority", value=4),
        _edited("default_level", value="u3"),
    ],
)
def test_the_schema_and_the_core_refuse_the_same_mistakes(
    urgent: UrgentMachine, block: dict[str, Any]
) -> None:
    from sase.core.runner_slots.urgency import urgency_config

    assert _schema_errors(block)
    urgent.write(block)
    config = urgency_config()
    assert config.table is None and config.problems


def test_no_levels_are_configured_by_default() -> None:
    from sase.config.core import load_merged_config_for_local_path
    from sase.config import core

    (core.CONFIG_DIR / "sase.yml").unlink()
    assert "urgency" not in load_merged_config_for_local_path(None)


def test_a_projects_own_block_is_ignored_with_a_warning(
    tmp_path: Path, urgent: UrgentMachine, caplog: pytest.LogCaptureFixture
) -> None:
    import yaml  # type: ignore[import-untyped]

    from sase.config.core import load_merged_config_for_local_path

    project = tmp_path / "project" / "sase.yml"
    project.parent.mkdir()
    project.write_text(
        yaml.safe_dump({"urgency": {"default_level": 0}, "id": "mine"}), "utf-8"
    )
    merged = load_merged_config_for_local_path(project)
    assert merged["urgency"]["default_level"] == 3
    assert "Ignoring key(s) urgency from project config source" in caplog.text
