"""Tests for ``sase.bead.work_sase_block`` and CLI ``sase_block`` dispatch."""

from __future__ import annotations

from pathlib import Path

import pytest

from sase.axe.commit_expectation_stamp import SASE_COMMIT_EXPECTATION_ENV
from sase.bead.cli_work_task import TaskBeadWorkError, launch_task_bead_work
from sase.bead.model import Issue, IssueType, PhaseSize, Status
from sase.bead.project import BeadProject
from sase.bead.work_research import ResearchPromptPlan
from sase.bead.work_sase_block import (
    SaseBlockCompileError,
    compile_sase_block_task_prompt,
    has_sase_block,
)
from sase.bead.work_types import VCSLaunchContext
from sase.macro.models import InputArg, InputType, Macro, macro_to_workflow
from sase.macro.tags import MacroTag
from sase.macro.task_dispatch import TaskDispatch
from sase.macro.workflow_models import Workflow
from sase.project_tags.catalog import ProjectTagCatalog, ProjectTagTarget
from tests.test_bead.cli_work_helpers import FakeLaunchResult, write_orphan_meta


def _catalog() -> ProjectTagCatalog:
    return ProjectTagCatalog(
        targets=(
            ProjectTagTarget(
                key="sase",
                name="sase",
                aliases=("s",),
                workflow_type="git",
                state="enabled",
                workspace_dir="sase",
            ),
            ProjectTagTarget(
                key="dev",
                name="dev",
                tag="+dev",
                workflow_type="git",
                state="enabled",
                workspace_dir="dev",
            ),
            ProjectTagTarget(
                key="owner",
                name="owner",
                aliases=("o",),
                workflow_type="git",
                state="enabled",
                workspace_dir="owner",
            ),
            ProjectTagTarget(
                key="sase-gh",
                name="sase-org/sase",
                aliases=(),
                workflow_type="gh",
                state="enabled",
                workspace_dir="gh:sase-org/sase",
            ),
            ProjectTagTarget(
                key="notes",
                name="notes",
                aliases=(),
                workflow_type="git",
                state="disabled",
                workspace_dir="notes",
            ),
            ProjectTagTarget(
                key="dup_a",
                name="dup_a",
                aliases=("dup",),
                workflow_type="git",
                state="enabled",
                workspace_dir="dup_a",
            ),
            ProjectTagTarget(
                key="dup_b",
                name="dup_b",
                aliases=("dup",),
                workflow_type="git",
                state="enabled",
                workspace_dir="dup_b",
            ),
        )
    )


def _sample_prompts() -> dict[str, Workflow]:
    plan = Workflow(name="plan", description="Planning")
    tale = Workflow(name="tale", description="Tale")
    epic = Workflow(
        name="epic",
        description="Epic",
        tags=frozenset({MacroTag.create_epic_bead}),
    )
    if_so_plan = Workflow(
        name="if_so_plan",
        description="Conditional plan",
    )
    work_task = Workflow(
        name="bd/work_task",
        description="Work task",
        tags=frozenset({MacroTag.work_task_bead}),
        inputs=[InputArg(name="bead_id", type=InputType.WORD)],
    )
    custom_worker = Workflow(
        name="custom/worker",
        description="Custom worker",
        inputs=[InputArg(name="bead_id", type=InputType.WORD)],
    )
    bob = Workflow(
        name="bob",
        description="Bob worker",
        inputs=[
            InputArg(name="locator", type=InputType.WORD, default=None),
            InputArg(name="bead_id", type=InputType.WORD, default=None),
        ],
    )
    commit = Workflow(name="commit", description="Commit work")
    pr = Workflow(
        name="pr",
        description="Create PR",
        inputs=[InputArg(name="name", type=InputType.WORD)],
    )
    body_model = macro_to_workflow(
        Macro(
            name="with_model",
            content="%m:{{ model }}\nRun model task",
            inputs=[InputArg(name="model", type=InputType.LINE)],
        )
    )
    role_model = Workflow(
        name="pick_model",
        description="Sets model via input role",
        inputs=[
            InputArg(
                name="model",
                type=InputType.WORD,
                named_type="model",
                value_role="model",
            )
        ],
    )
    note = macro_to_workflow(
        Macro(
            name="note",
            content="Note: {{ text }}",
            inputs=[InputArg(name="text", type=InputType.TEXT)],
        )
    )
    rollover_step = Workflow(
        name="rollover_step",
        description="Rollover step",
        tags=frozenset({MacroTag.rollover}),
    )
    research_swarm = Workflow(
        name="research_swarm",
        description="Research dispatch",
        task_dispatch=TaskDispatch(
            prompt_input="query",
            bead_input="bead_id",
            delivery_kind="research",
            output_stores=("research", "agents"),
            plan_arg="plan",
            linker_args=("linker",),
        ),
        inputs=[
            InputArg(name="query", type=InputType.TEXT, default=None),
            InputArg(name="bead_id", type=InputType.WORD, default=None),
            InputArg(name="plan", type=InputType.BOOL, default=False),
            InputArg(name="linker", type=InputType.BOOL, default=False),
        ],
    )
    return {
        wf.name: wf
        for wf in (
            plan,
            tale,
            epic,
            if_so_plan,
            work_task,
            custom_worker,
            bob,
            commit,
            pr,
            body_model,
            role_model,
            note,
            rollover_step,
            research_swarm,
        )
    }


