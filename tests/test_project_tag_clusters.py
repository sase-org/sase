"""Tag readers and prefix writers treat side-by-side project tags as one unit."""

from __future__ import annotations

from unittest.mock import patch

import pytest

import sase.project_tags.catalog as tag_catalog_module
from sase.project_tags import (
    ProjectTagCatalog,
    ProjectTagError,
    effective_find_vcs_workflow_tag,
    effective_vcs_workflow_tag,
    effective_vcs_workflow_tag_with_catalog,
    expand_project_tags,
    find_project_tag_clusters,
    leading_project_tag_cluster,
    primary_project_tag_text,
    reject_inline_macro_project_tag_clusters,
    rewrite_project_tag_clusters_for_launch,
)
from tests._project_fanout_helpers import patch_fanout_catalog

_BOB_CLI_REF = "#gh:gh_bobs-org__bob-cli"


@pytest.fixture(name="catalog", autouse=True)
def _catalog(monkeypatch: pytest.MonkeyPatch) -> ProjectTagCatalog:
    """Serve the fake catalog to loading and warm-snapshot readers alike."""
    patch_fanout_catalog(monkeypatch)
    catalog = tag_catalog_module.load_project_tag_catalog()
    monkeypatch.setattr(tag_catalog_module, "_CATALOG_CACHE", ("test", catalog))
    return catalog


@pytest.fixture
def _cold_catalog(monkeypatch: pytest.MonkeyPatch) -> None:
    def _fail(*_args: object, **_kwargs: object) -> None:
        raise OSError("catalog unavailable")

    monkeypatch.setattr(tag_catalog_module, "load_project_tag_catalog", _fail)
    monkeypatch.setattr(tag_catalog_module, "_CATALOG_CACHE", None)


# --- Finding -----------------------------------------------------------------


def test_cluster_is_found_without_a_catalog() -> None:
    # Prose comes first, so these tags do not open the prompt.
    assert find_project_tag_clusters("é %auto +bob +sase do x") == ()

    (cluster,) = find_project_tag_clusters("%auto +bob\n+nosuch dö x")
    assert [member.name for member in cluster.members] == ["bob", "nosuch"]
    assert (cluster.start, cluster.end) == (6, 18)
    assert cluster.refs == ()


def test_cluster_members_resolve_to_names_and_refs(catalog: ProjectTagCatalog) -> None:
    (cluster,) = find_project_tag_clusters("+bob +SASE +nosuch do x", catalog)
    assert [member.tag for member in cluster.members] == [
        "+bob-cli",
        "+sase",
        "+nosuch",
    ]
    assert cluster.refs == (_BOB_CLI_REF, "#gh:sase")


def test_leading_cluster_must_open_the_first_segment() -> None:
    assert leading_project_tag_cluster("+bob +sase do x") is not None
    assert leading_project_tag_cluster("---\nname: x\n---\n+bob +sase do") is not None
    assert leading_project_tag_cluster("do x\n---\n+bob +sase do y") is None


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("+bob +sase +home do x", "+bob do x"),
        ("%auto +bob\n+sase do x", "%auto +bob do x"),
        ("+bob +sase x\n---\n+sase +home y", "+bob x\n---\n+sase y"),
        ("+bob do x", "+bob do x"),
        ("do x in +bob +sase", "do x in +bob +sase"),
        ("```\n+bob +sase\n```", "```\n+bob +sase\n```"),
    ],
)
def test_primary_text_keeps_the_first_tag(text: str, expected: str) -> None:
    assert primary_project_tag_text(text) == expected


def test_plain_expansion_keeps_a_cluster_as_typed() -> None:
    """Stored history replays what was typed, and no launch loses a project."""
    text = "+bob-cli +sase do x\n---\n+sase do y"
    assert expand_project_tags(text) == "+bob-cli +sase do x\n---\n#gh:sase do y"


