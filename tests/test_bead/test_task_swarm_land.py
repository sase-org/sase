"""The land agent, saved diffs and the single plan approval of a task swarm."""

from __future__ import annotations

from collections.abc import Callable

import pytest

from sase.agent import macro_swarm
from sase.agent.multi_prompt import split_segments_protecting_fences
from sase.bead.model import PhaseSize, Status
from sase.bead.project import BeadProject
from sase.bead.task_swarm_plan import plan_task_swarm
from sase.bead.task_swarm_types import TaskSwarmPlan, task_swarm_lines
from sase.macro import loader, processor
from sase.macro.discovery_order import RANK_FILESYSTEM_BASE
from sase.macro.directives import extract_prompt_directives
from sase.macro.models import InputArg, InputType, Macro, macro_to_workflow
from sase.macro.sase_block import analyze_sase_block
from sase.macro.tags import MacroTag
from tests.test_bead._task_shape_helpers import (
    ShapeCli,
    shape_cli_fixture,  # noqa: F401
)
from tests.test_bead._work_sase_swarm_helpers import (
    install_swarm_fixture,  # noqa: F401
    swarm_cli_fixture,  # noqa: F401
)
from tests.test_bead.work_sase_block_helpers import (
    install_pinned_compiler_catalogs,
    sample_prompts,
    to_macro,
)

FORK = "%{%m:opus | %m:sonnet} Fix the cache."
Install = Callable[..., None]


@pytest.fixture
def macros(monkeypatch: pytest.MonkeyPatch) -> Install:
    """Pin the sample macros plus these, and let ``land`` ones replace the built-in."""
    install_pinned_compiler_catalogs(monkeypatch)

    def install(land: dict[str, str] | None = None, **bodies: str) -> None:
        prompts = sample_prompts()
        for name, body in {**bodies, **(land or {})}.items():
            workflow = macro_to_workflow(
                Macro(
                    name=name,
                    content=body,
                    inputs=[InputArg(name="bead_id", type=InputType.WORD)]
                    if land and name in land
                    else [],
                    tags=frozenset({MacroTag.land_task} if land else ()),
                )
            )
            # A user's macro outranks the one that SASE ships.
            workflow.discovery_rank = RANK_FILESYSTEM_BASE
            prompts[name] = workflow
        catalog = {name: to_macro(wf) for name, wf in prompts.items()}
        monkeypatch.setattr(
            "sase.macro.loader.get_all_prompts", lambda project=None: prompts
        )
        for module in (loader, macro_swarm, processor):
            monkeypatch.setattr(module, "get_all_macros", lambda project=None: catalog)

    install()
    return install


def _plan(block: str, size: PhaseSize | None = None) -> TaskSwarmPlan:
    plan = plan_task_swarm(block, bead_id="sase-7", project="sase", size=size)
    assert plan is not None
    return plan


def _prompts(plan: TaskSwarmPlan) -> dict[str, str]:
    assert plan.refusal is None, plan.refusal
    return {agent.name: agent.prompt for agent in plan.agents}


# --- The land macro -------------------------------------------------------------


def test_the_land_agent_waits_for_the_loose_ends_and_runs_the_macro(
    macros: Install,
) -> None:
    plan = _plan("%id:a A\n---\n%wait %id:b B\n---\n%id:c C")
    assert _prompts(plan)["land"] == "%wait(sase-7.b, sase-7.c)\n#bd/land_task:sase-7"
    assert plan.agents[-1].model is None


def test_a_users_tagged_macro_replaces_the_built_in(macros: Install) -> None:
    before = _plan(FORK).fingerprint
    macros({"my/land": "%m:haiku Pick one for {{ bead_id }}."})
    plan = _plan(FORK)
    assert _prompts(plan)["land"].endswith("\n#my/land:sase-7")
    assert plan.agents[-1].model == "haiku"
    assert plan.fingerprint != before


