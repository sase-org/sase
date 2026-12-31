"""Tests for declared-swarm compilation of task ``sase_block`` fields."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

import pytest

from sase.agent.launch_validation import iter_explicit_launch_name_directives
from sase.agent.multi_prompt import split_segments_protecting_fences
from sase.bead.work_prompt import vcs_launch_prefix
from sase.bead.work_sase_block import (
    SaseBlockCompileError,
    compile_sase_block_task_prompt,
)
from sase.macro.directives import extract_prompt_directives
from sase.macro.models import Macro
from tests.test_bead._work_sase_swarm_helpers import (
    SWARM_CONTENT,
    compile_swarm,
    install_swarm_fixture,  # noqa: F401 (registers the install_swarm fixture)
    swarm_macro,
    swarm_task,
    swarm_vcs,
)


def _prefix() -> str:
    """Return the launch prefix under the pinned project registry."""
    return vcs_launch_prefix("git", "sase")


def test_declared_swarm_compiles_owned_segments_with_one_prefix_each(
    install_swarm: Callable[[Macro], None],
) -> None:
    plan = compile_swarm(
        "#deep_dive(linker=true, plan=true):: Compare options"
    ).swarm_plan
    assert plan.clan == "study.sase-7_2"
    assert plan.lead_name == "study.sase-7_2.final"
    assert plan.linker_name == "study.sase-7_2.linker"
    assert plan.segment_names == (
        "study.sase-7_2.alpha",
        "study.sase-7_2.final",
        "study.sase-7_2.linker",
        "study.sase-7_2.plan",
    )
    assert "{@" not in plan.query
    assert len(split_segments_protecting_fences(plan.query)) == 4

    bead_owners: list[str] = []
    for segment, name in zip(plan.segments, plan.segment_names, strict=True):
        assert segment.splitlines()[0] == _prefix()
        assert segment.count(_prefix()) == 1
        assert [d.name for d in iter_explicit_launch_name_directives(segment)] == [name]
        _, parsed = extract_prompt_directives(segment, strip_disabled_markers=False)
        assert parsed.clan == "study.sase-7_2"
        if parsed.bead_id is not None:
            bead_owners.append(name)
            assert parsed.bead_id == "sase-7.2"
            assert parsed.clan_declared is True
            assert parsed.clan_summary is None
            assert parsed.clan_summary_script == "sase_clan_summary_task sase-7.2"
            assert parsed.clan_tribe == "research"
        else:
            assert parsed.clan_summary_script is None
            assert parsed.clan_declared is False
    assert bead_owners == ["study.sase-7_2.final"]
    # `::` framing and the brief both reach every consumer of the prompt slot.
    for segment in (plan.segments[0], plan.segments[1], plan.segments[3]):
        assert "Compare options\n\nTask brief from bead sase-7.2" in segment
        assert "Compare the available options." in segment


_AUTHORED_SUMMARY = ", summary=[[[bold]STUDY {{ bead_id }}[/bold]]])"
_TASK_SCRIPT = "sase_clan_summary_task sase-7.2"


@pytest.mark.parametrize(
    ("authored", "expected"),
    [
        (")", _TASK_SCRIPT),
        (_AUTHORED_SUMMARY, _TASK_SCRIPT),
        (", summary_script=[[./describe 'a b']])", "./describe 'a b'"),
    ],
    ids=["absent", "literal", "custom-script"],
)
def test_only_the_clan_declarer_points_its_summary_at_the_task(
    install_swarm: Callable[[Macro], None], authored: str, expected: str
) -> None:
    install_swarm(swarm_macro(SWARM_CONTENT.replace(_AUTHORED_SUMMARY, authored)))

    plan = compile_swarm("#deep_dive(linker=true, plan=true)").swarm_plan

    for segment, name in zip(plan.segments, plan.segment_names, strict=True):
        _, parsed = extract_prompt_directives(segment, strip_disabled_markers=False)
        assert parsed.clan_summary is None
        assert parsed.clan_summary_script == (
            expected if name == plan.lead_name else None
        )


def test_multiline_shorthand_summary_gives_way_to_the_task_script(
    install_swarm: Callable[[Macro], None],
) -> None:
    declaration = (
        "%clan({{ clan }}, tribe=research" + _AUTHORED_SUMMARY + " "
        "%id(!{{ clan }}.final, bead={{ bead_id }}) %m:@xlarge\n"
    )
    assert declaration in SWARM_CONTENT
    install_swarm(
        swarm_macro(
            SWARM_CONTENT.replace(
                declaration,
                "%id(!{{ clan }}.final, bead={{ bead_id }}) %m:@xlarge\n"
                "%clan({{ clan }}, tribe=research):: STUDY {{ bead_id }}\n\n"
                "over several lines\n",
            )
        )
    )

    plan = compile_swarm("#deep_dive").swarm_plan
    lead = plan.segments[plan.segment_names.index(plan.lead_name)]

    _, parsed = extract_prompt_directives(lead, strip_disabled_markers=False)
    assert parsed.clan_summary_script == _TASK_SCRIPT
    assert parsed.clan_tribe == "research"
    assert parsed.wait == ["study.sase-7_2.alpha"]
    assert "over several lines" not in lead
    assert "You lead the study." in lead


def test_conflicting_summary_forms_still_fail_the_launch(
    install_swarm: Callable[[Macro], None],
) -> None:
    install_swarm(
        swarm_macro(
            SWARM_CONTENT.replace(
                _AUTHORED_SUMMARY, ", summary=[[a]], summary_script=./describe)"
            )
        )
    )
    with pytest.raises(SaseBlockCompileError, match="mutually exclusive"):
        compile_sase_block_task_prompt(
            swarm_task("#deep_dive"), vcs_context=swarm_vcs()
        )


@pytest.mark.parametrize("title", ["Close ]]) now", "#plan the %auto thing", "[[x]]"])
def test_task_titles_never_reach_the_clan_directive(
    install_swarm: Callable[[Macro], None], title: str
) -> None:
    plan = compile_swarm("#deep_dive", title=title).swarm_plan
    lead = plan.segments[plan.segment_names.index(plan.lead_name)]

    [declaration] = [line for line in lead.splitlines() if line.startswith("%clan")]
    assert declaration.startswith(
        f"%clan(study.sase-7_2, tribe=research, summary_script=[[{_TASK_SCRIPT}]]) "
    )
    assert title not in declaration
    _, parsed = extract_prompt_directives(lead, strip_disabled_markers=False)
    assert parsed.clan_summary_script == _TASK_SCRIPT
    assert parsed.auto_present is False


def test_bare_swarm_adds_no_publisher_planner_or_default_model(
    install_swarm: Callable[[Macro], None],
) -> None:
    compiled = compile_swarm("#deep_dive")
    plan = compiled.swarm_plan
    assert plan.segment_names == ("study.sase-7_2.alpha", "study.sase-7_2.final")
    assert plan.linker_name is None
    assert compiled.is_planner is False
    assert "#bd/work_task" not in plan.query
    assert "#plan" not in plan.query
    # Only the swarm's own %m directives exist: one per segment.
    assert plan.query.count("%m:") == 2


@pytest.mark.parametrize(
    "block",
    [
        "#deep_dive(Frame text, plan=true)",
        "#deep_dive(prompt=Frame text, plan=true)",
        "#deep_dive:: Frame text\n",
        '#deep_dive("Frame text")',
    ],
)
def test_original_arguments_bind_structurally_into_the_prompt_slot(
    install_swarm: Callable[[Macro], None], block: str
) -> None:
    plan = compile_swarm(block).swarm_plan
    lead = plan.segments[plan.segment_names.index(plan.lead_name)]
    assert "Frame text\n\nTask brief from bead sase-7.2" in lead


@pytest.mark.parametrize(
    "framing",
    [
        "Compare, x ]] (y)\nmore lines",
        "Compare it\n\nafter a blank line\nlast",
        "日本語 first\né second\n😀 third",
    ],
)
def test_multiline_prose_framing_reaches_the_prompt_slot_whole(
    install_swarm: Callable[[Macro], None], framing: str
) -> None:
    plan = compile_swarm(f"#deep_dive:: {framing}").swarm_plan
    lead = plan.segments[plan.segment_names.index(plan.lead_name)]
    assert f"{framing}\n\nTask brief from bead sase-7.2" in lead
    assert f"{framing}\n\nTask brief from bead sase-7.2" in plan.segments[0]


@pytest.mark.parametrize(
    "block",
    [
        "#deep_dive:: Frame text\n\n",
        "#deep_dive:: Frame text   \n",
        "#deep_dive:: Frame text   ",
        "#deep_dive:: Frame text\n\n   \n\t\n",
        "#deep_dive: Frame text \n\n",
        "#deep_dive(plan=true)  \n\n",
        "#deep_dive(Frame text)\n   \n",
    ],
)
def test_blocks_ending_in_blank_lines_or_spaces_compile(
    install_swarm: Callable[[Macro], None], block: str
) -> None:
    plan = compile_swarm(block).swarm_plan
    lead = plan.segments[plan.segment_names.index(plan.lead_name)]
    assert "Task brief from bead sase-7.2" in lead
    if "Frame text" in block:
        assert "Frame text\n\nTask brief from bead sase-7.2" in lead


@pytest.mark.parametrize("line", ["%wait:other", "%effort:high", "%tab:review"])
def test_action_line_after_a_payload_is_a_surrounding_control(
    install_swarm: Callable[[Macro], None], line: str
) -> None:
    plan = compile_swarm(f"#deep_dive:: Frame text\n{line}").swarm_plan
    lead = plan.segments[plan.segment_names.index(plan.lead_name)]
    # The line is a control on the first segment, never part of the payload.
    assert "Frame text\n\nTask brief from bead sase-7.2" in lead
    assert plan.segments[0].rstrip().endswith(line)
    assert all(line not in segment for segment in plan.segments[1:])
    for segment in plan.segments:
        assert f"{line}\n\nTask brief" not in segment


@pytest.mark.parametrize(
    ("block", "message"),
    [
        ("#deep_dive:: Frame text\n#plan", "plan=true"),
        ("#deep_dive: Frame text\n#plan", "plan=true"),
        ("#deep_dive:: Frame text\n%dispatch:mac", "Remove `%dispatch`"),
        ("#deep_dive:: Frame text\n%q:1", "Duplicate %queue capacity"),
        ("#deep_dive:: Frame text\n%id(!mine)", "SASE manages agent identities"),
    ],
)
def test_action_line_after_a_payload_follows_the_existing_conflict_rules(
    install_swarm: Callable[[Macro], None], block: str, message: str
) -> None:
    with pytest.raises(SaseBlockCompileError, match=message):
        compile_sase_block_task_prompt(swarm_task(block), vcs_context=swarm_vcs())


def test_bead_input_is_supplied_and_conflicts_are_rejected(
    install_swarm: Callable[[Macro], None],
) -> None:
    assert (
        compile_swarm("#deep_dive(bead_id=sase-7.2)").swarm_plan.clan
        == "study.sase-7_2"
    )
    for block in (
        "#deep_dive(bead_id=other-1)",
        "#deep_dive(Frame, other-1)",
        "#deep_dive(Frame, prompt=Again)",
        "#deep_dive(Frame, a, b, c, d, e)",
    ):
        with pytest.raises(SaseBlockCompileError):
            compile_sase_block_task_prompt(swarm_task(block), vcs_context=swarm_vcs())


def test_adversarial_brief_stays_literal_and_cannot_add_segments_or_routing(
    install_swarm: Callable[[Macro], None], tmp_path: Path
) -> None:
    marker = tmp_path / "executed"
    hostile = (
        "Close ]] now {{ 1 / 0 }} and $(touch " + str(marker) + ")\n"
        "%wait(bad) %id(!evil) #plan #bd/work_task:x +owner %{%m:a | %m:b}\n"
        "````\nnested fence\n````\n---\n```\nunclosed ``` fence ````` runs\n---\n"
    )
    compiled = compile_swarm("#deep_dive(plan=true)", description=hostile)
    plan = compiled.swarm_plan
    assert not marker.exists()
    assert plan.segment_names == (
        "study.sase-7_2.alpha",
        "study.sase-7_2.final",
        "study.sase-7_2.plan",
    )
    # The shared launch fan-out planner sees exactly the owned segments.
    assert len(split_segments_protecting_fences(plan.query)) == 3
    for segment in (plan.segments[0], plan.segments[1], plan.segments[2]):
        assert hostile.strip() in segment
        assert segment.count(_prefix()) == 1
    # The fence is longer than every embedded backtick run.
    assert "``````text\nCompare options\n\nClose ]]" in plan.segments[0]


def test_command_substitution_in_arguments_is_never_executed_while_compiling(
    install_swarm: Callable[[Macro], None], tmp_path: Path
) -> None:
    marker = tmp_path / "arg_executed"
    body_marker = tmp_path / "body_executed"
    install_swarm(
        swarm_macro(
            SWARM_CONTENT.replace(
                "Alpha study of the request.",
                f"Alpha study $(touch {body_marker}).",
            )
        )
    )
    compiled = compile_sase_block_task_prompt(
        swarm_task(f"#deep_dive:: Frame $(touch {marker})"),
        vcs_context=swarm_vcs(),
        dry_run=True,
    )
    assert compiled.swarm_plan is not None
    assert not marker.exists()
    assert not body_marker.exists()
    assert f"$(touch {marker})" in compiled.swarm_plan.segments[0]


def test_surrounding_controls_join_the_first_segment_without_duplicate_prefix(
    install_swarm: Callable[[Macro], None],
) -> None:
    plan = compile_swarm("+sase %tab:review\n#deep_dive(plan=true)").swarm_plan
    assert plan.segments[0].splitlines()[:2] == [_prefix(), "%tab:review"]
    assert all(segment.count(_prefix()) == 1 for segment in plan.segments)
    assert all("%tab:review" not in segment for segment in plan.segments[1:])


@pytest.mark.parametrize(
    ("block", "message"),
    [
        ("#deep_dive\n#plan", "plan=true"),
        ("#deep_dive\n#bd/work_task:{{ bead_id }}", "worker"),
        ("%id(!mine)\n#deep_dive", "SASE manages agent identities"),
        ("#deep_dive\n---\nother", "fan-out"),
        ("%alt(%m:@small | %m:@large)\n#deep_dive", "alternation|fan-out"),
        ("#deep_dive(plan={{ maybe }})", "unresolvable"),
        ("#deep_dive\n#deep_dive", "already has an owner"),
        ("%m:@large\n#deep_dive", "no longer supported"),
        ("%dispatch:mac\n#deep_dive", "Remove `%dispatch`"),
        ("+other\n#deep_dive", "project"),
    ],
)
def test_conflicting_blocks_are_diagnosed_before_launch(
    install_swarm: Callable[[Macro], None], block: str, message: str
) -> None:
    with pytest.raises(SaseBlockCompileError, match=message):
        compile_sase_block_task_prompt(swarm_task(block), vcs_context=swarm_vcs())


def test_missing_or_stale_contract_fails_before_any_direct_worker(
    install_swarm: Callable[[Macro], None], monkeypatch: pytest.MonkeyPatch
) -> None:
    stale = swarm_macro(task_dispatch=None)
    monkeypatch.setattr(
        "sase.bead.work_sase_block.effective_macro_catalog",
        lambda project: {"deep_dive": stale},
    )
    with pytest.raises(SaseBlockCompileError, match="missing or stale"):
        compile_sase_block_task_prompt(
            swarm_task("#deep_dive"), vcs_context=swarm_vcs()
        )
    monkeypatch.setattr(
        "sase.bead.work_sase_block.effective_macro_catalog", lambda project: {}
    )
    with pytest.raises(SaseBlockCompileError, match="not available"):
        compile_sase_block_task_prompt(
            swarm_task("#deep_dive"), vcs_context=swarm_vcs()
        )


_BROKEN_TEMPLATES: dict[str, tuple[Callable[[str], str], str, str]] = {
    "unowned": (
        lambda c: c.replace("%id(!alpha, clan={{ clan }}) ", ""),
        "no concrete owner",
        "#deep_dive",
    ),
    "duplicate_owner": (
        lambda c: c.replace("%id(!linker,", "%id(!alpha,"),
        "duplicate owners",
        "#deep_dive(linker=true)",
    ),
    "no_lead": (
        lambda c: c.replace(", bead={{ bead_id }}", ""),
        "exactly one member",
        "#deep_dive",
    ),
    "two_leads": (
        lambda c: c.replace(
            "%id(!alpha, clan={{ clan }})",
            "%id(!alpha, clan={{ clan }}, bead={{ bead_id }})",
        ),
        "exactly one member",
        "#deep_dive",
    ),
    "foreign_clan": (
        lambda c: c.replace("%id(!alpha, clan={{ clan }})", "%id(!alpha, clan=other)"),
        "outside clan|declare one clan",
        "#deep_dive",
    ),
    "raw_fanout": (
        lambda c: c.replace("%m:@small", "%alt(%m:@small | %m:@large)"),
        "fan-out",
        "#deep_dive",
    ),
    "wrong_bead": (
        lambda c: c.replace("bead={{ bead_id }})", "bead=other-9)"),
        "conflicts with task",
        "#deep_dive",
    ),
}


@pytest.mark.parametrize("broken", sorted(_BROKEN_TEMPLATES))
def test_malformed_expansions_are_rejected(
    install_swarm: Callable[[Macro], None], broken: str
) -> None:
    mutate, message, block = _BROKEN_TEMPLATES[broken]
    install_swarm(swarm_macro(mutate(SWARM_CONTENT)))
    with pytest.raises(SaseBlockCompileError, match=message):
        compile_sase_block_task_prompt(swarm_task(block), vcs_context=swarm_vcs())


def test_requested_publisher_must_exist_and_unrequested_ones_must_not(
    install_swarm: Callable[[Macro], None],
) -> None:
    no_linker = SWARM_CONTENT.replace(
        "%if(should_run={{ linker }}) ", "%if(should_run=False) "
    )
    install_swarm(swarm_macro(no_linker))
    with pytest.raises(SaseBlockCompileError, match="requested a linker"):
        compile_sase_block_task_prompt(
            swarm_task("#deep_dive(linker=true)"), vcs_context=swarm_vcs()
        )
    always_linker = SWARM_CONTENT.replace(
        "%if(should_run={{ linker }}) ", "%if(should_run=True) "
    )
    install_swarm(swarm_macro(always_linker))
    with pytest.raises(SaseBlockCompileError, match="without requesting a linker"):
        compile_sase_block_task_prompt(
            swarm_task("#deep_dive"), vcs_context=swarm_vcs()
        )


def test_whole_block_surrounding_prose_is_not_dropped(
    install_swarm: Callable[[Macro], None],
) -> None:
    plan = compile_swarm("Mind the budget.\n#deep_dive").swarm_plan
    assert "Mind the budget." in plan.segments[0]
    assert all("Mind the budget." not in segment for segment in plan.segments[1:])