def _to_macro(wf: Workflow) -> Macro:
    return Macro(
        name=wf.name,
        content=wf.get_prompt_part_content() if wf.has_prompt_part() else "",
        inputs=wf.inputs,
        tags=wf.tags,
        description=wf.description,
        task_dispatch=wf.task_dispatch,
    )


@pytest.fixture(autouse=True)
def _pinned_compiler_catalogs(monkeypatch: pytest.MonkeyPatch) -> None:
    prompts = _sample_prompts()
    macros = {name: _to_macro(wf) for name, wf in prompts.items()}
    monkeypatch.setattr(
        "sase.project_tags.catalog.load_project_tag_catalog",
        _catalog,
    )
    monkeypatch.setattr(
        "sase.macro.loader.get_all_prompts",
        lambda project=None: prompts,
    )
    monkeypatch.setattr(
        "sase.macro.loader.get_all_macros",
        lambda project=None: macros,
    )
    monkeypatch.setattr(
        "sase.config.load_merged_config",
        lambda: {"macro_aliases": {"c": "commit"}},
    )
    monkeypatch.setattr(
        "sase.macro.local_trust.blocked_local_macro_message",
        lambda name, **_kwargs: (
            "untrusted local macro" if name == "untrusted_local" else None
        ),
    )


def _bob_task(
    *,
    issue_id: str = "sase-7",
    size: PhaseSize = PhaseSize.SMALL,
    model: str = "",
    sase_block: str | None = None,
    extra_fields: dict[str, str] | None = None,
    task_type: str = "bob",
) -> Issue:
    fields: dict[str, str] = {}
    if extra_fields:
        fields.update(extra_fields)
    if sase_block is not None:
        fields["sase_block"] = sase_block
    return Issue(
        id=issue_id,
        title="Task title",
        status=Status.OPEN,
        issue_type=IssueType.TASK,
        size=size,
        model=model,
        task_type=task_type,
        task_type_fields=fields,
    )


def _vcs(project: str = "sase", workflow: str = "git") -> VCSLaunchContext:
    return VCSLaunchContext(vcs_workflow=workflow, project_name=project)


def test_has_sase_block_presence_and_empty_string() -> None:
    assert has_sase_block(_bob_task(sase_block="")) is True
    assert has_sase_block(_bob_task(sase_block=None)) is False
    assert (
        has_sase_block(_bob_task(sase_block=None, extra_fields={"mode": "research"}))
        is False
    )
    assert has_sase_block(_bob_task(sase_block="hi", task_type="bug")) is False


def test_empty_sase_block_emits_canonical_task_prompt() -> None:
    compiled = compile_sase_block_task_prompt(
        _bob_task(issue_id="sase-7", size=PhaseSize.SMALL, sase_block=""),
        vcs_context=_vcs("sase"),
    )
    assert compiled.query == (
        "#git:sase\n%id(!sase-7, bead=sase-7)\n%m:@small\n#bd/work_task:sase-7"
    )
    assert compiled.model == "@small"
    assert compiled.is_planner is False

    large = compile_sase_block_task_prompt(
        _bob_task(issue_id="sase-8", size=PhaseSize.LARGE, sase_block="  \n  "),
        vcs_context=_vcs("sase"),
    )
    assert large.query == (
        "#git:sase\n%id(!sase-8, bead=sase-8)\n%m:@large\n#bd/work_task:sase-8\n#plan"
    )
    assert large.model == "@large"
    assert large.is_planner is True


def test_authored_override_model_plan_exact_prompt_order() -> None:
    issue = _bob_task(
        issue_id="sase-7",
        size=PhaseSize.LARGE,
        sase_block="+sase %m:@xlarge #plan\n\nFix {{ bead_id }} cleanly.",
    )
    compiled = compile_sase_block_task_prompt(issue, vcs_context=_vcs("sase"))

    assert compiled.model == "@xlarge"
    assert compiled.is_planner is True
    assert compiled.query == (
        "#git:sase\n"
        "%id(!sase-7, bead=sase-7)\n"
        "%m:@xlarge\n"
        "#bd/work_task:sase-7\n"
        "#plan\n"
        "\n"
        "Fix sase-7 cleanly."
    )
    assert compiled.query.count("#git:sase") == 1
    assert compiled.query.count("%id(!sase-7, bead=sase-7)") == 1
    assert compiled.query.count("%m:@xlarge") == 1
    assert compiled.query.count("#plan") == 1
    assert compiled.query.count("#bd/work_task:") == 1


