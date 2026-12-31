"""Tests for ``sase.macro.sase_block.analyze_sase_block``."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest

from sase.macro._catalog_models import StructuredCatalogEntry
from sase.macro.models import InputArg, InputType, Macro, macro_to_workflow
from sase.macro.sase_block import analyze_sase_block
from sase.macro.tags import MacroTag
from sase.macro.task_dispatch import TaskDispatch
from sase.macro.workflow_models import Workflow
from sase.project_tags.catalog import ProjectTagTarget


def _targets() -> list[ProjectTagTarget]:
    return [
        ProjectTagTarget(
            key="sase",
            name="sase",
            aliases=("s",),
            workflow_type="git",
            state="enabled",
            workspace_dir="sase",
        ),
        ProjectTagTarget(
            key="notes",
            name="notes",
            aliases=(),
            workflow_type="git",
            state="enabled",
            workspace_dir="notes",
        ),
        ProjectTagTarget(
            key="old",
            name="old",
            aliases=(),
            workflow_type="git",
            state="disabled",
            workspace_dir="old",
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
        ProjectTagTarget(
            key="sase-gh",
            name="sase-org/sase",
            aliases=(),
            workflow_type="gh",
            state="enabled",
            workspace_dir="gh:sase-org/sase",
        ),
    ]


def _default_macros() -> list[Workflow | Macro | StructuredCatalogEntry]:
    plan = Workflow(
        name="plan",
        description="Planning marker",
    )
    tale = Macro(
        name="tale",
        content="",
        description="Story epic marker",
    )
    work_task = Workflow(
        name="bd/work_task",
        description="Work task",
        tags=frozenset({MacroTag.work_task_bead}),
        inputs=[InputArg(name="bead_id", type=InputType.WORD)],
    )
    bob = Workflow(
        name="bob",
        description="Bob worker",
        inputs=[InputArg(name="locator", type=InputType.WORD, default=None)],
    )
    model_macro = macro_to_workflow(
        Macro(
            name="pick_model",
            content="%m:{{ model }}",
            description="Model-setting macro",
            inputs=[
                InputArg(
                    name="model",
                    type=InputType.WORD,
                    value_role="model",
                )
            ],
        )
    )
    research_unsupported = Workflow(
        name="research_only",
        description="Pure research dispatch",
        inputs=[
            InputArg(name="query", type=InputType.TEXT, default=None),
            InputArg(name="bead_id", type=InputType.WORD, default=None),
            InputArg(name="plan", type=InputType.BOOL, default=False),
            InputArg(name="linker", type=InputType.BOOL, default=False),
        ],
        task_dispatch=TaskDispatch(
            prompt_input="query",
            bead_input="bead_id",
            delivery_kind="research",
            output_stores=("research",),
            plan_arg="plan",
            linker_args=("linker",),
        ),
    )
    research_optional = Workflow(
        name="research_flex",
        description="Research dispatch with optional plan and linker",
        inputs=[
            InputArg(name="query", type=InputType.TEXT, default=None),
            InputArg(name="bead_id", type=InputType.WORD, default=None),
            InputArg(name="plan", type=InputType.BOOL, default=False),
            InputArg(name="linker", type=InputType.BOOL, default=False),
        ],
        task_dispatch=TaskDispatch(
            prompt_input="query",
            bead_input="bead_id",
            delivery_kind="research",
            output_stores=("research",),
            plan_arg="plan",
            linker_args=("linker",),
        ),
    )
    commit_entry = StructuredCatalogEntry(
        name="commit",
        display_label="commit",
        insertion="#commit",
        reference_prefix="#",
        kind="prompt",
        description="Commit work",
        source_bucket="builtin",
        project=None,
        tags=[],
        input_signature=None,
        inputs=[],
        is_skill=False,
        content_preview=None,
        source_path_display=None,
    )
    return [
        plan,
        tale,
        work_task,
        bob,
        model_macro,
        research_unsupported,
        research_optional,
        commit_entry,
    ]


def test_pass1_discovery_skips_macro_catalog_and_resolves_project_override(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def _fail_if_called(**kwargs: object) -> object:
        raise AssertionError(f"get_all_prompts should not be called: {kwargs}")

    monkeypatch.setattr("sase.macro.loader.get_all_prompts", _fail_if_called)

    text = "+notes #plan Do work"
    analysis = analyze_sase_block(
        text,
        include_macros=False,
        project_targets=_targets(),
    )

    assert analysis.schema_version >= 1
    assert analysis.explicit_project_identity == "notes"
    assert len(analysis.leading_project_refs) == 1
    ref = analysis.leading_project_refs[0]
    assert ref.form == "plus_tag"
    assert ref.leading is True
    assert ref.nested is False
    assert ref.resolved is True
    assert ref.identity == "notes"
    assert text[ref.start : ref.end] == "+notes"
    # Unknown macros are warnings, not errors, when macro catalog is omitted.
    assert not analysis.has_errors

    ws_text = "#gh:sase-org/sase Inspect repo"
    ws_analysis = analyze_sase_block(
        ws_text,
        include_macros=False,
        project_targets=_targets(),
    )
    assert ws_analysis.explicit_project_identity == "sase-gh"
    assert ws_analysis.leading_project_refs[0].form == "workspace"
    assert ws_analysis.leading_project_refs[0].workflow == "gh"


def test_pass2_project_catalog_local_trust_and_aliases(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    prompts = {
        "plan": Workflow(name="plan"),
        "blocked_local": Workflow(
            name="blocked_local",
            inputs=[
                InputArg(name="query", type=InputType.TEXT, default=None),
                InputArg(name="bead_id", type=InputType.WORD, default=None),
                InputArg(name="plan", type=InputType.BOOL, default=False),
                InputArg(name="linker", type=InputType.BOOL, default=False),
            ],
            task_dispatch=TaskDispatch(
                prompt_input="query",
                bead_input="bead_id",
                delivery_kind="research",
                output_stores=("research",),
                plan_arg="plan",
                linker_args=("linker",),
            ),
        ),
        "commit": Workflow(name="commit", description="Commit helper"),
    }

    monkeypatch.setattr(
        "sase.macro.loader.get_all_prompts",
        lambda project=None: prompts if project == "notes" else {},
    )
    monkeypatch.setattr(
        "sase.macro.local_trust.blocked_local_macro_message",
        lambda name, **_kwargs: "blocked" if name == "blocked_local" else None,
    )
    monkeypatch.setattr(
        "sase.config.load_merged_config",
        lambda: {"macro_aliases": {"c": "commit"}},
    )

    text = "#plan #blocked_local #c"
    with_aliases = analyze_sase_block(
        text,
        project="notes",
        project_targets=_targets(),
        include_aliases=True,
    )
    by_name = {m.name: m for m in with_aliases.macros}
    assert by_name["plan"].is_planning_marker is True
    assert by_name["c"].resolved_name == "c"
    # Blocked local macro must not resolve as a dispatch macro; analyzer flags unknown_macro warning.
    assert by_name["blocked_local"].is_dispatch is False
    assert any(
        d.code == "unknown_macro" and "blocked_local" in d.message
        for d in with_aliases.diagnostics
    )

    without_aliases = analyze_sase_block(
        "#c",
        project="notes",
        project_targets=_targets(),
        include_aliases=False,
    )
    assert any(d.code == "unknown_macro" for d in without_aliases.diagnostics)


def test_utf8_emoji_offsets_for_project_directive_and_macro() -> None:
    text = "+sase 🚀 café %m:@fast #plan"
    analysis = analyze_sase_block(
        text,
        project_targets=_targets(),
        macros=_default_macros(),
    )

    assert analysis.explicit_project_identity == "sase"
    ref = analysis.leading_project_refs[0]
    assert text[ref.start : ref.end] == "+sase"

    directive = analysis.directives[0]
    assert directive.canonical_name == "model"
    assert directive.sets_model is True
    assert text[directive.start : directive.end] == "%m:@fast"
    assert text[directive.args[0].start : directive.args[0].end] == "@fast"

    macro = analysis.macros[0]
    assert macro.name == "plan"
    assert text[macro.start : macro.end] == "#plan"
    assert text[macro.name_start : macro.name_end] == "plan"
    assert analysis.sets_model is True


def test_task_dispatch_facts_and_output_stores() -> None:
    direct = analyze_sase_block(
        "Fix bug",
        project_targets=_targets(),
        macros=_default_macros(),
    )
    assert direct.plan_requested is False
    assert direct.linker_requested is False
    assert direct.has_unresolved_controls is False
    assert direct.output_stores == ("beads", "agents", "primary")

    direct_plan = analyze_sase_block(
        "#plan Design API",
        project_targets=_targets(),
        macros=_default_macros(),
    )
    assert direct_plan.plan_requested is True
    assert direct_plan.output_stores == ("beads", "agents", "plans", "primary")

    pure_research = analyze_sase_block(
        "#research_only Investigate caching",
        project_targets=_targets(),
        macros=_default_macros(),
    )
    assert pure_research.plan_requested is False
    assert pure_research.linker_requested is False
    assert pure_research.output_stores == ("beads", "agents", "research")

    research_with_plan = analyze_sase_block(
        "#research_flex(plan=true, linker=false) Investigate caching",
        project_targets=_targets(),
        macros=_default_macros(),
    )
    assert research_with_plan.plan_requested is True
    assert research_with_plan.linker_requested is False
    assert research_with_plan.output_stores == (
        "beads",
        "agents",
        "research",
        "plans",
        "primary",
    )

    unresolved = analyze_sase_block(
        "#research_flex(plan={{ want_plan }}) Investigate caching",
        project_targets=_targets(),
        macros=_default_macros(),
    )
    assert unresolved.plan_requested is None
    assert unresolved.has_unresolved_controls is True

    worker_and_model = analyze_sase_block(
        "#bob(dev-7) #pick_model(@xlarge)",
        project_targets=_targets(),
        macros=_default_macros(),
    )
    assert [m.name for m in worker_and_model.worker_macros] == ["bob"]
    assert worker_and_model.sets_model is True


@pytest.mark.parametrize(
    ("text", "expected_code"),
    [
        ("+missing Fix it", "unresolved_project_override"),
        ("+old Fix it", "disabled_project_override"),
        ("+dup Fix it", "ambiguous_project_override"),
        ("+sase +notes Fix it", "multiple_projects_in_sase_block"),
        ("Fix it +sase", "misplaced_project_override"),
        ("#bd/work_task:dev-1 #bob(dev-1)", "competing_workers"),
        ("#bob(dev-1) #research_only", "competing_workers"),
        ("#plan #research_only", "planner_with_dispatch_macro"),
        ("%id(!x)", "user_identity_directive"),
        ("Part 1\n---\nPart 2", "raw_segment_separator"),
        ("%{%m:@small | %m:@large} do", "raw_fan_out"),
    ],
)
def test_diagnostic_error_codes(text: str, expected_code: str) -> None:
    analysis = analyze_sase_block(
        text,
        project_targets=_targets(),
        macros=_default_macros(),
    )
    codes = {d.code for d in analysis.errors}
    assert expected_code in codes, f"Expected {expected_code} in {analysis.diagnostics}"
    assert analysis.has_errors is True


def test_swarm_syntax_is_allowed_only_on_request() -> None:
    text = "%id:impl %{%m:@small | %m:@large} Fix\n---\n%wait\nReview"
    refused = analyze_sase_block(text, project_targets=_targets(), macros=[])
    assert refused.has_errors is True
    allowed = analyze_sase_block(
        text, project_targets=_targets(), macros=[], allow_swarms=True
    )
    assert allowed.has_errors is False
    assert (allowed.step_count, allowed.fork_count) == (2, 1)


def test_unknown_macro_is_warning_and_cmdsub_does_not_execute(
    tmp_path: Path,
) -> None:
    marker = tmp_path / "executed.txt"
    text = f"Look $(touch {marker}) #unknown_in_prose #commit"
    analysis = analyze_sase_block(
        text,
        project_targets=_targets(),
        macros=_default_macros(),
    )

    assert not marker.exists()
    assert analysis.has_command_substitution is True
    assert analysis.has_errors is False
    assert any(
        d.code == "unknown_macro" and d.severity == "warning"
        for d in analysis.diagnostics
    )


def test_a_macro_sets_the_model_only_through_its_body() -> None:
    reviewer = Macro(
        name="grill",
        content="Ask {{ models }} to review it.",
        inputs=[
            InputArg(
                name="models",
                type=InputType.WORD,
                named_type="model",
                value_role="model",
                repeatable=True,
            )
        ],
    )
    macros = {
        "grill": reviewer,
        "m_opus": macro_to_workflow(Macro(name="m_opus", content="%model:opus")),
        "outer": Macro(name="outer", content="First.\n#m_opus"),
    }

    def analyze(text: str):
        return analyze_sase_block(text, project_targets=_targets(), macros=macros)

    assert analyze("#grill:opus,sonnet").sets_model is False
    assert analyze("%m:sonnet #grill:opus").has_errors is False
    assert analyze("#m_opus").sets_model is True
    assert analyze("#outer").sets_model is True
    conflict = analyze("%m:sonnet #outer")
    assert [error.code for error in conflict.errors] == [
        "multiple_models_in_sase_block"
    ]


def test_loaded_macros_and_aliases_carry_their_bodies(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    prompts = {"m_opus": macro_to_workflow(Macro(name="m_opus", content="%m:opus"))}
    monkeypatch.setattr(
        "sase.macro.loader.get_all_prompts", lambda project=None: prompts
    )
    monkeypatch.setattr(
        "sase.config.load_merged_config",
        lambda: {"macro_aliases": {"o": "m_opus"}},
    )
    monkeypatch.setattr(
        "sase.macro.local_trust.blocked_local_macro_message", lambda *_a, **_k: None
    )

    for text in ("#m_opus", "#o"):
        assert analyze_sase_block(text, project_targets=_targets()).sets_model, text
