"""A typed ``#coder:<plan>`` works on its plan's bead, in its plan's project."""

from __future__ import annotations

from pathlib import Path

import pytest

from sase.agent.bead_takeover import BeadTakeoverRefusedError
from sase.agent.direct_typed_launch import dispatch_direct_typed_launch
from sase.agent.launch_executor_workspace import SASE_AGENT_PINNED_WORKSPACE_FALLBACK
from sase.agent.launch_project_scope import launch_notices, launch_project_scope
from sase.agent.launch_request_planning import (
    build_preview_plan,
    expand_prompt_for_typed_launch,
)
from sase.agent.launch_request_types import LaunchRequestError
from sase.agent.launch_slots import plan_launch_slots
from sase.agent.plan_coder_bind import bind_plan_coders
from sase.agent.start_refusal import StartRefusedError
from sase.bead.model import Status
from sase.plan_target import resolve_plan_target
from tests._bead_cancel_helpers import PROJECT
from tests._bead_stop_helpers import (
    RUNNING,
    LiveProcess,
    live_process,  # noqa: F401 (registers the process fixture)
)
from tests._plan_coder_helpers import (
    OTHER,
    TAG,
    CoderWorld,
    coder_world,  # noqa: F401 (registers the coders fixture)
    takeover_world,  # noqa: F401 (registers the world fixture)
)


def _refused(coders: CoderWorld, prompt: str) -> str:
    with pytest.raises(StartRefusedError) as refused:
        coders.launch(prompt)
    assert not coders.launched
    return str(refused.value)


# --- What a coder is tied to ---------------------------------------------------


@pytest.mark.parametrize(
    "reference", ["#coder:{}", "#coder({})", "#coder(plan_file={})"]
)
@pytest.mark.parametrize("project", [PROJECT, None])
def test_a_coder_gets_the_bead_and_project_of_its_plan(
    coders: CoderWorld, reference: str, project: str | None
) -> None:
    bead = coders.beads.task()
    plan = coders.plan(bead=bead, project=project)

    [prompt] = coders.launch(reference.format(plan))

    assert prompt.startswith(f"{TAG}\n%id(bead={bead})\n")


def test_a_coder_joins_the_session_of_the_planner(coders: CoderWorld) -> None:
    bead = coders.beads.task()
    plan = coders.plan(bead=bead, planner=coders.planner())

    [first] = coders.launch(f"#coder:{plan}")
    coders.beads.ended_turn("planner--code", agent_session="planner")
    coders.index()
    [second] = coders.launch(f"#coder:{plan}")

    assert f"%id(code, session=planner, bead={bead})\n" in first
    assert f"%id(1, session=planner, bead={bead})\n" in second


def test_only_a_joined_coder_may_start_in_another_workspace(
    coders: CoderWorld,
) -> None:
    plan = coders.plan(planner=coders.planner())
    segments = ["Say hello", f"#coder:{plan}"]

    bound = bind_plan_coders(segments, {}, submitted="")

    assert bound.segment_envs(None) == [
        None,
        {SASE_AGENT_PINNED_WORKSPACE_FALLBACK: "pool"},
    ]


def test_a_running_planner_without_a_bead_is_not_joined(
    coders: CoderWorld, process: LiveProcess
) -> None:
    coders.beads.turn(
        name="planner", workspace_dir=str(coders.beads.root), **RUNNING, **process()
    )
    coders.index()
    plan = coders.plan(planner="planner")

    assert "sase agent kill -n planner" in _refused(coders, f"#coder:{plan}")


def test_a_plan_without_a_bead_still_joins_its_planner(coders: CoderWorld) -> None:
    plan = coders.plan(planner=coders.planner())

    [prompt] = coders.launch(f"#coder:{plan}")

    assert prompt.startswith(f"{TAG}\n%id(code, session=planner)\n")


def test_a_dismissed_planner_leaves_only_the_bead(coders: CoderWorld) -> None:
    bead = coders.beads.task()
    plan = coders.plan(bead=bead, planner=coders.planner(dismissed=True))

    [prompt] = coders.launch(f"#coder:{plan}")

    assert f"%id(bead={bead})\n" in prompt