def test_launch_rewrite_uses_the_existing_project_alternation() -> None:
    text = "%auto +bob-cli\n+sase do x"
    rewritten = rewrite_project_tag_clusters_for_launch(text)

    assert rewritten == "%auto %{#gh:gh_bobs-org__bob-cli | #gh:sase} do x"
    assert rewrite_project_tag_clusters_for_launch(rewritten) == rewritten


def test_fanout_planner_accepts_a_typed_cluster() -> None:
    from sase.macro.directives import plan_prompt_fanout_variants

    plan = plan_prompt_fanout_variants("+bob-cli +sase do x")

    assert plan is not None
    assert len(plan.slots) == 2
    assert all("+bob-cli" not in slot.prompt for slot in plan.slots)
    assert all("+sase" not in slot.prompt for slot in plan.slots)
    assert "#gh:gh_bobs-org__bob-cli" in plan.slots[0].prompt
    assert "#gh:sase" in plan.slots[1].prompt


def test_inline_macro_cannot_introduce_a_cluster() -> None:
    from tests._macro_swarm_helpers import xp

    macro = xp("cluster", "+sase +bob do x")
    with pytest.raises(ProjectTagError, match="inline macro expands"):
        reject_inline_macro_project_tag_clusters(
            "#cluster", extra_macros={"cluster": macro}
        )

    from sase.agent.multi_prompt_launch_plan import plan_segment_fanout

    with pytest.raises(ProjectTagError, match="inline macro expands"):
        plan_segment_fanout(
            "#cluster",
            segment_local_macros={"cluster": macro},
            preplanned_fanout_plan=None,
        )


def test_swarm_rewrites_clusters_in_each_project_run() -> None:
    from sase.agent.macro_swarm import expand_macro_swarms_with_metadata
    from tests._macro_swarm_helpers import patch_catalog, xp

    swarm = {"crew": xp("crew", "Do A\n---\nDo B")}
    with patch_catalog(swarm):
        records = expand_macro_swarms_with_metadata(["+bob-cli +sase #crew"])

    assert [record.prompt for record in records] == [
        "#gh:gh_bobs-org__bob-cli Do A",
        "#gh:gh_bobs-org__bob-cli Do B",
        "#gh:sase Do A",
        "#gh:sase Do B",
    ]
    assert records[0].template_group == records[1].template_group
    assert records[2].template_group == records[3].template_group
    assert records[0].template_group != records[2].template_group


# --- Primary project ---------------------------------------------------------


@pytest.mark.parametrize(
    "prompt",
    [
        "+bob-cli +sase do x",
        "%auto +bob-cli\n+sase do x",
        "%m:%{opus | sonnet} +bob-cli +sase do x",
        "%{%m:opus | %m:sonnet} +bob-cli +sase do x",
        "+bob-cli +sase",
    ],
)
def test_first_tag_is_the_prompts_project(prompt: str) -> None:
    assert effective_vcs_workflow_tag(prompt) == f"{_BOB_CLI_REF} "


def test_first_tag_wins_wherever_the_first_cluster_is() -> None:
    prompt = "do x\n---\n+bob-cli +sase do y"
    assert effective_vcs_workflow_tag(prompt) is None
    assert effective_find_vcs_workflow_tag(prompt) == f"{_BOB_CLI_REF} "


def test_unresolved_first_tag_names_no_project(catalog: ProjectTagCatalog) -> None:
    """A later tag must not stand in for a typo."""
    prompt = "+nosuch +sase do x"
    assert effective_vcs_workflow_tag_with_catalog(prompt, catalog) is None


def test_ref_resolution_uses_the_first_tag() -> None:
    from sase.agent.multi_prompt_vcs import extract_vcs_ref
    from sase.integrations._mobile_agent_context import mobile_prompt_vcs_ref
    from sase.turns.followup_launch import _vcs_ref_from_prompt

    expected = ("gh", "gh_bobs-org__bob-cli")
    prompt = "+bob-cli +sase do x"
    assert extract_vcs_ref(prompt) == expected
    assert mobile_prompt_vcs_ref(prompt) == expected
    with pytest.raises(ValueError, match="cannot be sent as a follow-up"):
        _vcs_ref_from_prompt(prompt)


