"""Which model a compiled ``sase_block`` worker runs on."""

from __future__ import annotations

import pytest

from sase.bead._work_sase_block_errors import SaseBlockRecipeError
from sase.bead.model import PhaseSize
from sase.bead.work_sase_block import (
    CompiledSaseBlock,
    SaseBlockCompileError,
    compile_sase_block_task_prompt,
)
from sase.macro.models import InputArg, InputType, Macro, macro_to_workflow
from tests.test_bead.work_sase_block_helpers import (
    bob_task,
    sample_prompts,
    to_macro,
    vcs,
)

from tests.test_bead import work_sase_block_helpers as helpers

_REVIEWERS = InputArg(
    name="models",
    type=InputType.WORD,
    default="codex/gpt-6.3-astra",
    named_type="model",
    value_role="model",
    repeatable=True,
)
_EXTRA = (
    Macro(
        name="grill", content="Have {{ models }} review the plan.", inputs=[_REVIEWERS]
    ),
    Macro(name="m_opus", content="%model:opus"),
    Macro(name="m_medium_sonnet", content="%m(medium=sonnet)"),
    Macro(
        name="maybe_model",
        content="{% if model %}%m:{{ model }}{% endif %}\nGo.",
        inputs=[InputArg(name="model", type=InputType.LINE, default="")],
    ),
)


@pytest.fixture(autouse=True)
def _catalogs(monkeypatch: pytest.MonkeyPatch) -> None:
    helpers.install_pinned_compiler_catalogs(monkeypatch)
    prompts = {
        **sample_prompts(),
        **{macro.name: macro_to_workflow(macro) for macro in _EXTRA},
    }
    macros = {name: to_macro(wf) for name, wf in prompts.items()}
    monkeypatch.setattr(
        "sase.macro.loader.get_all_prompts", lambda project=None: prompts
    )
    monkeypatch.setattr("sase.macro.loader.get_all_macros", lambda project=None: macros)


def _compile(block: str) -> CompiledSaseBlock:
    return compile_sase_block_task_prompt(
        bob_task(size=PhaseSize.LARGE, model="@xlarge", sase_block=block),
        vcs_context=vcs(),
        dry_run=True,
    )


def _model_lines(compiled: CompiledSaseBlock) -> list[str]:
    return [line for line in compiled.query.splitlines() if line.startswith("%m")]


@pytest.mark.parametrize(
    ("block", "model", "lines"),
    [
        # A reviewer is not the worker.
        ("%m:sonnet #grill:opus #plan", "sonnet", ["%m:sonnet"]),
        ("#grill:opus,sonnet #plan", "@xlarge", ["%m:@xlarge"]),
        ("#grill #plan", "@xlarge", ["%m:@xlarge"]),
        # A body that sets the model keeps it, with no second line.
        ("#m_opus #plan", "opus", []),
        ("#m_medium_sonnet #plan", "%m(medium=sonnet)", []),
        ("%m(medium=sonnet) #plan", "%m(medium=sonnet)", ["%m(medium=sonnet)"]),
        ("#maybe_model:opus", "opus", []),
        ("#maybe_model #plan", "@xlarge", ["%m:@xlarge"]),
    ],
)
def test_worker_model(block: str, model: str, lines: list[str]) -> None:
    compiled = _compile(block)
    assert compiled.model == model
    assert _model_lines(compiled) == lines


@pytest.mark.parametrize(
    "block",
    [
        "%m:sonnet #m_opus #plan",
        "%m:sonnet %m:opus",
        "#m_opus #pick_model:sonnet",
    ],
)
def test_two_real_models_are_refused(block: str) -> None:
    with pytest.raises(SaseBlockRecipeError, match="multiple_models") as excinfo:
        _compile(block)
    assert excinfo.value.safe_reason == "the block sets the model twice"


def test_a_conditional_second_model_is_still_refused() -> None:
    with pytest.raises(SaseBlockCompileError):
        _compile("%m:sonnet #maybe_model:opus")


def test_a_deferred_setter_stays_in_place() -> None:
    compiled = _compile("#maybe_model:{{ wait }} Do it")
    assert compiled.model == "set by #maybe_model"
    assert _model_lines(compiled) == []
    assert "#maybe_model:{{ wait }}" in compiled.query


@pytest.mark.parametrize(
    "block",
    [
        "%m:sonnet #maybe_model:{{ wait }}",
        "#m_opus #maybe_model:{{ wait }}",
        "#m_medium_sonnet #maybe_model:{{ wait }}",
        "#maybe_model:{{ wait }} #maybe_model:{{ n }}",
    ],
)
def test_a_deferred_setter_conflicts_with_another(block: str) -> None:
    with pytest.raises(SaseBlockRecipeError, match="#maybe_model"):
        _compile(block)


@pytest.mark.parametrize(
    ("block", "is_recipe"),
    [("#bd/work_task: other-99", True), ("#bd/work_task: $(echo other-99)", False)],
)
def test_a_command_can_be_at_fault_for_a_rendered_block(
    monkeypatch: pytest.MonkeyPatch, block: str, is_recipe: bool
) -> None:
    monkeypatch.setenv("SASE_PROMPT_AUTHORSHIP", "human")
    with pytest.raises(SaseBlockCompileError, match="conflicts with task") as excinfo:
        compile_sase_block_task_prompt(bob_task(sase_block=block), vcs_context=vcs())
    assert isinstance(excinfo.value, SaseBlockRecipeError) is is_recipe