def test_two_tagged_macros_are_refused_by_name(macros: Install) -> None:
    macros({"my/land": "Pick.", "your/land": "Pick."})
    refusal = _plan(FORK).refusal
    assert refusal is not None and refusal.code == "land_macro"
    assert "my/land" in refusal.message and "your/land" in refusal.message
    assert "land_task" in refusal.message
    # A swarm that has its own owner never needs the macro.
    assert _plan(f"{FORK}\n---\n%wait Pick.").refusal is None


@pytest.mark.parametrize(
    "body",
    [
        "Pick.\n---\n%wait Check.",
        "%{%m:opus | %m:haiku} Pick.",
        "%id:mine Pick.",
        "%wait:other Pick.",
        "#fork:other Pick.",
    ],
)
def test_a_land_macro_that_is_not_one_plain_prompt_is_refused(
    macros: Install, body: str
) -> None:
    macros({"my/land": body})
    refusal = _plan(FORK).refusal
    assert refusal is not None and refusal.code == "land_macro"


# --- Saved diffs ----------------------------------------------------------------


@pytest.mark.parametrize(
    ("block", "proposes"),
    [
        (FORK, [True, True, False]),
        (f"{FORK} #commit", [False, False, False]),
        (f"{FORK} #pr:cache", [False, False, False]),
        ("%{%m:opus #commit | %m:sonnet} Fix.", [False, True, False]),
        ("Draft.\n---\n%wait Check.", [False, False]),
        (f"Draft.\n---\n%wait {FORK}\n---\n%wait Pick.", [False, True, True, False]),
    ],
)
def test_only_variants_that_do_not_commit_get_propose(
    macros: Install, block: str, proposes: list[bool]
) -> None:
    prompts = _prompts(_plan(block)).values()
    assert [prompt.startswith("#propose\n") for prompt in prompts] == proposes


def test_a_fork_that_already_proposes_gets_no_second_call(macros: Install) -> None:
    prompts = _prompts(_plan(f"{FORK} #propose"))
    assert [prompts[name].count("#propose") for name in ("opus", "sonnet")] == [1, 1]


# --- One plan approval ----------------------------------------------------------


def test_the_planning_macros_match_the_core() -> None:
    from sase.bead._task_swarm_land import PLANNING_MACROS

    text = " ".join(f"#{name}" for name in sorted(PLANNING_MACROS))
    markers = analyze_sase_block(text, include_macros=False).planning_markers
    assert {marker.name for marker in markers} == PLANNING_MACROS


@pytest.mark.parametrize(
    ("block", "size", "call"),
    [
        (f"{FORK} #plan", None, "#plan"),
        ("%{%m:opus #plan | %m:sonnet #plan} Fix the cache.", None, "#plan"),
        (f"{FORK} #epic", None, "#epic"),
        (f"#wants_plan {FORK}", None, "#plan"),
        (FORK, PhaseSize.LARGE, "#plan"),
        (f"{FORK} #epic", PhaseSize.XLARGE, "#epic"),
    ],
)
def test_the_plan_of_a_last_fork_moves_to_the_owner(
    macros: Install, block: str, size: PhaseSize | None, call: str
) -> None:
    macros(wants_plan="Think first. #plan")
    plan = _plan(block, size)
    prompts = _prompts(plan)
    for name in ("opus", "sonnet"):
        assert call not in prompts[name] and "Fix the cache." in prompts[name]
    assert prompts["land"].splitlines()[1:] == [call, "#bd/land_task:sase-7"]
    assert [agent.drafts_plan for agent in plan.agents] == [True, True, False]
    assert plan.plans and "plans" in plan.output_stores
    assert task_swarm_lines(plan)[1:4] == [
        "  1  opus    drafts a plan",
        "     sonnet  drafts a plan",
        "  2  land ◆  waits for opus and sonnet, proposes a plan, returns the task",
    ]


