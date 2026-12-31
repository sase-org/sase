"""Tests for listing the agents a prompt will start before it launches."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path
from unittest.mock import patch

import pytest

from sase.agent.launch_slots import LaunchSlotPlan, plan_launch_slots
from sase.macro._exceptions import DirectiveError
from sase.macro.models import InputArg, InputType, Macro
from sase.project_tags import ProjectTagError
from tests._macro_swarm_helpers import xp
from tests._stubbed_launch_helpers import (
    isolate_launch_home,
    macro_catalog,
    stubbed_launch,
)

BOB = "#gh:gh_bobs-org__bob-cli"
SASE = "#gh:sase"


@pytest.fixture(autouse=True)
def _home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    isolate_launch_home(monkeypatch, tmp_path)


def _plan(prompt: str, *macros: Macro) -> LaunchSlotPlan:
    with macro_catalog(*macros):
        return plan_launch_slots(prompt)


# --- Matching the launcher -----------------------------------------------------


@pytest.fixture
def launched() -> Iterator[list[str]]:
    with stubbed_launch() as prompts:
        yield prompts


@pytest.mark.parametrize(
    ("prompt", "count"),
    [
        ("+sase do x", 1),
        ("%{+bob-cli | +sase} do x", 2),
        ("+bob-cli +sase do x", 2),
        ("%auto +bob-cli +sase #pr:foo do x", 2),
        ("%m:%{opus | sonnet} +bob-cli +sase do x", 4),
        ("+bob-cli +sase #crew: foo", 4),
        ("%r:3 +bob-cli +sase do x", 6),
        ("%id:audit %r:2 +bob-cli +sase %{a | b} do x", 8),
        ("+bob-cli +sase do x\n---\n+home do y", 3),
        ("+home do y\n---\n+bob-cli +sase do x\n---\ndo z", 4),
        ("+sase do it like `+bob-cli` does", 1),
        ("%{old=+bob-cli | new=+sase} do x", 2),
        ("%{+bob-cli|+sase} do x", 2),
        ("%alt(+bob-cli, +sase) do x", 2),
        ("%{+bob-cli | nothing} do x", 2),
        ("%auto %{+bob-cli | +sase} do x", 2),
        ("%m:%{opus | sonnet} %{+bob-cli | +sase} do x", 4),
        ("%{+bob-cli | +sase} #crew: foo", 4),
        ("%{a | b} #crew: foo", 3),
        ("%r:3 %{+bob-cli | +sase} do x", 6),
        ("%id:audit %r:2 %{%m:opus | %m:sonnet} do x", 4),
        ("%{+bob-cli | +sase} do x\n---\n+home do y", 3),
        ("%{a | b} +sase x\n---\n+sase y", 3),
        ("%r:2 x\n---\n%r:3 y", 2),
        ("#models", 2),
        ("+sase do it like `%{+bob-cli | +home}` does", 1),
        ("do x\n```\n%{a | b}\n---\n```", 1),
    ],
)
def test_count_is_the_number_of_agents_launched(
    prompt: str, count: int, launched: list[str]
) -> None:
    from sase.agent.launcher import launch_agents_from_cwd

    plan = _plan(prompt)
    assert plan.exact
    with macro_catalog():
        results = launch_agents_from_cwd(prompt, origin="generated")

    assert plan.agent_count == len(launched) == len(results) == count


def test_explicitly_named_slots_read_exactly_as_they_launch(
    launched: list[str],
) -> None:
    from sase.agent.launcher import launch_agents_from_cwd

    prompt = "%id:audit %r:2 %{+bob-cli | +sase} %{%m:opus | %m:sonnet} do x"
    launch_agents_from_cwd(prompt, origin="generated")

    assert [slot.prompt for slot in _plan(prompt).slots] == launched


def test_local_macros_fan_out_only_where_the_launcher_looks_inside_them(
    launched: list[str],
) -> None:
    from sase.agent.launcher import launch_agents_from_cwd

    frontmatter = "---\nmacros:\n  _both: '%{a | b}'\n---\n"
    for body, count in (("#_both x", 1), ("#_both x\n---\ny", 3)):
        launched.clear()
        launch_agents_from_cwd(frontmatter + body, origin="generated")

        assert _plan(frontmatter + body).agent_count == len(launched) == count


# --- What a plan says ----------------------------------------------------------


def test_slots_name_their_project_and_model() -> None:
    plan = _plan("%m:%{opus | sonnet} %{+bob-cli | +sase} do x")

    assert [(slot.workspace_label, slot.model) for slot in plan.slots] == [
        ("+bob-cli", "opus"),
        ("+sase", "opus"),
        ("+bob-cli", "sonnet"),
        ("+sase", "sonnet"),
    ]
    assert plan.workspaces == ("+bob-cli", "+sase")
    assert plan.models == ("opus", "sonnet")


def test_a_patch_is_labeled_by_its_ref() -> None:
    plan = _plan("%{+sase | #gh:my_pr} do x")

    assert plan.workspaces == ("+sase", "#gh:my_pr")
    assert [slot.project is None for slot in plan.slots] == [False, True]


def test_prompts_without_a_target_start_in_home() -> None:
    assert _plan("do x").workspaces == ("+home",)


def test_a_plain_tag_in_a_swarm_body_labels_its_agent() -> None:
    crew = xp("pair", "Plan it\n---\n+bob-cli Build it")
    plan = _plan("+sase #pair", crew)

    assert plan.slots[1].prompt == "+bob-cli Build it"
    assert [(s.workspace_label, s.workspace_ref) for s in plan.slots] == [
        ("+sase", SASE),
        ("+bob-cli", BOB),
    ]


def test_a_typed_unit_without_a_target_starts_in_home() -> None:
    condition = "%if::\n```bash\ntrue\n```\n"
    plan = _plan(f'{condition}do x\n---\n%proc("sleep 1", cwd=/tmp)')

    # A process runs where its ``cwd`` says, so it has no project to show.
    assert [slot.workspace_label for slot in plan.slots] == ["+home", None]


def test_fanout_plan_numbers_slots_across_segments() -> None:
    wire = _plan("%{a | b} x\n---\ny").fanout_plan()

    assert [slot.slot_index for slot in wire.slots] == [0, 1, 2]
    assert [slot.launch_kind for slot in wire.slots] == [
        "alternatives",
        "alternatives",
        "multi_prompt",
    ]
    assert wire.launch_kind == "multi_prompt"


def test_typed_prompts_count_agents_and_procs_apart() -> None:
    plan = _plan(
        '%proc("sleep 1", cwd=/tmp)\n---\n'
        "%if::\n```bash\ntest -f x\n```\n+sase do x\n---\n"
        "%{a | b} do y"
    )

    assert (plan.agent_count, plan.proc_count) == (3, 1)
    assert plan.slots[0].prompt == '%proc("sleep 1", cwd=/tmp)'
    # The condition stays visible to whoever approves the launch.
    assert "test -f x" in plan.slots[1].prompt


# --- Project macros -------------------------------------------------------------


@pytest.mark.parametrize(
    ("prompt", "project", "count"),
    [
        ("+sase #team do x", None, 2),
        ("+bob-cli #team do x", None, 3),
        ("#team do x", None, 1),
        ("#team do x", "sase", 2),
        ("+bob-cli #team do x", "sase", 3),
        ("+sase #team do x\n---\n+bob-cli #team do y", None, 5),
    ],
)
def test_a_segment_calls_the_macros_of_its_own_project(
    prompt: str, project: str | None, count: int
) -> None:
    teams = {
        "sase": xp("team", "one\n---\ntwo"),
        "gh_bobs-org__bob-cli": xp("team", "one\n---\ntwo\n---\nthree"),
    }

    def macros(project: str | None = None) -> dict[str, Macro]:
        return {"team": teams[project]} if project in teams else {}

    with patch("sase.agent.macro_swarm.get_all_macros", macros):
        assert plan_launch_slots(prompt, project=project).agent_count == count


# --- Side effects --------------------------------------------------------------


@pytest.mark.parametrize(
    "prompt",
    [
        "#say($(touch ran)) hello",
        "#say(text=$(touch ran)) hello",
        "#touches do x",
        "#touching_swarm do x",
    ],
    ids=["argument", "named-argument", "definition", "swarm-definition"],
)
def test_planning_never_runs_a_command(prompt: str, tmp_path: Path) -> None:
    say = xp("say", "{{ text }}", inputs=[InputArg(name="text", type=InputType.TEXT)])
    touches = xp("touches", "$(touch ran) then")
    swarm = xp("touching_swarm", "one $(touch ran)\n---\ntwo")

    plan = _plan(prompt, say, touches, swarm)

    assert not (tmp_path / "ran").exists()
    assert plan.agent_count == (2 if "swarm" in prompt else 1)
    assert not plan.exact


@pytest.mark.parametrize(
    "prompt",
    [
        # The agent runs these itself, long after the launch is counted.
        "summarize $(git log)",
        "`#say($(touch ran))` is an example",
    ],
)
def test_commands_the_launcher_leaves_alone_keep_the_count_exact(prompt: str) -> None:
    assert _plan(prompt).exact


def test_commands_never_run_for_an_agent_so_the_count_is_exact(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("SASE_PROMPT_AUTHORSHIP", "agent")

    assert _plan("#touches do x", xp("touches", "$(touch ran) then")).exact


def test_planning_allocates_no_agent_name(tmp_path: Path) -> None:
    with patch(
        "sase.agent.names.agent_name_allocation_lock",
        side_effect=AssertionError("planning must not allocate a name"),
    ):
        plan = _plan("#fork:builder %{a | b} do x")
        repeated = _plan("%r:2 %wait:builder do x")

    assert plan.slots[0].prompt.startswith("%id:builder.f@.1\n")
    assert repeated.agent_count == 2
    assert not (tmp_path / ".sase" / "agent_name_allocation.lock").exists()


# --- Errors --------------------------------------------------------------------


@pytest.mark.parametrize(
    ("prompt", "error", "message"),
    [
        ("%{+bob-cli | +ssae} do x", ProjectTagError, r"Unknown project tag \+ssae"),
        ("%m:opus %m:sonnet do x", DirectiveError, "no longer supported"),
        ("%r:2 %hold do x", DirectiveError, "Cannot combine %hold with %repeat"),
        ("%r:2 %wait %{+bob-cli | +sase} x", DirectiveError, "runs once per project"),
        ("%r:4000000 do x", DirectiveError, "more than 1000 agents"),
    ],
)
def test_planning_raises_the_launch_error(
    prompt: str, error: type[Exception], message: str
) -> None:
    with pytest.raises(error, match=message):
        _plan(prompt)


def test_macro_errors_are_raised_instead_of_exiting(
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Launching prints and exits, which would end the TUI while typing."""
    loop = xp("loop", "#loop again")

    with pytest.raises(Exception, match="[Cc]ircular"):
        _plan("#loop now", loop)
    assert capsys.readouterr().out == ""


def test_a_held_prompt_is_not_a_repeat(launched: list[str]) -> None:
    """Regression: every `%hold` launch failed as if it also had `%repeat`."""
    from sase.agent.launcher import launch_agents_from_cwd

    launch_agents_from_cwd("%hold(pending) do x", origin="generated")

    assert len(launched) == _plan("%hold(pending) do x").agent_count == 1