@pytest.mark.parametrize("marker", ["#tale", "#epic", "#if_so_plan"])
def test_large_task_with_existing_planning_marker_does_not_add_plan(
    marker: str,
) -> None:
    issue = _bob_task(
        issue_id="sase-9",
        size=PhaseSize.LARGE,
        sase_block=f"%m:@xlarge {marker}\nBreak down work",
    )
    compiled = compile_sase_block_task_prompt(issue, vcs_context=_vcs("sase"))

    assert compiled.is_planner is True
    assert "#plan" not in compiled.query
    assert marker in compiled.query


@pytest.mark.parametrize("macro_text", ["#commit", "#pr:my-fix", "#c"])
def test_worker_delivery_macros_keep_non_planner_state_on_small_task(
    macro_text: str,
) -> None:
    issue = _bob_task(
        issue_id="sase-10",
        size=PhaseSize.MEDIUM,
        sase_block=f"Fix bug {macro_text}",
    )
    compiled = compile_sase_block_task_prompt(issue, vcs_context=_vcs("sase"))

    assert compiled.is_planner is False
    assert "#plan" not in compiled.query


def test_project_alias_and_workspace_ref_override_agreement() -> None:
    alias_issue = _bob_task(sase_block="+s Fix alias")
    compiled_alias = compile_sase_block_task_prompt(
        alias_issue, vcs_context=_vcs("sase")
    )
    assert "+s" not in compiled_alias.query
    assert compiled_alias.query.startswith("#git:sase\n%id(!sase-7, bead=sase-7)\n")

    ws_issue = _bob_task(sase_block="#gh:sase-org/sase Fix via gh ref")
    compiled_ws = compile_sase_block_task_prompt(
        ws_issue, vcs_context=_vcs("sase-gh", workflow="gh")
    )
    assert "#gh:sase-gh" in compiled_ws.query.splitlines()[0]
    assert compiled_ws.query.count("#gh:") == 1


def test_model_resolution_precedence_and_macro_conflict() -> None:
    body_macro_issue = _bob_task(
        issue_id="sase-11",
        size=PhaseSize.MEDIUM,
        sase_block="#with_model(@small)",
    )
    compiled_body = compile_sase_block_task_prompt(
        body_macro_issue, vcs_context=_vcs("sase")
    )
    assert compiled_body.model == "@small"
    # Model comes from expanding #with_model, not a duplicate synthetic %m line.
    assert not any(
        line.startswith("%m:") for line in compiled_body.query.splitlines()[:4]
    )

    role_macro_issue = _bob_task(
        issue_id="sase-12",
        size=PhaseSize.MEDIUM,
        sase_block="#pick_model(@xlarge) Do work",
    )
    compiled_role = compile_sase_block_task_prompt(
        role_macro_issue, vcs_context=_vcs("sase")
    )
    assert compiled_role.model == "@xlarge"

    stored_model_issue = _bob_task(
        issue_id="sase-13",
        size=PhaseSize.SMALL,
        model="@medium",
        sase_block="Use stored model",
    )
    compiled_stored = compile_sase_block_task_prompt(
        stored_model_issue, vcs_context=_vcs("sase")
    )
    assert compiled_stored.model == "@medium"
    assert "%m:@medium" in compiled_stored.query

    conflict_issue = _bob_task(sase_block="%m:@small #with_model(@xlarge)")
    with pytest.raises(SaseBlockCompileError):
        compile_sase_block_task_prompt(conflict_issue, vcs_context=_vcs("sase"))

    conflict_role_issue = _bob_task(sase_block="%m:@small #pick_model(@xlarge)")
    with pytest.raises(SaseBlockCompileError, match="both %model directive"):
        compile_sase_block_task_prompt(conflict_role_issue, vcs_context=_vcs("sase"))


