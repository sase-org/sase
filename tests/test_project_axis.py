"""Tests for running a whole prompt once per project before other expansion."""

from __future__ import annotations

import re
from unittest.mock import MagicMock

import pytest

from sase.agent.launch_cwd_common import LaunchHistoryRecorder
from sase.agent.launch_cwd_fanout import launch_repeat_branch_if_applicable
from sase.agent.launch_request_planning import (
    build_preview_plan,
    expand_prompt_for_typed_launch,
    prepare_typed_launch_plan,
)
from sase.agent.macro_swarm import expand_macro_swarms_with_metadata
from sase.agent.project_axis import split_segment_by_project
from sase.macro._exceptions import DirectiveError
from sase.macro._parsing import normalize_default_vcs_workflow_segment
from sase.macro.models import InputArg, InputType, Macro
from tests._macro_swarm_helpers import patch_catalog, xp
from tests._project_fanout_helpers import patch_fanout_catalog

BOB = "#gh:gh_bobs-org__bob-cli"
SASE = "#gh:sase"


@pytest.fixture(autouse=True)
def catalog_loads(monkeypatch: pytest.MonkeyPatch) -> list[None]:
    return patch_fanout_catalog(monkeypatch)


# --- Finding the axis ----------------------------------------------------------


@pytest.mark.parametrize(
    ("segment", "expected"),
    [
        (
            "%{+bob-cli | +sase} do x",
            [f"{BOB} do x", f"{SASE} do x"],
        ),
        (
            "%auto %m:%{opus | sonnet}\n\n%{+bob-cli | +sase}\ndo x",
            [
                f"%auto %m:%{{opus | sonnet}}\n\n{BOB}\ndo x",
                f"%auto %m:%{{opus | sonnet}}\n\n{SASE}\ndo x",
            ],
        ),
        (
            "%{%m:opus | %m:sonnet} %{+bob-cli | +sase} do x",
            [
                f"%{{%m:opus | %m:sonnet}} {BOB} do x",
                f"%{{%m:opus | %m:sonnet}} {SASE} do x",
            ],
        ),
        (
            "%if::\n```bash\ntest -f x\n```\n%{+bob-cli | +sase} do x",
            [
                f"%if::\n```bash\ntest -f x\n```\n{BOB} do x",
                f"%if::\n```bash\ntest -f x\n```\n{SASE} do x",
            ],
        ),
        (
            "%{%{+bob-cli | +home} | #gh:my_pr} do x",
            [f"{BOB} do x", "#git:home do x", "#gh:my_pr do x"],
        ),
    ],
    ids=["plain", "after-directives", "after-a-group", "after-a-fence", "nested"],
)
def test_split_gives_one_copy_per_project(segment: str, expected: list[str]) -> None:
    assert split_segment_by_project(segment) == expected


@pytest.mark.parametrize(
    "segment",
    [
        "do x",
        "+sase do x",
        "%{fast | slow} do x",
        "port %{+bob-cli | +sase} do x",
        "%{+bob-cli fix | +sase test} x",
        "%{+bob-cli} do x",
        "%{+bob-cli | } do x",
        "%m:%{+bob-cli | +sase} do x",
        "`%{+bob-cli | +sase}` do x",
    ],
)
def test_other_prompts_have_no_project_axis(segment: str) -> None:
    assert split_segment_by_project(segment) is None


def test_prompts_without_targets_never_load_the_catalog(
    catalog_loads: list[None],
) -> None:
    assert split_segment_by_project("%{fast | slow} do x") is None
    assert catalog_loads == []


def test_alternations_sharing_branch_names_follow_the_project() -> None:
    """Named branches vary together, and must still do so after the split."""
    assert split_segment_by_project(
        "%{old=+bob-cli | new=+sase} run %alt(new=uv, old=pip) %{a | b}"
    ) == [f"{BOB} run pip %{{a | b}}", f"{SASE} run uv %{{a | b}}"]