def test_a_plan_with_neither_launches_as_before(coders: CoderWorld) -> None:
    plan = coders.plan()

    [prompt] = coders.launch(f"#coder:{plan}")

    assert "%id" not in prompt
    assert TAG not in prompt


def test_a_wait_stays_in_front_of_the_work(coders: CoderWorld) -> None:
    bead = coders.beads.task()
    plan = coders.plan(bead=bead)

    [prompt] = coders.launch(f"%wait:builder #coder:{plan}")

    assert f"%id(bead={bead})\n%wait:builder" in prompt


def test_a_name_is_kept_and_gains_the_bead(coders: CoderWorld) -> None:
    bead = coders.beads.task()
    plan = coders.plan(bead=bead, planner=coders.planner())

    [prompt] = coders.launch(f"+{PROJECT} %id:fixer #coder:{plan}")

    assert f"%id(fixer, bead={bead})" in prompt
    assert prompt.count("%id") == 1


@pytest.mark.parametrize("identity", ["%id(x, bead=proj-zz)", "%id(1, session=boss)"])
def test_a_prompt_that_names_a_bead_or_session_is_left_alone(
    coders: CoderWorld, identity: str
) -> None:
    segment = f"{identity}\n#coder:{coders.plan(bead=coders.beads.task())}"

    assert bind_plan_coders([segment], {}, submitted=segment).segments == [segment]


def test_the_name_of_a_coder_in_code_ties_nothing(coders: CoderWorld) -> None:
    segment = f"Explain `#coder:{coders.plan(bead=coders.beads.task())}`"

    assert not bind_plan_coders([segment], {}, submitted=segment).bound


def test_plan_approve_settles_its_own_launch(coders: CoderWorld) -> None:
    plan = coders.plan(bead=coders.beads.task())

    [prompt] = coders.launch(f"#coder:{plan}", extra_env={"SASE_PLAN": str(plan)})

    assert "%id" not in prompt


# --- Several segments and several agents ---------------------------------------


def test_each_segment_gets_its_own_bead(coders: CoderWorld) -> None:
    beads = [coders.beads.task(), coders.beads.task()]
    planner = coders.planner()
    one, two = (
        coders.plan(name, bead=bead, planner=planner)
        for name, bead in zip(("one", "two"), beads, strict=True)
    )

    plan = plan_launch_slots(f"#coder:{one}\n---\nSay hello\n---\n#coder:{two}")
    prompts = [slot.prompt for slot in plan.slots]

    # One prompt cannot give two agents the session's next name.
    assert f"%id(code, session=planner, bead={beads[0]})" in prompts[0]
    assert "%id" not in prompts[1]
    assert f"%id(bead={beads[1]})" in prompts[2]


def test_two_coders_of_one_plan_are_refused(coders: CoderWorld) -> None:
    bead = coders.beads.task()
    plan = coders.plan(bead=bead)

    refusal = _refused(coders, f"#coder:{plan}\n---\n#coder:{plan}")

    assert f"two agents of this prompt would work on bead {bead}" in refusal


@pytest.mark.parametrize("fan_out", ["%r:2 ", "%{%m:opus | %m:sonnet} "])
def test_a_fan_out_launches_as_before_and_says_so(
    coders: CoderWorld, fan_out: str, capsys: pytest.CaptureFixture[str]
) -> None:
    plan = coders.plan(bead=coders.beads.task())

    prompts = coders.launch(f"{fan_out}#coder:{plan}")

    assert len(prompts) == 2
    assert "bead=" not in "".join(prompts)
    assert capsys.readouterr().err.count("no bead was tied to the launch") == 1


def test_two_plans_in_one_segment_are_not_guessed_at(
    coders: CoderWorld, capsys: pytest.CaptureFixture[str]
) -> None:
    one, two = (coders.plan(name, bead=coders.beads.task()) for name in ("one", "two"))

    [prompt] = coders.launch(f"#coder:{one} #coder:{two}")

    assert "%id" not in prompt
    assert "several plans (one, two)" in capsys.readouterr().err