def test_launch_toast_names_the_first_project() -> None:
    from sase.ace.tui.actions.agent_workflow._launch_submit_helpers import (
        launch_toast_label,
    )

    with patch(
        "sase.project_display_names.humanize_cl_name", side_effect=lambda name: name
    ):
        assert launch_toast_label("+sase +bob-cli do x", "stale") == "sase"


# --- Prefix writers ----------------------------------------------------------


@pytest.mark.parametrize(
    ("prompt", "expected"),
    [
        ("+sase do x", "+home do x"),
        ("+sase +bob-cli do x", "+home do x"),
        ("+sase\n+bob-cli\ndo x", "+home\ndo x"),
        ("+sase +bob-cli", "+home "),
        ("%auto +sase +bob-cli do x", "%auto +home do x"),
        (
            "%m:%{opus | sonnet} +sase +bob-cli do x",
            "%m:%{opus | sonnet} +home do x",
        ),
        ("---\nname: x\n---\n+sase +bob-cli do x", "---\nname: x\n---\n+home do x"),
        # Typos are still tags: launch requires them to resolve.
        ("+ssae do x", "+home do x"),
        ("+sase +ssae do x", "+home do x"),
        # A ``#`` ref beside a tag belongs to the same run.
        ("#gh:sase +bob-cli do x", "+home do x"),
        ("+sase #gh:my_pr do x", "+home do x"),
        ("do x in +sase now", "do x in +home now"),
        ("do x #gh:sase now", "do x +home now"),
        ("+sase a\n---\n+bob-cli +sase b\n---\nc", "+home a\n---\n+home b\n---\nc"),
    ],
)
def test_prefix_replaces_the_whole_target(prompt: str, expected: str) -> None:
    from sase.macro import replace_vcs_workflow_tags

    assert replace_vcs_workflow_tags(prompt, "+home") == expected


@pytest.mark.parametrize(
    ("prompt", "expected"),
    [
        ("%{+sase | +bob-cli} do x", "+home do x"),
        ("%{#gh:sase | #gh:bob-cli} do x", "+home do x"),
        ("+sase %{+bob-cli | +home} do x", "+home do x"),
        ("%{old=+sase | new=+bob-cli} do x", "+home do x"),
        ("%{+sase|+bob-cli} do x", "+home do x"),
        ("%alt(+sase, +bob-cli) do x", "+home do x"),
        ("%{a=+sase fix | b= test} x", "%{a=+home fix | b= test} x"),
        (
            "%{%m:opus +sase | %m:sonnet +bob-cli} do x",
            "%{%m:opus +home | %m:sonnet +home} do x",
        ),
        # One branch means "with and without", which is not a project choice.
        ("%{+sase} do x", "%{+home} do x"),
        ("%{fast | slow} do x", "+home %{fast | slow} do x"),
    ],
)
def test_prefix_replaces_project_alternations(prompt: str, expected: str) -> None:
    from sase.macro import replace_vcs_workflow_tags

    assert replace_vcs_workflow_tags(prompt, "+home") == expected


@pytest.mark.parametrize(
    "prompt",
    [
        "do it like `+sase` does",
        "```\n+sase +bob-cli\n```\ndo x",
        "run this:\n```\n#gh:sase do y\n```",
        "fix +nosuch now",
        "see the #git docs",
    ],
)
def test_prefix_leaves_plain_text_alone(prompt: str) -> None:
    from sase.macro import replace_vcs_workflow_tags

    assert replace_vcs_workflow_tags(prompt, "+home") == f"+home {prompt}"


@pytest.mark.parametrize(
    ("prompt", "expected"),
    [
        ("---\nname: x\n---\ndo x", "---\nname: x\n---\n+home do x"),
        ("---\nname: x\n---", "---\nname: x\n---\n+home "),
    ],
)
def test_prefix_goes_after_frontmatter(prompt: str, expected: str) -> None:
    from sase.macro import replace_vcs_workflow_tags

    assert replace_vcs_workflow_tags(prompt, "+home") == expected