@pytest.mark.parametrize(
    ("segment", "expected"),
    [
        (
            "%id:audit %{+bob-cli | +sase} x",
            ["%id:audit.bob_cli", "%id:audit.sase"],
        ),
        (
            "%{+bob-cli | +sase} %i(audit, tribe=ops) x",
            ["%id(audit.bob_cli, tribe=ops)", "%id(audit.sase, tribe=ops)"],
        ),
        (
            "%id:audit %{old=+bob-cli | new=+sase} x",
            ["%id:audit.old", "%id:audit.new"],
        ),
        (
            "%id:audit %{+bob-cli | #gh:my_pr} x",
            ["%id:audit.1", "%id:audit.2"],
        ),
        ("%id(tribe=ops) %{+bob-cli | +sase} x", ["%id(tribe=ops)"] * 2),
    ],
    ids=["colon", "keywords", "named-branches", "patch-numbers", "auto-named"],
)
def test_split_names_explicit_agents_by_project(
    segment: str, expected: list[str]
) -> None:
    copies = split_segment_by_project(segment)

    assert copies is not None
    ids = [re.findall(r"%id(?::\S+|\([^)]*\))", copy) for copy in copies]
    assert ids == [[name] for name in expected]


def test_split_names_every_branch_that_names_an_agent() -> None:
    copies = split_segment_by_project(
        "%{%id:a %m:opus | %id:b %m:sonnet} %{+bob-cli | +sase} see `%id:c`"
    )

    assert copies == [
        f"%{{%id:a.bob_cli %m:opus | %id:b.bob_cli %m:sonnet}} {BOB} see `%id:c`",
        f"%{{%id:a.sase %m:opus | %id:b.sase %m:sonnet}} {SASE} see `%id:c`",
    ]


# --- Macro swarms --------------------------------------------------------------

_CREW = xp(
    "crew",
    "%clan:crew.{@c} %id:crew.{@c}.plan Plan {{ task }}\n"
    "---\n"
    "%id(build, clan=crew.{@c}) %wait:crew.{@c}.plan Build {{ task }}\n"
    "---\n"
    "%id(test, clan=crew.{@c}) %wait:crew.{@c}.build Test {{ task }}",
    inputs=[InputArg(name="task", type=InputType.TEXT)],
)


def _expand(prompt: str, *macros: Macro) -> list[tuple[str, str | None]]:
    from sase.project_aliases import canonicalize_project_aliases_in_prompt

    with patch_catalog({macro.name: macro for macro in (_CREW, *macros)}):
        records = expand_macro_swarms_with_metadata(
            [canonicalize_project_aliases_in_prompt(prompt)]
        )
    return [
        (normalize_default_vcs_workflow_segment(record.prompt), record.template_group)
        for record in records
    ]


def _projects(expanded: list[tuple[str, str | None]]) -> list[str]:
    refs = [re.findall(r"#(?:gh|git):\S+", prompt) for prompt, _group in expanded]
    assert all(len(found) == 1 for found in refs), refs
    return [found[0] for found in refs]


def test_swarm_runs_completely_in_each_project() -> None:
    """Regression: every agent after the first used to run in home."""
    expanded = _expand("%{+bob-cli | +sase} #crew: the login page")

    assert _projects(expanded) == [BOB] * 3 + [SASE] * 3
    groups = [group for _prompt, group in expanded]
    assert len(set(groups[:3])) == len(set(groups[3:])) == 1
    assert groups[0] != groups[3]


def test_each_project_swarm_has_its_own_clan() -> None:
    prompts = [prompt for prompt, _group in _expand("%{+bob-cli | +sase} #crew: x")]

    keys = [set(re.findall(r"\{@[^}]+\}", prompt)) for prompt in prompts]
    first, second = set().union(*keys[:3]), set().union(*keys[3:])
    assert len(first) == len(second) == 1
    assert first != second


def test_split_swarm_matches_one_launch_per_project() -> None:
    def normalized(prompt: str) -> list[str]:
        return [re.sub(r"\{@[^}]+\}", "{@}", text) for text, _group in _expand(prompt)]

    assert normalized("%{+bob-cli | +sase} #crew: x") == [
        *normalized("+bob-cli #crew: x"),
        *normalized("+sase #crew: x"),
    ]