# --- Refusals ------------------------------------------------------------------


def test_a_wrong_project_is_refused_with_the_right_prompt(coders: CoderWorld) -> None:
    plan = coders.plan(bead=coders.beads.task())

    refusal = _refused(
        coders, f"+{OTHER} %id:hello Say hello\n---\n%auto +{OTHER} #coder:{plan}"
    )

    assert refusal == (
        f"Nothing was started: the plan work belongs to +{PROJECT}, "
        f"but the prompt names +{OTHER}.\n"
        "This prompt starts it in the right project:\n\n"
        f"+{OTHER} %id:hello Say hello\n---\n%auto +{PROJECT} #coder:{plan}"
    )


def test_a_closed_bead_is_refused_with_its_close_reason(coders: CoderWorld) -> None:
    bead = coders.beads.task()
    coders.beads.store.close([bead], reason="Shipped in 1.2")
    plan = coders.plan(bead=bead)

    refusal = _refused(coders, f"#coder:{plan}")

    assert "Close reason: Shipped in 1.2" in refusal
    assert f"sase bead open {bead}" in refusal


def test_a_missing_bead_is_named_and_does_not_stop_the_launch(
    coders: CoderWorld, capsys: pytest.CaptureFixture[str]
) -> None:
    plan = coders.plan(bead=f"{PROJECT}-zz")

    [prompt] = coders.launch(f"#coder:{plan}")

    assert "%id" not in prompt
    assert f"names bead {PROJECT}-zz, which +{PROJECT} does not have" in (
        capsys.readouterr().err
    )


def test_an_epic_plan_points_to_bead_work(coders: CoderWorld) -> None:
    plan = coders.plan(tier="epic")

    assert f"sase bead work {plan}" in _refused(coders, f"#coder:{plan}")


def test_a_plan_that_waits_for_approval_points_to_its_gate(
    coders: CoderWorld, monkeypatch: pytest.MonkeyPatch
) -> None:
    plan = coders.plan(bead=coders.beads.task())
    monkeypatch.setattr(
        "sase.main.plan_pending_diagnosis.gate_history_for_plan",
        lambda _plan: [{"state": "available", "action_data": {}}],
    )
    monkeypatch.setattr("sase.plan_target._pending_proposal", lambda _plan: "work")

    assert "sase plan approve work" in _refused(coders, f"#coder:{plan}")


def test_a_running_agent_keeps_the_bead_of_the_plan(
    coders: CoderWorld, process: LiveProcess
) -> None:
    coders.beads.turn(name="old", **RUNNING, **process())
    coders.index()
    plan = coders.plan(bead=coders.beads.held_bead("old"))

    with pytest.raises(BeadTakeoverRefusedError, match="old is working on it"):
        coders.launch(f"#coder:{plan}")

    assert not coders.launched


def test_joining_the_session_does_not_skip_the_takeover_check(
    coders: CoderWorld, process: LiveProcess
) -> None:
    planner = coders.planner()
    coders.beads.turn(
        name="planner--code", agent_session=planner, **RUNNING, **process()
    )
    coders.index()
    plan = coders.plan(bead=coders.beads.held_bead("planner--code"), planner=planner)

    with pytest.raises(BeadTakeoverRefusedError, match="planner--code"):
        coders.launch(f"#coder:{plan}")


def test_a_dead_agent_loses_the_bead_of_the_plan(coders: CoderWorld) -> None:
    coders.beads.ended_turn("old", outcome="killed")
    coders.index()
    bead = coders.beads.held_bead("old", Status.IN_PROGRESS)

    [prompt] = coders.launch(f"#coder:{coders.plan(bead=bead)}")

    assert f"%id(bead={bead})" in prompt


# --- Typed launches and previews -----------------------------------------------


