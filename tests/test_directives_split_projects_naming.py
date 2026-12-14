"""Tests for naming fan-out children by the project each one launches in."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import replace

import pytest

from sase.macro.directives import plan_prompt_fanout_variants
from sase.project_aliases import canonicalize_project_aliases_in_prompt
from sase.project_tags import ProjectTagCatalog, build_targets
from sase.workspace_provider._hookspec import WorkflowMetadata
from tests._project_tags_helpers import make_project_record
from tests._workspace_provider_helpers import _patch_workflow_metadata, git_metadata

_WORKFLOW_TYPES = {
    "sase": "gh",
    "gh_bobs-org__bob-cli": "gh",
    "gh_acme__widgets": "gh",
    "bob_cli": "git",
    "home": "git",
}


def _git_and_gh_metadata() -> tuple[WorkflowMetadata, ...]:
    return git_metadata() + (
        WorkflowMetadata(
            workflow_type="gh",
            ref_pattern=r"(?:^|(?<=\s))#gh(?:[_:]([a-zA-Z0-9_./-]+)|\(([^)]+)\))",
            display_name="GitHub",
            pre_allocated_env_prefix="SASE_GH",
        ),
    )


def _catalog() -> ProjectTagCatalog:
    """Projects whose directory keys differ from their names."""
    records = [
        make_project_record("sase"),
        make_project_record(
            "gh_bobs-org__bob-cli", display_name="bob-cli", aliases=["bob"]
        ),
        replace(
            make_project_record("gh_acme__widgets", display_name="widgets"),
            workspace_dir="/tmp/github/acme/widgets/",
        ),
        # Same agent-name suffix as ``bob-cli``.
        make_project_record("bob_cli"),
        make_project_record("home", system_managed=True),
    ]
    types_by_file = {
        record.project_file: _WORKFLOW_TYPES[record.project_name] for record in records
    }
    return ProjectTagCatalog(
        targets=tuple(
            build_targets(
                records,
                detect_workflow_type=types_by_file.__getitem__,
                get_display_name=str,
            )
        )
    )


@pytest.fixture(autouse=True)
def catalog_loads(monkeypatch: pytest.MonkeyPatch) -> list[None]:
    """Serve the fake catalog, recording one entry per load."""
    _patch_workflow_metadata(monkeypatch, _git_and_gh_metadata)
    catalog = _catalog()
    loads: list[None] = []

    def _load(*_args: object, **_kwargs: object) -> ProjectTagCatalog:
        loads.append(None)
        return catalog

    monkeypatch.setattr("sase.project_tags.catalog.load_project_tag_catalog", _load)
    return loads


def _names(prompt: str) -> list[str]:
    plan = plan_prompt_fanout_variants(prompt)
    assert plan is not None
    first_lines = [slot.prompt.splitlines()[0] for slot in plan.slots]
    assert all(line.startswith("%id:") for line in first_lines)
    return [line.removeprefix("%id:") for line in first_lines]


def _as_typed(prompt: str) -> str:
    return prompt


@pytest.mark.parametrize(
    "spelling",
    [_as_typed, canonicalize_project_aliases_in_prompt],
    ids=["tags", "canonical-refs"],
)
def test_project_branches_name_agents_by_project(
    spelling: Callable[[str], str],
) -> None:
    """Both spellings of a project ref give its name, not its directory key."""
    prompt = spelling("%id:audit %{+bob-cli | +sase} do x")

    assert _names(prompt) == ["audit.bob_cli", "audit.sase"]


@pytest.mark.parametrize(
    ("refs", "expected"),
    [
        ("+BOB | +home", ["audit.bob_cli", "audit.home"]),
        ("#gh:acme/widgets | #gh(sase)", ["audit.widgets", "audit.sase"]),
        ("#gh_widgets | #gh!!:sase", ["audit.widgets", "audit.sase"]),
        ("+sase fix it | +bob-cli test it", ["audit.sase", "audit.bob_cli"]),
    ],
)
def test_every_project_ref_spelling_names_its_project(
    refs: str, expected: list[str]
) -> None:
    assert _names(f"%id:audit %{{{refs}}} do x") == expected


def test_project_branches_share_a_generated_base() -> None:
    assert _names("%{+bob-cli | +sase} do x") == ["@.bob_cli", "@.sase"]


def test_project_names_keep_id_keyword_arguments() -> None:
    plan = plan_prompt_fanout_variants("%id(audit, tribe=ops) %{+bob-cli | +sase} do x")

    assert plan is not None
    assert [slot.prompt.splitlines()[0] for slot in plan.slots] == [
        "%id(audit.bob_cli, tribe=ops)",
        "%id(audit.sase, tribe=ops)",
    ]


@pytest.mark.parametrize(
    ("prompt", "expected"),
    [
        (
            "%id:audit %m:%{opus | sonnet} %{+bob-cli | +sase} do x",
            [
                "audit.cld_opus.bob_cli",
                "audit.cld_opus.sase",
                "audit.cld_sonnet.bob_cli",
                "audit.cld_sonnet.sase",
            ],
        ),
        (
            "%id:audit %{+bob-cli | +sase} %{%m:opus | %m:sonnet} do x",
            [
                "audit.bob_cli.cld_opus",
                "audit.bob_cli.cld_sonnet",
                "audit.sase.cld_opus",
                "audit.sase.cld_sonnet",
            ],
        ),
        (
            "%id:audit %{fast | slow} %{+bob-cli | +sase} do x",
            [
                "audit.1.bob_cli",
                "audit.1.sase",
                "audit.2.bob_cli",
                "audit.2.sase",
            ],
        ),
    ],
    ids=["model-first", "project-first", "plain-axis"],
)
def test_project_names_compose_with_other_axes_in_source_order(
    prompt: str, expected: list[str]
) -> None:
    assert _names(prompt) == expected


def test_branch_setting_project_and_model_keeps_the_model_suffix() -> None:
    assert _names("%id:audit %{+bob-cli %m:opus | +sase %m:sonnet} do x") == [
        "audit.cld_opus",
        "audit.cld_sonnet",
    ]


def test_one_model_inside_project_branches_still_names_by_project() -> None:
    """A model is no axis unless two branches differ in it."""
    assert _names("%id:audit %{+bob-cli %m:opus | +sase} do x") == [
        "audit.bob_cli",
        "audit.sase",
    ]


@pytest.mark.parametrize(
    ("prompt", "expected"),
    [
        ("%{old=+bob-cli | new=+sase} do x", ["audit.old", "audit.new"]),
        ("%{old=+bob-cli | +sase} do x", ["audit.old", "audit.sase"]),
        (
            "%{sec=check | perf=time} %{+bob-cli | +sase} it",
            [
                "audit.sec.bob_cli",
                "audit.sec.sase",
                "audit.perf.bob_cli",
                "audit.perf.sase",
            ],
        ),
    ],
    ids=["named-projects", "mixed", "named-other-axis"],
)
def test_named_branches_keep_their_names(prompt: str, expected: list[str]) -> None:
    assert _names(f"%id:audit {prompt}") == expected


@pytest.mark.parametrize(
    "branches",
    [
        "+sase | #gh:my_patch",
        "+sase | +typo",
        "+sase | no project",
        "+sase | #gh:evil/widgets",
        "+sase | #git:widgets",
        "+sase | +sase again",
        "+bob-cli | +bob_cli",
    ],
    ids=[
        "patch",
        "unknown-tag",
        "no-ref",
        "same-basename-other-owner",
        "wrong-workflow",
        "same-project-twice",
        "same-suffix",
    ],
)
def test_unknown_or_clashing_projects_number_the_whole_group(branches: str) -> None:
    assert _names(f"%id:audit %{{{branches}}} do x") == ["audit.1", "audit.2"]


def test_project_clash_keeps_the_model_suffix() -> None:
    """Only the project group goes back to numbers."""
    assert _names("%id:audit %{%m:opus | %m:sonnet} %{+bob-cli | +bob_cli} do x") == [
        "audit.cld_opus.1",
        "audit.cld_opus.2",
        "audit.cld_sonnet.1",
        "audit.cld_sonnet.2",
    ]


def test_refs_in_code_spans_do_not_name_agents() -> None:
    assert _names("%id:audit like `#gh:widgets` %{+bob-cli | +sase} do x") == [
        "audit.bob_cli",
        "audit.sase",
    ]
    assert _names("%id:audit #gh:sase %{`+bob-cli` | `#gh:widgets`} do x") == [
        "audit.1",
        "audit.2",
    ]


def test_single_project_fanout_does_not_load_the_catalog(
    catalog_loads: list[None],
) -> None:
    assert _names("%id:audit #gh:sase %{%m:opus | %m:sonnet} do x") == [
        "audit.cld_opus",
        "audit.cld_sonnet",
    ]
    assert catalog_loads == []


def test_unavailable_catalog_falls_back_to_numbers(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def _fail(*_args: object, **_kwargs: object) -> ProjectTagCatalog:
        raise OSError("projects directory is unreadable")

    monkeypatch.setattr("sase.project_tags.catalog.load_project_tag_catalog", _fail)

    assert _names("%id:audit %{#gh:widgets | #gh:sase} do x") == [
        "audit.1",
        "audit.2",
    ]