def test_every_embedded_swarm_runs_in_each_project() -> None:
    pair = xp("pair", "one\n---\ntwo")

    expanded = _expand("%{+bob-cli | +sase} Review #pair then #crew: x", pair)

    assert _projects(expanded) == [BOB] * 5 + [SASE] * 5


def test_axis_inside_a_swarm_body_splits_the_nested_swarm() -> None:
    outer = xp("outer", "Survey\n---\n%{+bob-cli | +sase} #crew: x")

    expanded = _expand("#outer", outer)

    assert _projects(expanded) == ["#git:home"] + [BOB] * 3 + [SASE] * 3
    assert len({group for _prompt, group in expanded}) == 3


def test_swarm_after_a_model_alternation_stays_in_its_project() -> None:
    expanded = _expand("%m:%{opus | sonnet} %{+bob-cli | +sase} #crew: x")

    assert _projects(expanded) == [BOB] * 3 + [SASE] * 3
    assert [prompt.startswith("%m:%{opus | sonnet} ") for prompt, _ in expanded] == (
        [True, False, False] * 2
    )


def test_inherited_project_goes_after_alternations_and_owned_fences() -> None:
    fence = "```bash\ntest -f x\n```"
    crew = xp(
        "mixed", f"one\n---\n%m:%{{opus | sonnet}} two\n---\n%if::\n{fence}\nthree"
    )

    expanded = _expand("+sase #mixed", crew)

    assert [prompt for prompt, _group in expanded] == [
        f"{SASE} one",
        f"%m:%{{opus | sonnet}} {SASE} two",
        f"%if::\n{fence}\n{SASE} three",
    ]


@pytest.mark.parametrize(
    ("prompt", "message"),
    [
        ("%wait %{+bob-cli | +sase} #crew: x", "%wait:<name>"),
        ("%{+bob-cli | +sase} #fork #crew: x", "#fork:<name>"),
        ("%{+bob-cli | +sase} #chained", "%wait:<name>"),
    ],
    ids=["typed-wait", "typed-fork", "swarm-body-wait"],
)
def test_split_swarm_rejects_a_bare_reference_to_the_previous_agent(
    prompt: str, message: str
) -> None:
    chained = xp("chained", "%wait one\n---\ntwo")

    with pytest.raises(DirectiveError, match=re.escape(message)):
        _expand(prompt, chained)


def test_unsplit_swarm_keeps_its_bare_wait() -> None:
    expanded = _expand("%wait +sase #crew: x")

    assert _projects(expanded) == [SASE] * 3
    assert expanded[0][0].startswith("%wait ")


def test_later_swarm_agents_may_wait_for_the_previous_one() -> None:
    chained = xp("chained", "one\n---\n%wait two")

    expanded = _expand("%{+bob-cli | +sase} #chained", chained)

    assert _projects(expanded) == [BOB] * 2 + [SASE] * 2


def test_approval_preview_shows_every_agent_of_every_project() -> None:
    with patch_catalog({"crew": _CREW}):
        plan = build_preview_plan("%{+bob-cli | +sase} #crew: x")

    assert _projects([(slot.prompt, None) for slot in plan.slots]) == (
        [BOB] * 3 + [SASE] * 3
    )


# --- Repeat chains -------------------------------------------------------------


def _launch_repeat(
    query: str, monkeypatch: pytest.MonkeyPatch
) -> tuple[list[str], MagicMock]:
    """Launch *query* through the repeat branch, returning each slot prompt."""
    from sase.project_aliases import canonicalize_project_aliases_in_prompt

    launched: list[str] = []
    timestamps: list[str] = []

    def _recursive_launch(prompt: str, *, timestamp: str, **_kwargs: object) -> list:
        launched.append(prompt)
        timestamps.append(timestamp)
        return [MagicMock()]

    recorder = MagicMock(spec=LaunchHistoryRecorder)
    results = launch_repeat_branch_if_applicable(
        canonicalize_project_aliases_in_prompt(query),
        extra_env=None,
        recursive_launch=_recursive_launch,
        recorder=recorder,
    )
    assert results is not None
    assert len(results) == len(launched) == len(set(timestamps))
    recorder.record_submitted.assert_called_once_with()
    return launched, recorder