def test_explicit_worker_validation_and_non_duplication(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    explicit_work = _bob_task(
        issue_id="sase-20",
        sase_block="#bd/work_task:{{ bead_id }} Fix it",
    )
    compiled_work = compile_sase_block_task_prompt(
        explicit_work, vcs_context=_vcs("sase")
    )
    assert compiled_work.query.count("#bd/work_task:sase-20") == 1

    explicit_bob = _bob_task(
        issue_id="sase-21",
        sase_block="#bob(locator={{ bead_id }})\nWork carefully",
    )
    compiled_bob = compile_sase_block_task_prompt(
        explicit_bob, vcs_context=_vcs("sase")
    )
    assert "#bd/work_task:" not in compiled_bob.query
    assert "#bob(locator=sase-21)" in compiled_bob.query

    custom_only_prompts = dict(_sample_prompts())
    custom_only_prompts["custom/worker"] = Workflow(
        name="custom/worker",
        description="Custom worker",
        tags=frozenset({MacroTag.work_task_bead}),
        inputs=[InputArg(name="bead_id", type=InputType.WORD)],
    )
    del custom_only_prompts["bd/work_task"]
    custom_only_macros = {
        name: _to_macro(wf) for name, wf in custom_only_prompts.items()
    }
    with monkeypatch.context() as mp:
        mp.setattr(
            "sase.macro.loader.get_all_prompts",
            lambda project=None: custom_only_prompts,
        )
        mp.setattr(
            "sase.macro.loader.get_all_macros",
            lambda project=None: custom_only_macros,
        )
        renamed_worker = _bob_task(
            issue_id="sase-22",
            sase_block="#custom/worker:{{ bead_id }} Run",
        )
        compiled_custom = compile_sase_block_task_prompt(
            renamed_worker, vcs_context=_vcs("sase")
        )
    assert "#bd/work_task:" not in compiled_custom.query
    assert "#custom/worker:sase-22" in compiled_custom.query

    mismatch_work = _bob_task(
        issue_id="sase-23",
        sase_block="#bd/work_task:other-99 Fix it",
    )
    with pytest.raises(SaseBlockCompileError, match="conflicts with task 'sase-23'"):
        compile_sase_block_task_prompt(mismatch_work, vcs_context=_vcs("sase"))

    mismatch_bob = _bob_task(
        issue_id="sase-24",
        sase_block="#bob(bead_id=other-99)",
    )
    with pytest.raises(SaseBlockCompileError, match="conflicts with task 'sase-24'"):
        compile_sase_block_task_prompt(mismatch_bob, vcs_context=_vcs("sase"))


@pytest.mark.parametrize(
    "bad_block",
    [
        "+owner Disagreeing project",
        "+notes Disabled project",
        "+dup Ambiguous project",
        "+missing Unknown project",
        "+sase +owner Two projects",
        "Text before +sase",
        "#bd/work_task:{{ bead_id }} #bob({{ bead_id }})",
        "#research_swarm(plan={{ maybe }}) Investigate",
        "Part 1\n---\nPart 2",
        "%repeat:2 Repeat",
        "%id(!fake) Override",
        "%m:@small\n%m:@xlarge",
        "%effort:bogus Work",
    ],
)
def test_invalid_or_unsupported_sase_blocks_raise_compile_error(
    bad_block: str,
) -> None:
    issue = _bob_task(issue_id="sase-30", sase_block=bad_block)
    with pytest.raises(SaseBlockCompileError):
        compile_sase_block_task_prompt(issue, vcs_context=_vcs("sase"))


def test_local_macro_trust_rejects_untrusted_macro() -> None:
    issue = _bob_task(issue_id="sase-31", sase_block="#untrusted_local Do work")
    with pytest.raises(SaseBlockCompileError, match="untrusted local macro"):
        compile_sase_block_task_prompt(issue, vcs_context=_vcs("sase"))


def test_render_binds_issue_id_ignores_ambient_env_and_defers_runtime_vars(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("SASE_BEAD_ID", "ambient-wrong-999")
    issue = _bob_task(
        issue_id="sase-40",
        sase_block=(
            "Bead={{ bead_id }} ws={{ workspace_num }} cl={{ patch_name }} "
            "chats={{ wait.chats }} root={{ root }} "
            "{% if n == 1 %}single{% else %}multi{% endif %} "
            "{% for a in agents %}{{ a }}{% endfor %} "
            "{% raw %}{{ bead_id }}{% endraw %}\n"
            "```python\n{{ unknown_fenced }}\n```"
        ),
    )
    compiled = compile_sase_block_task_prompt(issue, vcs_context=_vcs("sase"))

    assert "Bead=sase-40" in compiled.query
    assert "ambient-wrong-999" not in compiled.query
    assert "ws={{ workspace_num }}" in compiled.query
    assert "cl={{ patch_name }}" in compiled.query
    assert "chats={{ wait.chats }}" in compiled.query
    assert "root={{ root }}" in compiled.query
    assert "{% if n == 1 %}single{% else %}multi{% endif %}" in compiled.query
    assert "{% for a in agents %}{{ a }}{% endfor %}" in compiled.query
    assert "{{ bead_id }}" in compiled.query  # from {% raw %}
    assert "{{ unknown_fenced }}" in compiled.query  # from fenced block


def test_render_rejects_injected_controls_via_reanalysis_and_provenance(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    monkeypatch.setenv("SASE_PROMPT_AUTHORSHIP", "human")
    # Static analysis and dry run must never execute command substitution.
    marker = tmp_path / "should_not_run.txt"
    dry_issue = _bob_task(
        issue_id="sase-50",
        sase_block=f"Check $(touch {marker})",
    )
    dry_compiled = compile_sase_block_task_prompt(
        dry_issue, vcs_context=_vcs("sase"), dry_run=True
    )
    assert not marker.exists()
    assert f"$(touch {marker})" in dry_compiled.query

    # Live compile: generated command output introducing control/fan-out tokens must
    # fail invariant reanalysis or generated-text guard rather than being promoted.
    injected_issue = _bob_task(
        issue_id="sase-51",
        sase_block="$(printf '+owner\\n')",
    )
    with pytest.raises(SaseBlockCompileError):
        compile_sase_block_task_prompt(
            injected_issue, vcs_context=_vcs("sase"), dry_run=False
        )

    injected_sep = _bob_task(
        issue_id="sase-52",
        sase_block="$(printf '\\n---\\nextra')",
    )
    with pytest.raises(SaseBlockCompileError):
        compile_sase_block_task_prompt(
            injected_sep, vcs_context=_vcs("sase"), dry_run=False
        )


def test_worker_framing_binds_as_the_bead_argument() -> None:
    for form in ("#bd/work_task: dev-7", "#bd/work_task:: dev-7"):
        compiled = compile_sase_block_task_prompt(
            _bob_task(issue_id="dev-7", sase_block=form),
            vcs_context=_vcs("sase"),
        )
        assert compiled.query == (
            f"#git:sase\n%id(!dev-7, bead=dev-7)\n%m:@small\n{form}"
        )
        assert compiled.query.count("#bd/work_task") == 1
        assert [worker.name for worker in compiled.rendered_analysis.worker_macros] == [
            "bd/work_task"
        ]

    for wrong in ("#bd/work_task: dev-8", "#bd/work_task:: dev-8 "):
        with pytest.raises(SaseBlockCompileError, match="conflicts with task 'dev-7'"):
            compile_sase_block_task_prompt(
                _bob_task(issue_id="dev-7", sase_block=wrong),
                vcs_context=_vcs("sase"),
            )


def test_worker_framing_keeps_named_bead_and_positional_precedence() -> None:
    named = compile_sase_block_task_prompt(
        _bob_task(issue_id="dev-7", sase_block="#bd/work_task(bead_id=dev-7)"),
        vcs_context=_vcs("sase"),
    )
    assert named.query.count("#bd/work_task") == 1
    with pytest.raises(SaseBlockCompileError, match="conflicts with task 'dev-7'"):
        compile_sase_block_task_prompt(
            _bob_task(issue_id="dev-7", sase_block="#bd/work_task(bead_id=dev-8)"),
            vcs_context=_vcs("sase"),
        )
    with pytest.raises(SaseBlockCompileError, match="conflicts with task 'dev-7'"):
        compile_sase_block_task_prompt(
            _bob_task(issue_id="dev-7", sase_block="#bd/work_task:dev-8"),
            vcs_context=_vcs("sase"),
        )


def test_plan_literal_example_has_one_of_each_control_in_order() -> None:
    compiled = compile_sase_block_task_prompt(
        _bob_task(issue_id="dev-7", sase_block="+dev %m:@xlarge #plan"),
        vcs_context=_vcs("dev"),
    )
    assert compiled.query == (
        "+dev\n%id(!dev-7, bead=dev-7)\n%m:@xlarge\n#bd/work_task:dev-7\n#plan"
    )
    assert compiled.model == "@xlarge"
    assert compiled.is_planner is True


def test_launch_controls_and_trailing_prose_survive_unchanged_and_in_order() -> None:
    compiled = compile_sase_block_task_prompt(
        _bob_task(
            issue_id="sase-7",
            sase_block=(
                "+sase %effort:high %q(1, p=20)\n"
                "%wait:builder\n"
                "Fix {{ bead_id }} carefully. #rollover_step\n"
                "Trailing prose one.\n"
                "Trailing prose two."
            ),
        ),
        vcs_context=_vcs("sase"),
    )
    assert compiled.query == (
        "#git:sase\n"
        "%id(!sase-7, bead=sase-7)\n"
        "%m:@small\n"
        "#bd/work_task:sase-7\n"
        "%effort:high %q(1, p=20)\n"
        "%wait:builder\n"
        "Fix sase-7 carefully. #rollover_step\n"
        "Trailing prose one.\n"
        "Trailing prose two."
    )
    assert [d.canonical_name for d in compiled.rendered_analysis.directives] == [
        "effort",
        "queue",
        "wait",
    ]

    dispatched = compile_sase_block_task_prompt(
        _bob_task(
            issue_id="sase-8",
            sase_block="%dispatch:mac %effort:high\nWork on it\n#rollover_step",
        ),
        vcs_context=_vcs("sase"),
    )
    assert dispatched.query == (
        "#git:sase\n"
        "%id(!sase-8, bead=sase-8)\n"
        "%m:@small\n"
        "#bd/work_task:sase-8\n"
        "%dispatch:mac %effort:high\n"
        "Work on it\n"
        "#rollover_step"
    )


def test_multiline_prose_framing_trailing_whitespace_and_multibyte_text() -> None:
    cases = {
        "#note:: Review this\n日本語 more\né and 😀 last": (
            "#note:: Review this\n日本語 more\né and 😀 last"
        ),
        "#note:: Review this, x ]] (y)\nmore lines": (
            "#note:: Review this, x ]] (y)\nmore lines"
        ),
        "#note: Review this\nsecond line": "#note: Review this\nsecond line",
        "#note:: Review this\n\nafter a blank line": (
            "#note:: Review this\n\nafter a blank line"
        ),
        "#note:: Review this\n\n   \n": "#note:: Review this",
        "#note: Review this   \n\n": "#note: Review this   ",
    }
    for block, expected_body in cases.items():
        compiled = compile_sase_block_task_prompt(
            _bob_task(issue_id="sase-7", sase_block=block),
            vcs_context=_vcs("sase"),
        )
        assert compiled.query == (
            "#git:sase\n%id(!sase-7, bead=sase-7)\n%m:@small\n"
            f"#bd/work_task:sase-7\n{expected_body}"
        ), block


@pytest.mark.parametrize(
    ("block", "line"),
    [
        ("#note:: Review this\n%wait:other", "%wait:other"),
        ("#note:: Review this\n#plan", "#plan"),
        ("#note:: Review this\n\n%q:1\nafter", "%q:1"),
        ("#note: Review this\n%effort:high", "%effort:high"),
    ],
)
def test_action_line_after_a_payload_is_refused_instead_of_rebound(
    block: str, line: str
) -> None:
    with pytest.raises(SaseBlockCompileError) as excinfo:
        compile_sase_block_task_prompt(
            _bob_task(issue_id="sase-7", sase_block=block),
            vcs_context=_vcs("sase"),
        )
    message = str(excinfo.value)
    assert repr(line) in message
    assert "move it before the call" in message


def test_action_line_before_the_payload_call_is_preserved() -> None:
    compiled = compile_sase_block_task_prompt(
        _bob_task(issue_id="sase-7", sase_block="%wait:other\n#plan\n#note:: Review"),
        vcs_context=_vcs("sase"),
    )
    assert compiled.query.endswith(
        "#bd/work_task:sase-7\n%wait:other\n#plan\n#note:: Review"
    )


_INJECTED_CONTROLS = [
    ("{% set v = '%dispatch:mac' %}\n{{ v }}\nWork", "%dispatch"),
    ("Work\n{{ '%wait:other' }}", "%wait"),
    ("%q:1\n{{ '%wait:other' }}", "%wait"),
    ("$(printf '%%dispatch:mac\\n')\nWork", "%dispatch"),
    ("$(printf '%%wait:other\\n')\nWork", "%wait"),
    ("Work $(printf '\\n%%effort:max\\n')", "%effort"),
    ("%effort:high\n{% if bead_id != 'sase-7' %}\n%queue:1\n{% endif %}", "%queue"),
    ("{% if bead_id != 'sase-7' %}\n%effort:high\n{% endif %}\nWork", "%effort"),
]


@pytest.mark.parametrize(("block", "name"), _INJECTED_CONTROLS)
def test_rendering_cannot_add_or_remove_launch_controls(
    monkeypatch: pytest.MonkeyPatch, block: str, name: str
) -> None:
    monkeypatch.setenv("SASE_PROMPT_AUTHORSHIP", "human")
    with pytest.raises(
        SaseBlockCompileError, match="added or removed directives"
    ) as exc:
        compile_sase_block_task_prompt(
            _bob_task(issue_id="sase-7", sase_block=block),
            vcs_context=_vcs("sase"),
        )
    assert name in str(exc.value)


def test_rendering_may_fill_only_directives_that_author_wrote_jinja_in(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    compiled = compile_sase_block_task_prompt(
        _bob_task(
            issue_id="sase-7",
            sase_block="%wait:{{ bead_id }}\n{% if bead_id == 'sase-7' %}\n%effort:high\n{% endif %}\nWork",
        ),
        vcs_context=_vcs("sase"),
    )
    assert "%wait:sase-7" in compiled.query
    assert "%effort:high" in compiled.query

    # A directive without Jinja cannot change, even if rendering is bypassed.
    monkeypatch.setattr(
        "sase.bead.work_sase_block._render_authored_block",
        lambda template, **_kwargs: template.replace("%wait:builder", "%wait:other"),
    )
    with pytest.raises(SaseBlockCompileError, match="changed the authored directive"):
        compile_sase_block_task_prompt(
            _bob_task(issue_id="sase-7", sase_block="%wait:builder\nWork"),
            vcs_context=_vcs("sase"),
        )


def test_dry_run_never_executes_substitutions_that_would_inject_controls(
    tmp_path: Path,
) -> None:
    marker = tmp_path / "must_not_run.txt"
    compiled = compile_sase_block_task_prompt(
        _bob_task(
            issue_id="sase-7",
            sase_block=f"$(touch {marker}; printf '%%dispatch:mac\\n')\nWork",
        ),
        vcs_context=_vcs("sase"),
        dry_run=True,
    )
    assert not marker.exists()
    assert f"$(touch {marker}; printf '%%dispatch:mac\\n')" in compiled.query


@pytest.mark.parametrize(
    ("block", "message"),
    [
        ("#bd/work_task: other-99", "conflicts with task"),
        ("#note:: Review this\n%wait:other", "move it before the call"),
        ("{% set v = '%dispatch:mac' %}\n{{ v }}\nWork", "added or removed"),
        ("Work\n{{ '%wait:other' }}", "added or removed"),
        ("$(printf '%%dispatch:mac\\n')\nWork", "added or removed"),
        ("$(printf '%%wait:other\\n')\nWork", "added or removed"),
    ],
)
def test_cli_refuses_rejected_blocks_before_any_mutation(
    project_dir: Path,
    monkeypatch: pytest.MonkeyPatch,
    block: str,
    message: str,
) -> None:
    monkeypatch.setenv("SASE_PROMPT_AUTHORSHIP", "human")
    monkeypatch.setattr(
        "sase.bead.cli_work_task.resolve_task_vcs_launch_context",
        lambda: _vcs("sase"),
    )
    called: list[str] = []
    monkeypatch.setattr(
        "sase.bead.cli_work_task.confirm_cleanup",
        lambda *_a, **_k: called.append("cleanup") or True,
    )
    monkeypatch.setattr(
        "sase.bead.cli_work_task.checkpoint_task_work_launch",
        lambda *_a, **_k: called.append("checkpoint"),
    )
    monkeypatch.setattr(
        "sase.bead.cli_work_task.launch_bead_work_agents",
        lambda *_a, **_k: called.append("launch") or [FakeLaunchResult()],
    )

    with BeadProject(project_dir) as proj:
        created = proj.create(
            "Bob task",
            IssueType.TASK,
            task_type="bob",
            size=PhaseSize.MEDIUM,
            task_type_fields={"sase_block": block},
        )
        proj.update(created.id, status=Status.READY.value)
        task_id = created.id
    # Seed an orphan meta so any pre-compile cleanup would invoke confirm_cleanup.
    write_orphan_meta(Path.home(), task_id)

    with BeadProject(project_dir) as proj:
        with pytest.raises(TaskBeadWorkError, match=message):
            launch_task_bead_work(proj, task_id, dry_run=False, yes=True, no_push=True)
        assert proj.show(task_id).status is Status.READY
        assert proj.show(task_id).assignee == ""
    assert called == []


def test_cli_routes_sase_block_preserves_legacy_research_and_no_mutation_on_error(
    project_dir: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setattr(
        "sase.bead.cli_work_task.resolve_task_vcs_launch_context",
        lambda: _vcs("sase"),
    )

    def _create_bob_task(
        *,
        size: PhaseSize,
        fields: dict[str, str],
        title: str = "Bob task",
    ) -> str:
        with BeadProject(project_dir) as proj:
            created = proj.create(
                title,
                IssueType.TASK,
                task_type="bob",
                size=size,
                task_type_fields=fields,
            )
            proj.update(created.id, status=Status.READY.value)
            return created.id

    # 1. Invalid sase_block refuses BEFORE cleanup, claim, checkpoint, or launch.
    bad_id = _create_bob_task(
        size=PhaseSize.MEDIUM,
        fields={"sase_block": "+owner Disagreeing override"},
    )
    # Seed an orphan meta so any pre-compile cleanup would invoke confirm_cleanup.
    write_orphan_meta(Path.home(), bad_id)

    called = {"cleanup": False, "checkpoint": False, "launch": False}

    def _mark_cleanup(*_args: object, **_kwargs: object) -> bool:
        called["cleanup"] = True
        return True

    def _mark_checkpoint(*_args: object, **_kwargs: object) -> None:
        called["checkpoint"] = True

    def _mark_launch(*_args: object, **_kwargs: object) -> list[FakeLaunchResult]:
        called["launch"] = True
        return [FakeLaunchResult()]

    monkeypatch.setattr("sase.bead.cli_work_task.confirm_cleanup", _mark_cleanup)
    monkeypatch.setattr(
        "sase.bead.cli_work_task.checkpoint_task_work_launch", _mark_checkpoint
    )
    monkeypatch.setattr("sase.bead.cli_work_task.launch_bead_work_agents", _mark_launch)

    with BeadProject(project_dir) as proj:
        with pytest.raises(TaskBeadWorkError):
            launch_task_bead_work(proj, bad_id, dry_run=False, yes=False, no_push=True)
    assert called == {"cleanup": False, "checkpoint": False, "launch": False}

    # 2. Valid sase_block: dry-run matches live launch query and planner env.
    good_id = _create_bob_task(
        size=PhaseSize.LARGE,
        fields={"sase_block": "+sase %m:@xlarge #plan\nImplement {{ bead_id }}"},
    )
    monkeypatch.setattr(
        "sase.bead.cli_work_task.checkpoint_task_work_launch",
        lambda *_args, **_kwargs: None,
    )
    captured: dict[str, object] = {}

    def _fake_launch(query: str, **kwargs: object) -> list[FakeLaunchResult]:
        captured.clear()
        captured["query"] = query
        captured.update(kwargs)
        return [FakeLaunchResult()]

    monkeypatch.setattr("sase.bead.cli_work_task.launch_bead_work_agents", _fake_launch)

    with BeadProject(project_dir) as proj:
        launch_task_bead_work(proj, good_id, dry_run=True, yes=True, no_push=True)
    dry_out = capsys.readouterr().out
    assert "using @xlarge." in dry_out

    with BeadProject(project_dir) as proj:
        launch_task_bead_work(proj, good_id, dry_run=False, yes=True, no_push=True)
    _ = capsys.readouterr()

    launched_query = captured["query"]
    assert isinstance(launched_query, str)
    assert launched_query.replace(f"%id({good_id},", f"%id(!{good_id},") in dry_out
    assert launched_query.count("#plan") == 1
    assert launched_query.count(f"%id({good_id}, bead={good_id})") == 1
    assert launched_query.count("%id(") == 1
    segment_envs = captured["segment_extra_env"]
    assert isinstance(segment_envs, tuple) and len(segment_envs) == 1
    planner_env = segment_envs[0]
    assert isinstance(planner_env, dict)
    assert planner_env["SASE_BEAD_ID"] == good_id
    assert SASE_COMMIT_EXPECTATION_ENV not in planner_env

    # Non-planner worker MEDIUM task with #commit carries commit expectation stamp.
    worker_id = _create_bob_task(
        size=PhaseSize.MEDIUM,
        fields={"sase_block": "Fix defect #commit"},
    )
    with BeadProject(project_dir) as proj:
        launch_task_bead_work(proj, worker_id, dry_run=False, yes=True, no_push=True)
    _ = capsys.readouterr()
    worker_envs = captured["segment_extra_env"]
    assert isinstance(worker_envs, tuple) and len(worker_envs) == 1
    worker_env = worker_envs[0]
    assert isinstance(worker_env, dict)
    assert worker_env["SASE_BEAD_ID"] == worker_id
    assert SASE_COMMIT_EXPECTATION_ENV in worker_env

    # 3. Absent sase_block with mode=research preserves legacy research dispatch.
    res_id = _create_bob_task(
        size=PhaseSize.MEDIUM,
        fields={"mode": "research"},
    )
    routed_legacy: list[str] = []

    def _fake_research_macro(*, project: str | None = None) -> Macro:
        del project
        routed_legacy.append(res_id)
        return Macro(
            name="research_swarm",
            content="#git:sase\n%id(!{{ name }})\nInvestigate",
        )

    monkeypatch.setattr(
        "sase.bead.work.resolve_research_swarm_macro",
        _fake_research_macro,
    )
    monkeypatch.setattr(
        "sase.bead.work.build_research_task_prompt_plan",
        lambda issue, **_kwargs: ResearchPromptPlan(
            clan="research",
            lead_name="lead",
            linker_name=None,
            segments=(f"#git:sase\n%id(!{issue.id}-lead)\nLegacy research",),
            segment_names=(f"{issue.id}-lead",),
        ),
    )
    with BeadProject(project_dir) as proj:
        launch_task_bead_work(proj, res_id, dry_run=True, yes=True, no_push=True)
    res_out = capsys.readouterr().out
    assert routed_legacy == [res_id]
    assert "Legacy research" in res_out