@pytest.mark.parametrize("reference", ["#coder:{}", "#coder({})"])
def test_a_conditional_launch_gets_the_bead_but_joins_nobody(
    coders: CoderWorld, reference: str
) -> None:
    bead = coders.beads.task()
    plan = coders.plan(bead=bead, planner=coders.planner())
    prompt = f"%if::\n```bash\ntrue\n```\n\n{reference.format(plan)}"

    expanded = expand_prompt_for_typed_launch(f"{prompt}\n---\nSay hello")

    assert expanded.startswith(f"{TAG}\n%id(bead={bead})\n%if::")
    assert "#coder" not in expanded
    assert expanded.endswith("---\nSay hello")


def test_a_conditional_launch_is_refused_like_any_other(coders: CoderWorld) -> None:
    plan = coders.plan(tier="epic")

    with pytest.raises(StartRefusedError, match="sase bead work"):
        expand_prompt_for_typed_launch(f"%if::\n```bash\ntrue\n```\n\n#coder:{plan}")


def test_the_typed_dispatcher_reports_a_refusal(coders: CoderWorld) -> None:
    prompt = f"%if::\n```bash\ntrue\n```\n\n#coder:{coders.plan(tier='epic')}"

    with pytest.raises(LaunchRequestError, match="sase bead work"):
        dispatch_direct_typed_launch(prompt, source_surface="cli")
    with pytest.raises(LaunchRequestError, match="sase bead work"):
        build_preview_plan(prompt)


def test_a_preview_shows_the_bead_and_leaves_the_rest_to_the_launch(
    coders: CoderWorld, process: LiveProcess
) -> None:
    coders.beads.turn(name="old", **RUNNING, **process())
    coders.index()
    bead = coders.beads.held_bead("old")

    planned = plan_launch_slots(f"#coder:{coders.plan(bead=bead)}")

    # Who has the bead is asked at the launch, so nothing may be frozen here.
    assert f"%id(bead={bead})" in planned.slots[0].prompt
    assert planned.workspaces == (f"+{PROJECT}",)
    assert planned.units == ()


def test_notices_reach_the_result_of_the_launch(coders: CoderWorld) -> None:
    segment = f"#coder:{coders.plan(bead=f'{PROJECT}-zz')}"

    with launch_project_scope():
        bind_plan_coders([segment], {}, submitted=segment)
        bind_plan_coders([segment], {}, submitted=segment)
        assert len(launch_notices()) == 1


# --- The shared resolver -------------------------------------------------------


def test_a_committed_copy_resolves_like_the_scratch_plan(coders: CoderWorld) -> None:
    bead = coders.beads.task()
    planner = coders.planner()
    scratch = resolve_plan_target(coders.plan(bead=bead, planner=planner))
    committed = resolve_plan_target(
        coders.plan("copy", bead=bead, planner=planner, project=None)
    )

    for target in (scratch, committed):
        assert (target.project, target.planner) == (PROJECT, planner)
        assert target.bead is not None
        assert (target.bead.id, target.bead.state) == (bead, "open")


def test_an_unreadable_plan_names_nothing(coders: CoderWorld, tmp_path: Path) -> None:
    target = resolve_plan_target(tmp_path / "gone.md")

    assert (target.project, target.planner, target.bead) == (None, None, None)


def test_plan_approve_takes_the_bead_of_a_failed_coder_over(
    coders: CoderWorld,
) -> None:
    from sase.main.plan_direct_approval_placement import resolve_bead, resolve_placement

    planner = coders.planner(dismissed=True)
    coders.beads.ended_turn("planner--code", agent_session=planner)
    coders.index()
    bead = coders.beads.held_bead("planner--code")
    plan = coders.plan(bead=bead, planner=planner)

    placement = resolve_placement(planner, PROJECT, None, recovery=True)

    assert getattr(placement, "mode", None) == "standalone"
    assert resolve_bead(plan, placement, PROJECT) == bead  # type: ignore[arg-type]
    permission = coders.beads.launch(bead)
    assert permission is not None
    assert permission.assignee == "planner--code"