def _chain(prompt: str) -> tuple[str, list[str], str]:
    """Return a slot's ``(name, waits, project)``."""
    name = re.search(r"%i:(\S+)", prompt)
    project = re.search(r"#(?:gh|git):\S+", prompt)
    assert name is not None and project is not None
    return name.group(1), re.findall(r"%wait:(\S+)", prompt), project.group(0)


def test_repeat_chains_wait_only_within_their_project(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    launched, _recorder = _launch_repeat(
        "%r:2 %id:audit %{+bob-cli | +sase} do x", monkeypatch
    )

    assert [_chain(prompt) for prompt in launched] == [
        ("audit.bob_cli.1", [], BOB),
        ("audit.bob_cli.2", ["audit.bob_cli.1"], BOB),
        ("audit.sase.1", [], SASE),
        ("audit.sase.2", ["audit.sase.1"], SASE),
    ]


@pytest.mark.parametrize(
    "target",
    ["", "%wait:builder", "#fork:builder"],
    ids=["auto", "wait-derived", "fork-derived"],
)
def test_generated_repeat_names_never_collide_between_projects(
    target: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Both chains are named before either one starts and claims its names."""
    launched, _recorder = _launch_repeat(
        f"%r:2 %{{+bob-cli | +sase}} {target} do x", monkeypatch
    )

    chains = [_chain(prompt) for prompt in launched]
    names = [name for name, _waits, _project in chains]
    assert len(set(names)) == 4
    assert [project for _name, _waits, project in chains] == [BOB] * 2 + [SASE] * 2
    assert names[0] in chains[1][1] and names[2] in chains[3][1]
    assert not {names[0], names[1]} & set(chains[2][1] + chains[3][1])


def test_repeat_rejects_a_bare_wait_before_launching_anything() -> None:
    recursive_launch = MagicMock()
    recorder = MagicMock(spec=LaunchHistoryRecorder)

    with pytest.raises(DirectiveError, match="runs once per project"):
        launch_repeat_branch_if_applicable(
            f"%r:2 %wait %{{{BOB} | {SASE}}} do x",
            extra_env=None,
            recursive_launch=recursive_launch,
            recorder=recorder,
        )

    recursive_launch.assert_not_called()
    recorder.record_failed.assert_called_once_with()


# --- Typed units ---------------------------------------------------------------


def test_typed_proc_becomes_one_unit_per_project() -> None:
    expanded = expand_prompt_for_typed_launch(
        '%id:check %{+bob-cli | +sase} %proc("just check")'
    )

    assert expanded.split("\n---\n") == [
        f'%id:check.bob_cli {BOB} %proc("just check")',
        f'%id:check.sase {SASE} %proc("just check")',
    ]
    plan = prepare_typed_launch_plan(expanded, selected_project="gh_bobs-org__bob-cli")
    assert [unit["payload"]["kind"] for unit in plan["units"]] == ["proc", "proc"]


def test_typed_condition_becomes_one_unit_per_project() -> None:
    fence = "```bash\ntest -f x\n```"

    expanded = expand_prompt_for_typed_launch(
        f"%if::\n{fence}\n%{{+bob-cli | +sase}} do x"
    )

    plan = prepare_typed_launch_plan(expanded, selected_project="gh_bobs-org__bob-cli")
    assert [
        (unit["payload"]["workspace_reference"], unit["condition"]["code"]["source"])
        for unit in plan["units"]
    ] == [(BOB, "test -f x\n"), (SASE, "test -f x\n")]


def test_untyped_segments_keep_their_axis_in_typed_expansion() -> None:
    """Their agents still share one base name and one predecessor."""
    expanded = expand_prompt_for_typed_launch(
        '%proc("just check")\n---\n%wait %{+bob-cli | +sase} do x'
    )

    assert expanded.split("\n---\n")[1:] == [f"%wait %{{{BOB} | {SASE}}} do x"]


def test_typed_split_rejects_a_bare_wait() -> None:
    with pytest.raises(DirectiveError, match="%wait:<name>"):
        expand_prompt_for_typed_launch(
            'do x\n---\n%wait %{+bob-cli | +sase} %proc("just check")'
        )


def test_bare_wait_after_project_split_typed_proc_waits_for_every_unit() -> None:
    expanded = expand_prompt_for_typed_launch(
        '%{+bob-cli | +sase} %proc("just check")\n---\n%wait\nSummarize'
    )

    plan = prepare_typed_launch_plan(expanded, selected_project="gh_bobs-org__bob-cli")
    assert [unit["logical_id"] for unit in plan["units"]] == [
        "unit-1",
        "unit-2",
        "unit-3",
    ]
    assert [wait["logical_id"] for wait in plan["units"][2]["waits"]] == [
        "unit-1",
        "unit-2",
    ]


def test_bare_wait_after_project_split_typed_condition_waits_for_every_unit() -> None:
    fence = "```bash\ntest -f x\n```"
    expanded = expand_prompt_for_typed_launch(
        f"%if::\n{fence}\n%{{+bob-cli | +sase}} Fix\n---\n%wait\nSummarize"
    )

    plan = prepare_typed_launch_plan(expanded, selected_project="gh_bobs-org__bob-cli")
    assert [wait["logical_id"] for wait in plan["units"][2]["waits"]] == [
        "unit-1",
        "unit-2",
    ]


def test_bare_wait_after_project_split_survives_static_if_omission() -> None:
    expanded = expand_prompt_for_typed_launch(
        '%{+bob-cli | +sase} %proc("just check")\n'
        "---\n"
        "%if(should_run=false)\nSkipped\n"
        "---\n"
        "%wait\nSummarize"
    )

    plan = prepare_typed_launch_plan(expanded, selected_project="gh_bobs-org__bob-cli")
    assert [unit["logical_id"] for unit in plan["units"]] == [
        "unit-1",
        "unit-2",
        "unit-3",
    ]
    assert [wait["logical_id"] for wait in plan["units"][2]["waits"]] == [
        "unit-1",
        "unit-2",
    ]


def test_bare_wait_after_project_split_swarm_in_typed_launch_covers_all_units() -> None:
    chained = xp("chained", "one\n---\n%wait two")
    with patch_catalog({"chained": chained}):
        expanded = expand_prompt_for_typed_launch(
            '%{+bob-cli | +sase} #chained\n---\n%wait\n%proc("just check")'
        )

    plan = prepare_typed_launch_plan(expanded, selected_project="gh_bobs-org__bob-cli")
    assert [unit["logical_id"] for unit in plan["units"]] == [
        "unit-1",
        "unit-2",
        "unit-3",
        "unit-4",
        "unit-5",
    ]
    assert [wait["logical_id"] for wait in plan["units"][1]["waits"]] == ["unit-1"]
    assert [wait["logical_id"] for wait in plan["units"][3]["waits"]] == ["unit-3"]
    assert [wait["logical_id"] for wait in plan["units"][4]["waits"]] == [
        "unit-1",
        "unit-2",
        "unit-3",
        "unit-4",
    ]


def test_explicit_wait_after_project_split_typed_proc_is_left_alone() -> None:
    proc_wait_expanded = expand_prompt_for_typed_launch(
        '%id:chk %{+bob-cli | +sase} %proc("just check")\n'
        "---\n"
        "%wait(proc=chk.bob_cli)\nSummarize"
    )
    proc_wait_plan = prepare_typed_launch_plan(
        proc_wait_expanded, selected_project="gh_bobs-org__bob-cli"
    )
    assert [wait["logical_id"] for wait in proc_wait_plan["units"][2]["waits"]] == [
        "unit-1"
    ]

    agent_wait_expanded = expand_prompt_for_typed_launch(
        '%id:chk %{+bob-cli | +sase} %proc("just check")\n---\n%wait:other\nSummarize'
    )
    agent_wait_plan = prepare_typed_launch_plan(
        agent_wait_expanded, selected_project="gh_bobs-org__bob-cli"
    )
    assert agent_wait_plan["units"][2]["waits"] == [{"kind": "agent", "name": "other"}]