def test_second_target_stays_so_launch_can_name_it() -> None:
    """Replacing it too would hide which tag the one-target error is about."""
    from sase.macro import replace_vcs_workflow_tags
    from sase.project_tags import ProjectTagError, validate_project_tags_for_launch

    replaced = replace_vcs_workflow_tags("+sase port it from +bob-cli", "+home")
    assert replaced == "+home port it from +bob-cli"
    with pytest.raises(ProjectTagError, match=r"\+bob-cli"):
        validate_project_tags_for_launch(replaced)


def test_ui_thread_prefix_never_loads_the_catalog(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from sase.macro import replace_vcs_workflow_tags

    def _fail(*_args: object, **_kwargs: object) -> None:
        raise AssertionError("the UI thread must not load the catalog")

    monkeypatch.setattr(tag_catalog_module, "load_project_tag_catalog", _fail)
    monkeypatch.setattr(tag_catalog_module, "_CATALOG_CACHE", None)

    prompt = "+sase +bob-cli do x"
    assert (
        replace_vcs_workflow_tags(prompt, "#gh:my_pr", load_tag_catalog=False)
        == "#gh:my_pr do x"
    )


@pytest.mark.usefixtures("_cold_catalog")
@pytest.mark.parametrize("prompt", ["+bob-cli +sase do x", "%auto +nosuch +sase do x"])
def test_default_and_inherited_refs_never_precede_a_cluster(prompt: str) -> None:
    """Behind a ref the tags would no longer open the prompt, so launch guards
    would read them as plain text.
    """
    from sase.agent._macro_swarm_parsing import prepend_inherited_vcs_ref
    from sase.macro import normalize_default_vcs_workflow
    from sase.macro._parsing import inherit_vcs_workflow_tag

    assert normalize_default_vcs_workflow(prompt) == prompt
    assert inherit_vcs_workflow_tag(prompt, "#gh:widgets") == prompt
    assert prepend_inherited_vcs_ref([prompt], "#gh:widgets") == [prompt]


@pytest.mark.parametrize(
    "prompt",
    [
        "%{+bob-cli|+sase} do x",
        "%{old=+bob-cli | new=+sase} do x",
        "%{old=#gh:my_pr | new=b} do x",
        "%{#gh:my_pr|b} do x",
        "%alt(+bob-cli, +sase) do x",
        "%{go %{a=+bob-cli | b} | c} do x",
    ],
)
def test_default_and_inherited_refs_never_join_a_target_in_a_branch(
    prompt: str,
) -> None:
    from sase.agent._macro_swarm_parsing import prepend_inherited_vcs_ref
    from sase.macro import normalize_default_vcs_workflow
    from sase.macro._parsing import inherit_vcs_workflow_tag

    assert normalize_default_vcs_workflow(prompt) == prompt
    assert inherit_vcs_workflow_tag(prompt, "#gh:widgets") == prompt
    assert prepend_inherited_vcs_ref([prompt], "#gh:widgets") == [prompt]


def test_swarm_segment_keeps_its_own_tag() -> None:
    from sase.agent._macro_swarm_parsing import prepend_inherited_vcs_ref

    assert prepend_inherited_vcs_ref(["+sase a", "b"], "#gh:widgets") == [
        "+sase a",
        "#gh:widgets b",
    ]


def test_inherited_ref_is_not_inserted_into_a_model_alternation() -> None:
    from sase.macro import normalize_default_vcs_workflow
    from sase.macro._parsing import inherit_vcs_workflow_tag

    prompt = "%m:%{opus | sonnet} do x"
    expected = "%m:%{opus | sonnet} #gh:widgets do x"
    assert inherit_vcs_workflow_tag(prompt, "#gh:widgets") == expected
    # Each branch of a whole group is its own agent, so the ref goes outside.
    assert (
        inherit_vcs_workflow_tag("%{%m:opus | %m:sonnet} do x", "#gh:widgets")
        == "#gh:widgets %{%m:opus | %m:sonnet} do x"
    )
    assert normalize_default_vcs_workflow(f"{prompt[:-5]}") == (
        "#git:home %m:%{opus | sonnet}"
    )


@pytest.mark.parametrize(
    ("prompt", "expected"),
    [
        ("+sase +bob-cli do x", "#gh:widgets do x"),
        ("%auto\n+sase do x", "%auto\n#gh:widgets do x"),
        ("do x", "#gh:widgets\ndo x"),
    ],
)
def test_chop_workspace_replaces_prompt_tags(prompt: str, expected: str) -> None:
    from sase.axe._chop_typed_admission_dispatch import _qualify_prompt_with_workspace

    assert _qualify_prompt_with_workspace(prompt, "#gh:widgets") == expected


def test_composed_prompts_hold_at_most_one_project() -> None:
    """User text these launches embed never joins the tag in front of it."""
    from sase.ace.tui.models.stranded_resolve import stranded_continue_prompt
    from sase.main.plan_direct_approval_prompt import compose_coder_prompt

    prompts = [
        compose_coder_prompt(
            project_tag="+sase",
            model_directive="opus",
            plan_argument="plan.md",
            extra_prompt="+bob-cli has the same bug",
            wait=None,
            bead=None,
            placement=_fresh_placement(),
        ),
        stranded_continue_prompt(
            leaf_id="sase-1.2", last_turn="worker", cause="failed", vcs_tag="+sase "
        ),
    ]
    for prompt in prompts:
        assert prompt.startswith("+sase ")
        assert find_project_tag_clusters(prompt) == ()


def _fresh_placement() -> object:
    from types import SimpleNamespace

    return SimpleNamespace(mode="fresh", parent=None, suffix=None)


def test_humanized_refs_side_by_side_stay_refs() -> None:
    """Such a prompt runs one agent; as tags it would run one per project."""
    from sase.project_aliases import humanize_project_refs_in_prompt

    names = {"gh_bobs-org__bob-cli": "bob-cli", "sase": "sase"}
    assert (
        humanize_project_refs_in_prompt(f"{_BOB_CLI_REF} #gh:sase do x", names)
        == "#gh:bob-cli #gh:sase do x"
    )
    assert (
        humanize_project_refs_in_prompt(
            f"+sase +bob-cli a\n---\n{_BOB_CLI_REF} b", names
        )
        == "+sase +bob-cli a\n---\n+bob-cli b"
    )


# --- Recents -----------------------------------------------------------------


@pytest.mark.parametrize("surface", ["submit", "launched"])
@pytest.mark.parametrize(
    ("prompt", "expected"),
    [
        ("+bob-cli +sase do x", ["#gh:sase", _BOB_CLI_REF]),
        ("%{%m:opus | %m:sonnet} +bob +sase do x", ["#gh:sase", _BOB_CLI_REF]),
        ("#gh:sase do x", ["#gh:sase"]),
        ("do x", []),
    ],
)
def test_recents_record_every_project_first_tag_last(
    monkeypatch: pytest.MonkeyPatch, surface: str, prompt: str, expected: list[str]
) -> None:
    """The MRU head is the current project, so the first tag is recorded last."""
    from sase.ace.tui.actions.agent_workflow._launch_submit_helpers import (
        record_submit_time_vcs_replay,
    )
    from sase.main.query_handler._launch_vcs_mru import record_launched_vcs_macro_usage

    recorded: list[str] = []
    monkeypatch.setattr(
        "sase.history.vcs_macro_mru.record_vcs_macro_usage", recorded.append
    )
    if surface == "submit":
        record_submit_time_vcs_replay(prompt)
    else:
        record_launched_vcs_macro_usage(prompt)
    assert recorded == expected