@pytest.mark.parametrize(
    ("block", "size", "owner"),
    [
        ("A\n---\n%wait #plan B", None, "%wait:sase-7.s1 #plan B"),
        ("A\n---\n%wait #plan B", PhaseSize.LARGE, "%wait:sase-7.s1 #plan B"),
        ("A\n---\n%wait B", PhaseSize.LARGE, "#plan\n%wait:sase-7.s1 B"),
    ],
)
def test_an_owner_you_wrote_plans_once(
    macros: Install, block: str, size: PhaseSize | None, owner: str
) -> None:
    plan = _plan(block, size)
    assert _prompts(plan)["s2"] == owner
    assert plan.plans and not any(agent.drafts_plan for agent in plan.agents)


def test_a_land_macro_that_plans_is_not_told_twice(macros: Install) -> None:
    macros({"my/land": "Pick the best. #plan"})
    for size in (None, PhaseSize.LARGE):
        plan = _plan(FORK, size)
        assert plan.plans and "#plan" not in _prompts(plan)["land"]


def test_the_size_leaves_the_fingerprint_alone(macros: Install) -> None:
    assert _plan(FORK).fingerprint == _plan(FORK, PhaseSize.LARGE).fingerprint
    assert _plan(FORK).fingerprint != _plan(f"{FORK} #plan").fingerprint


@pytest.mark.parametrize(
    ("block", "code"),
    [
        ("%{#plan %m:opus | %m:sonnet} Fix.", "plan_branch"),
        ("%{#plan %m:opus | #epic %m:sonnet} Fix.", "plan_branch"),
        ("#plan A\n---\n%wait B", "plan_step"),
        ("#wants_plan\n---\n%wait B", "plan_step"),
        (f"{FORK} #plan\n---\n%wait Pick.", "plan_step"),
        ("#plan A\n---\n%wait #plan B", "plan_step"),
        ("A #plan\n---\nB #plan", "plan_step"),
    ],
)
def test_a_plan_from_anyone_but_the_owner_is_refused(
    macros: Install, block: str, code: str
) -> None:
    macros(wants_plan="Think first. #plan")
    refusal = _plan(block).refusal
    assert refusal is not None and refusal.code == code


# --- Launch ---------------------------------------------------------------------


@pytest.mark.parametrize("size", [PhaseSize.SMALL, PhaseSize.LARGE])
def test_a_fork_launches_with_its_land_agent(
    shape_cli: Callable[[str], ShapeCli],  # noqa: F811
    size: PhaseSize,
) -> None:
    cli = shape_cli(FORK)
    task = cli.task_id
    with BeadProject(cli.project_dir) as project:
        project.update(task, size=size.value)
    assert cli.launch().launched
    assert cli.saved() == (Status.IN_PROGRESS, f"{task}.land")
    [call] = cli.calls
    opus, sonnet, land = split_segments_protecting_fences(call["query"])
    planning = size is PhaseSize.LARGE
    for segment in (opus, sonnet):
        assert "\n#propose\n" in segment and "#plan" not in segment
        assert ("sase artifact create -k plan" in segment) is planning
        assert "Do not return, answer or close" in segment
    _, directives = extract_prompt_directives(land)
    assert directives.name == f"{task}.land" and directives.clan_declared
    assert directives.wait == [f"{task}.opus", f"{task}.sonnet"]
    assert directives.model == size.value
    assert "wait.results" in land and f"#bd/land_task:{task}" in land
    assert ("\n#plan\n" in land) is planning
    assert "#propose" not in land


def test_a_users_land_macro_keeps_its_model(
    shape_cli: Callable[[str], ShapeCli],  # noqa: F811
    macros: Install,
) -> None:
    cli = shape_cli(FORK)
    macros({"my/land": "%m:haiku Pick one for {{ bead_id }}."})
    assert cli.launch().launched
    land = split_segments_protecting_fences(cli.calls[0]["query"])[-1]
    assert "%m:" not in land and f"#my/land:{cli.task_id}" in land
