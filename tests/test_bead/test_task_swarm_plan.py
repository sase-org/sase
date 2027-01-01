"""Tests for planning the agents a task's sase block starts."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

import pytest

from sase.agent import macro_swarm
from sase.bead.task_swarm_plan import plan_task_swarm
from sase.bead.task_swarm_types import TaskSwarmPlan, task_swarm_lines
from sase.macro import loader, processor
from sase.macro.models import Macro, macro_to_workflow
from tests.test_bead.work_sase_block_helpers import (
    install_pinned_compiler_catalogs,
    sample_prompts,
    to_macro,
)

FORK = "%{%m:opus | %m:sonnet} Fix the cache."


@pytest.fixture
def add_macros(monkeypatch: pytest.MonkeyPatch) -> Callable[..., None]:
    """Pin the macros every module sees to the sample ones plus these."""

    def install(**bodies: str) -> None:
        prompts = sample_prompts()
        for name, body in bodies.items():
            prompts[name] = macro_to_workflow(Macro(name=name, content=body))
        macros = {name: to_macro(wf) for name, wf in prompts.items()}

        def pinned(project: str | None = None) -> dict[str, Macro]:
            return macros

        monkeypatch.setattr(
            "sase.macro.loader.get_all_prompts", lambda project=None: prompts
        )
        for module in (loader, macro_swarm, processor):
            monkeypatch.setattr(module, "get_all_macros", pinned)

    return install


@pytest.fixture(autouse=True)
def _pinned_catalogs(
    monkeypatch: pytest.MonkeyPatch, add_macros: Callable[..., None]
) -> None:
    install_pinned_compiler_catalogs(monkeypatch)
    add_macros()


def _plan(block: str, *, project: str = "sase") -> TaskSwarmPlan:
    plan = plan_task_swarm(block, bead_id="sase-7", project=project)
    assert plan is not None
    return plan


def _swarm(block: str, *, project: str = "sase") -> TaskSwarmPlan:
    plan = _plan(block, project=project)
    assert plan.refusal is None, plan.refusal
    return plan


def _waits(plan: TaskSwarmPlan) -> dict[str, tuple[str, ...]]:
    prefix = f"{plan.bead_id}."
    return {
        agent.name: tuple(name.removeprefix(prefix) for name in agent.waits_for)
        for agent in plan.agents
    }


# --- Owner, names and waits ----------------------------------------------------


def test_a_fork_gets_a_land_agent_that_waits_for_every_variant() -> None:
    plan = _swarm(FORK)
    assert _waits(plan) == {
        "opus": (),
        "sonnet": (),
        "land": ("opus", "sonnet"),
    }
    assert (plan.owner, plan.owner_added) == ("sase-7.land", True)
    assert [agent.full_name for agent in plan.agents] == [
        "sase-7.opus",
        "sase-7.sonnet",
        "sase-7.land",
    ]
    assert [agent.step for agent in plan.agents] == [1, 1, 2]
    assert [agent.model for agent in plan.agents] == ["opus", "sonnet", None]
    assert [agent.saves_diff for agent in plan.agents] == [True, True, False]
    assert "Fix the cache." in plan.agents[0].prompt


def test_the_last_step_of_a_chain_owns_the_task() -> None:
    plan = _swarm("Research.\n---\n%wait\nBuild.\n---\n%wait\nReview.")
    assert _waits(plan) == {"s1": (), "s2": ("s1",), "s3": ("s2",)}
    assert (plan.owner, plan.owner_added) == ("sase-7.s3", False)
    assert not any(agent.saves_diff for agent in plan.agents)


def test_a_step_that_nobody_waits_for_needs_a_land_agent() -> None:
    plan = _swarm("%id:research R\n---\n%id:build %wait:research\nB\n---\n%id:audit A")
    assert _waits(plan)["land"] == ("build", "audit")
    assert plan.owner_added


def test_a_macro_that_expands_to_several_agents_is_a_swarm() -> None:
    assert _waits(_swarm("#three_phase(login)")) == {
        "s1": (),
        "s2": ("s1",),
        "s3": ("s2",),
    }
    assert _waits(_swarm("#fork_macro"))["land"] == ("opus", "sonnet")


def test_a_wait_on_a_forks_name_means_every_variant() -> None:
    plan = _swarm(f"%id:impl {FORK}\n---\nAudit.\n---\n%wait:impl\nPick.")
    assert _waits(plan) == {
        "impl.opus": (),
        "impl.sonnet": (),
        "s2": (),
        "s3": ("impl.opus", "impl.sonnet"),
        "land": ("s2", "s3"),
    }


@pytest.mark.parametrize(
    ("second", "waits"),
    [
        ("%wait\nPick.", ("impl.opus", "impl.sonnet")),
        ("%wait:impl.opus\nPick.", ("impl.opus",)),
        ("%wait:sase-7.impl.opus\nPick.", ("impl.opus",)),
        ("#fork:impl.opus Go on.", ("impl.opus",)),
        ("#fork Go on.", ("impl.sonnet",)),
    ],
)
def test_waits_and_forks_name_the_agents_they_follow(
    second: str, waits: tuple[str, ...]
) -> None:
    plan = _swarm(f"%id:impl {FORK}\n---\n{second}")
    assert _waits(plan)["s2"] == waits
    assert all(f"sase-7.{name}" in plan.agents[2].prompt for name in waits)


def test_local_references_keep_their_options_and_skip_omitted_steps() -> None:
    plan = _swarm(
        "%id:a Draft.\n---\n%id:b %if(should_run=false) Skip.\n---\n"
        "%wait(a, b, outside, target=turn) Review."
    )
    assert plan.agents[-1].prompt == "%wait(sase-7.a, outside, target=turn) Review."


def test_a_wait_on_an_outside_agent_never_makes_an_owner() -> None:
    plan = _swarm(f"{FORK}\n---\n%wait:sase-3\nPick.")
    assert plan.agents[2].external_waits == ("sase-3",)
    assert plan.agents[2].waits_for == ()
    assert _waits(plan)["land"] == ("opus", "sonnet", "s2")


@pytest.mark.parametrize(
    ("block", "names"),
    [
        ("%{Try A | Try B} it.", ["s1.1", "s1.2", "land"]),
        ("%{%m:opus@high | %m:opus@low} Fix.", ["s1.1", "s1.2", "land"]),
        ("%{fast=%m:opus | slow=%m:sonnet} Fix.", ["fast", "slow", "land"]),
        (
            f"{FORK}\n---\n%wait {FORK}",
            ["opus", "sonnet", "s2.opus", "s2.sonnet", "land"],
        ),
        (
            f"%id:opus Plan.\n---\n%wait {FORK}",
            ["opus", "s2.opus", "s2.sonnet", "land"],
        ),
    ],
)
def test_variants_that_a_model_cannot_name_get_a_longer_name(
    block: str, names: list[str]
) -> None:
    assert [agent.name for agent in _swarm(block).agents] == names


def test_a_step_that_never_runs_is_left_out() -> None:
    plan = _swarm(
        "%if(should_run=false) %id:gone\nA\n---\nB\n---\n%wait:gone %wait:s1\nC"
    )
    assert _waits(plan) == {"s1": (), "s2": ("s1",)}
    assert plan.agents[1].external_waits == ()


def test_only_a_fork_or_a_proposal_saves_its_diff() -> None:
    plan = _swarm(f"{FORK} #commit\n---\n%wait\nReview. #propose\n---\n%wait\nEnd.")
    assert [agent.saves_diff for agent in plan.agents] == [False, False, True, False]


def test_the_tasks_id_is_filled_in_around_a_directive_in_a_fork() -> None:
    plan = _swarm("%{%m:opus | %m:sonnet} Fix {{ bead_id }}. {% if 1 %}Now.{% endif %}")
    assert "Fix sase-7. Now." in plan.agents[0].prompt


# --- The ordinary launch path ---------------------------------------------------


@pytest.mark.parametrize(
    "block",
    [
        "",
        "Fix it.",
        "%m:opus Fix it.\n```\na\n---\nb\n```",
        "%if(should_run=false)\nA\n---\nB",
        "#fenced_dash",
        "#research_swarm",
        "#research_swarm(plan=true)",
        "%{a | b",
    ],
)
def test_other_blocks_keep_the_ordinary_launch_path(block: str) -> None:
    assert plan_task_swarm(block, bead_id="sase-7", project="sase") is None


# --- Refusals -------------------------------------------------------------------


@pytest.mark.parametrize(
    ("block", "code"),
    [
        ("+dev SECRET\n---\nB", "several_projects"),
        ("SECRET\n---\n#git:dev B", "project_position"),
        ("SECRET\n---\n+dev B", "project_position"),
        ("#git:nowhere SECRET\n---\nB", "unknown_project"),
        ("%repeat:2 SECRET", "repeat"),
        ("%dispatch:mac SECRET", "dispatch"),
        ("%if::\n```bash\nexit 1\n```\nSECRET", "script_guard"),
        ('%proc(bash="echo SECRET")', "proc"),
        ("#guarded_macro\n---\nSECRET", "script_guard"),
        ("%clan:SECRET A\n---\nB", "own_identity"),
        ("%id(SECRET, session=old) A\n---\nB", "own_identity"),
        ("#clan_macro\n---\nSECRET", "own_identity"),
        ("#research_swarm\n---\nSECRET", "mixed_swarm"),
        ("#!SECRET\n---\nB", "standalone_workflow"),
        ("%if(should_run=false)\nSECRET", "no_agents"),
        ("%wait SECRET\n---\nB", "nothing_before"),
        ("#fork SECRET\n---\nB", "nothing_before"),
        ("%id:1 SECRET\n---\nB", "numbered_name"),
        ("%id:SECRET--x A\n---\nB", "step_name"),
        ("%{%id:SECRET %m:opus | %id:b %m:sonnet} Fix.", "branch_name"),
        ("%id:land SECRET\n---\nB", "land_name"),
        ("%id:SECRET A\n---\n%id:SECRET B", "duplicate_name"),
        ("%wait:SECRET A\n---\n%id:SECRET B", "later_step_wait"),
        ("#three_phase\n---\nSECRET", "invalid_block"),
        ("A\n---\n%wait(time=SECRET) B", "invalid_block"),
        ("A\n---\nFix {{ SECRET.x }}.", "invalid_block"),
    ],
)
def test_a_refusal_says_what_to_write_and_never_quotes_the_block(
    add_macros: Callable[..., None], block: str, code: str
) -> None:
    add_macros(clan_macro="%clan:audits Read it.")
    plan = _plan(block)
    assert plan.refusal is not None
    assert plan.refusal.code == code
    assert "SECRET" not in plan.refusal.message
    assert plan.refusal.message.endswith(".")
    assert "SECRET" not in repr(plan)
    assert (plan.agents, plan.owner, plan.fingerprint) == ((), None, "")
    assert task_swarm_lines(plan) == [
        f"sase block · ✗ refused · {plan.refusal.message}"
    ]


@pytest.mark.parametrize("worker", ["#bob", "#bd/work_task"])
def test_a_macro_cannot_sneak_a_worker_into_a_step(
    add_macros: Callable[..., None], worker: str
) -> None:
    add_macros(wrapped=worker)
    refusal = _plan("#wrapped\n---\n%wait Review.").refusal
    assert refusal is not None and refusal.code == "worker"
    assert _swarm(f"Show this:\n```\n{worker}\n```\n---\n%wait Review.").owner


def test_an_untrusted_local_macro_is_refused(
    add_macros: Callable[..., None],
) -> None:
    add_macros(untrusted_local="Do it.")
    refusal = _plan("#untrusted_local\n---\nB").refusal
    assert refusal is not None and refusal.code == "untrusted_macro"


def test_a_step_named_land_is_fine_when_it_owns_the_task() -> None:
    plan = _swarm(f"{FORK}\n---\n%id:land %wait\nPick.")
    assert (plan.owner, plan.owner_added) == ("sase-7.land", False)


# --- No side effects ------------------------------------------------------------


def test_planning_runs_no_command(tmp_path: Path) -> None:
    marker = tmp_path / "ran"
    plan = _swarm(f"$(touch {marker})\n---\n%wait\nB")
    assert not marker.exists()
    assert f"$(touch {marker})" in plan.agents[0].prompt


# --- Fingerprint and table ------------------------------------------------------


def test_the_fingerprint_changes_only_with_the_agents() -> None:
    base = _swarm(FORK).fingerprint
    assert base == _swarm(FORK.replace("cache", "queue")).fingerprint
    assert base == _swarm(f"+sase {FORK}").fingerprint
    others = {
        _swarm(FORK, project="dev").fingerprint,
        _swarm("%{%m:opus | %m:haiku} Fix.").fingerprint,
        _swarm("%{%m:opus | %m:sonnet@low} Fix.").fingerprint,
        _swarm(f"{FORK}\n---\n%wait\nPick.").fingerprint,
        _swarm(f"{FORK}\n---\n%wait:opus\nPick.").fingerprint,
        _swarm(f"{FORK}\n---\n%wait:sase-3\nPick.").fingerprint,
    }
    assert len(others | {base}) == 7


def test_the_fingerprint_is_the_same_before_the_task_has_an_id() -> None:
    """sase-bob saves it on the bead that it is about to create."""
    for block in (FORK, f"{FORK}\n---\n%wait:sase-3\nPick."):
        saved, launched = (
            plan_task_swarm(block, bead_id=bead_id, project="sase")
            for bead_id in ("bob-preview", "sase-7")
        )
        assert saved is not None and launched is not None
        assert saved.owner != launched.owner
        assert saved.fingerprint == launched.fingerprint


def test_the_table_shows_steps_waits_and_the_added_owner() -> None:
    assert task_swarm_lines(_swarm(f"%id:impl {FORK}\n---\n%m:haiku\nAudit.")) == [
        "sase block · swarm · 4 agents · ✓ allowed",
        "  1  impl.opus           saves a diff",
        "     impl.sonnet         saves a diff",
        "  2  s2           haiku",
        "  3  land ◆              waits for impl.opus, impl.sonnet and s2, "
        "commits, returns the task",
        "◆ added by SASE, because 3 agents finish last",
    ]
