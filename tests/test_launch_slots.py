"""Tests for listing the agents a prompt will start before it launches."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from unittest.mock import patch

import pytest

from sase.agent.launch_slots import LaunchSlotPlan, plan_launch_slots
from sase.agent.launch_types import AgentLaunchResult
from sase.agent.multi_prompt_vcs import SegmentVcsContext
from sase.macro._exceptions import DirectiveError
from sase.macro.models import InputArg, InputType, Macro
from sase.project_tags import ProjectTagError
from tests._macro_swarm_helpers import patch_catalog, xp
from tests._multi_prompt_launcher_launch_helpers import spawn_result_with_planned_name
from tests._project_fanout_helpers import patch_fanout_catalog

BOB = "#gh:gh_bobs-org__bob-cli"
SASE = "#gh:sase"

_CREW = xp(
    "crew",
    "%id:{@c}.plan Plan {{ task }}\n---\n%wait:{@c}.plan Build {{ task }}",
    inputs=[InputArg(name="task", type=InputType.TEXT)],
)
_MODELS = xp("models", "%{%m:opus | %m:sonnet} review it")


@pytest.fixture(autouse=True)
def _home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from sase.agent.names import reset_name_registry_caches_for_tests

    monkeypatch.setenv("SASE_HOME", str(tmp_path / ".sase"))
    monkeypatch.setenv("SASE_PROMPT_AUTHORSHIP", "human")
    monkeypatch.delenv("SASE_AGENT", raising=False)
    monkeypatch.chdir(tmp_path)
    reset_name_registry_caches_for_tests()
    patch_fanout_catalog(monkeypatch)


@contextmanager
def _catalog(*macros: Macro) -> Iterator[None]:
    """Serve *macros* to swarm expansion and to ordinary expansion."""
    catalog = {macro.name: macro for macro in (_CREW, _MODELS, *macros)}
    with (
        patch_catalog(catalog),
        patch("sase.macro.processor.get_all_macros", return_value=catalog),
    ):
        yield


def _plan(prompt: str, *macros: Macro) -> LaunchSlotPlan:
    with _catalog(*macros):
        return plan_launch_slots(prompt)


# --- Matching the launcher -----------------------------------------------------


def _home_context(*, prompt: str, **_kwargs: object) -> SegmentVcsContext:
    """Launch every agent from home, so no test clones or claims a project."""
    return SegmentVcsContext(
        cl_name="home",
        project_file="/tmp/home.sase",
        project_name="home",
        is_home_mode=True,
        vcs_ref=None,
        history_sort_key="home",
        update_target="",
    )


@pytest.fixture
def launched() -> Iterator[list[str]]:
    """Run real launches up to the spawn, recording each agent's prompt."""
    prompts: list[str] = []

    def _spawn(**kwargs: object) -> AgentLaunchResult:
        prompts.append(str(kwargs["prompt"]))
        return spawn_result_with_planned_name(**kwargs)

    execution = "sase.agent.multi_prompt_launch_execution"
    with (
        patch("sase.agent.launcher.spawn_agent_subprocess", side_effect=_spawn),
        patch(f"{execution}.resolve_segment_vcs_context", _home_context),
        patch("sase.agent.launch_cwd_single.launch_single_agent", _launch_one),
        patch("sase.agent.launch_cwd_agents.launch_single_agent", _launch_one),
        patch(
            "sase.agent.launch_projects.extract_known_project_vcs_launch_ref",
            return_value=None,
        ),
        patch("sase.history.prompt.add_or_update_prompt"),
        patch(
            "sase.main.utils.ensure_project_file_and_get_workspace_num",
            return_value=(None, None, None),
        ),
    ):
        yield prompts


def _launch_one(query: str, **_kwargs: object) -> list[AgentLaunchResult]:
    from sase.agent import launcher

    return [launcher.spawn_agent_subprocess(prompt=query)]


@pytest.mark.parametrize(
    ("prompt", "count"),
    [
        ("+sase do x", 1),
        ("%{+bob-cli | +sase} do x", 2),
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
    with _catalog():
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
