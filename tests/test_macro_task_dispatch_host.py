"""Host-contract coverage: task_dispatch retention and bead_id binding."""

from __future__ import annotations

import json
from dataclasses import replace
from pathlib import Path

from sase.core.rust import require_rust_binding
from sase.macro.models import (
    InputArg,
    InputType,
    Macro,
    MacroValidationError,
    UNSET,
    macro_to_workflow,
)
from sase.macro.prompt_frontmatter import PromptFrontmatter
from sase.macro.task_dispatch import task_dispatch_from_mapping
from sase.macro.workflow_models import Workflow


def _inputs() -> list[InputArg]:
    return [
        InputArg(name="prompt", type=InputType.TEXT, default=UNSET),
        InputArg(name="bead_id", type=InputType.WORD, default=None),
        InputArg(name="plan", type=InputType.BOOL, default=False),
        InputArg(name="linker", type=InputType.BOOL, default=False),
    ]


def _raw() -> dict:
    return {
        "prompt_input": "prompt",
        "bead_input": "bead_id",
        "delivery_kind": "research",
        "output_stores": ["research", "agents"],
        "plan_arg": "plan",
        "linker_args": ["linker"],
    }


def test_core_bindings_are_importable() -> None:
    assert callable(require_rust_binding("validate_task_dispatch"))
    assert callable(require_rust_binding("analyze_sase_block"))


def test_parse_valid_dispatch() -> None:
    dispatch = task_dispatch_from_mapping({"task_dispatch": _raw()}, _inputs())
    assert dispatch is not None
    assert dispatch.prompt_input == "prompt"
    assert dispatch.to_mapping() == _raw()


def _parent_plan_inputs(*, short: bool) -> list[InputArg]:
    inputs = [
        InputArg(name="prompt", type=InputType.TEXT, default=UNSET),
        InputArg(name="bead_id", type=InputType.WORD, default=None),
        InputArg(name="plan", type=InputType.BOOL, default=False),
        InputArg(name="linker", type=InputType.BOOL, default=False),
    ]
    if not short:
        inputs.extend(
            [
                InputArg(name="image", type=InputType.BOOL, default=False),
                InputArg(name="diagrams", type=InputType.BOOL, default=None),
                InputArg(name="audio", type=InputType.BOOL, default=False),
            ]
        )
    return inputs


def _parent_plan_raw(*, short: bool) -> dict:
    linker_args = ["linker"] if short else ["linker", "image", "diagrams", "audio"]
    return {
        "prompt_input": "prompt",
        "bead_input": "bead_id",
        "delivery_kind": "research",
        "output_stores": ["research", "agents"],
        "plan_arg": "plan",
        "linker_args": linker_args,
    }


def test_parent_plan_declaration_round_trips() -> None:
    for short in (True, False):
        dispatch = task_dispatch_from_mapping(
            {"task_dispatch": _parent_plan_raw(short=short)},
            _parent_plan_inputs(short=short),
        )
        assert dispatch is not None
        assert dispatch.to_mapping() == _parent_plan_raw(short=short)


def test_parse_absent_is_none() -> None:
    assert task_dispatch_from_mapping({"task_dispatch": None}, _inputs()) is None
    assert task_dispatch_from_mapping(None, _inputs()) is None


def test_macro_and_workflow_carry_dispatch() -> None:
    dispatch = task_dispatch_from_mapping({"task_dispatch": _raw()}, _inputs())
    macro = Macro(
        name="research_swarm",
        content="hi",
        inputs=_inputs(),
        task_dispatch=dispatch,
    )
    assert macro.task_dispatch is not None
    workflow = macro_to_workflow(macro)
    assert isinstance(workflow, Workflow)
    assert workflow.task_dispatch == dispatch


def test_prompt_frontmatter_round_trip_and_clear() -> None:
    raw = (
        "---\n"
        "name: x\n"
        "input:\n"
        "  prompt: text\n"
        "  bead_id: {type: word, default: null}\n"
        "task_dispatch:\n"
        "  prompt_input: prompt\n"
        "  bead_input: bead_id\n"
        "  delivery_kind: research\n"
        "  output_stores: [research]\n"
        "  plan_arg: plan\n"
        "  linker_args: [linker]\n"
        "---"
    )
    model = PromptFrontmatter.parse(raw)
    assert model.task_dispatch is not None
    assert model.field_value("task_dispatch") == model.task_dispatch
    assert "task_dispatch" in model.present_fields()
    assert "task_dispatch" in model.to_mapping()
    reparsed = PromptFrontmatter.parse(model.serialize())
    assert reparsed.task_dispatch == model.task_dispatch
    model.clear_field("task_dispatch")
    assert model.task_dispatch is None
    assert "task_dispatch" not in model.to_mapping()


def test_build_named_args_binds_bead_id(monkeypatch) -> None:
    from sase.axe.run_agent_exec import _build_named_args
    from tests._agent_output_variable_context_fixtures import make_consumer_context

    monkeypatch.setenv("SASE_BEAD_ID", "dev-7.2")
    ctx = make_consumer_context({})
    assert _build_named_args(ctx)["bead_id"] == "dev-7.2"


def test_build_named_args_leaves_bead_absent_when_unbound(monkeypatch) -> None:
    from sase.axe.run_agent_exec import _build_named_args
    from tests._agent_output_variable_context_fixtures import make_consumer_context

    monkeypatch.delenv("SASE_BEAD_ID", raising=False)
    monkeypatch.delenv("SASE_PHASE_BEAD_ID", raising=False)
    monkeypatch.delenv("SASE_ARTIFACTS_DIR", raising=False)
    ctx = make_consumer_context({})
    assert "bead_id" not in _build_named_args(ctx)


def test_build_named_args_uses_context_artifacts_dir(
    tmp_path: Path, monkeypatch
) -> None:
    from sase.axe.run_agent_exec import _build_named_args
    from tests._agent_output_variable_context_fixtures import make_consumer_context

    monkeypatch.delenv("SASE_BEAD_ID", raising=False)
    monkeypatch.delenv("SASE_PHASE_BEAD_ID", raising=False)
    monkeypatch.delenv("SASE_ARTIFACTS_DIR", raising=False)
    (tmp_path / "agent_meta.json").write_text(
        json.dumps({"bead_id": "dev-from-meta"}), encoding="utf-8"
    )
    ctx = replace(make_consumer_context({}), artifacts_dir=str(tmp_path))
    assert _build_named_args(ctx)["bead_id"] == "dev-from-meta"


def test_runtime_template_vars_carry_bead_id(monkeypatch) -> None:
    from sase.macro.runtime_context import (
        bind_runtime_template_vars,
        get_runtime_template_vars,
    )

    monkeypatch.setenv("SASE_BEAD_ID", "dev-7.2")
    from sase.bead.assigned_bead import resolve_assigned_bead_id

    bead_id = resolve_assigned_bead_id()
    assert bead_id == "dev-7.2"
    with bind_runtime_template_vars({"bead_id": bead_id}):
        assert get_runtime_template_vars()["bead_id"] == "dev-7.2"


def test_namespaced_copies_preserve_dispatch() -> None:
    from sase.macro._loader_sources_common import namespace_macro
    from sase.macro.workflow_loader_definition import namespace_workflow

    dispatch = task_dispatch_from_mapping({"task_dispatch": _raw()}, _inputs())
    macro = Macro(
        name="swarm",
        content="hi",
        inputs=_inputs(),
        task_dispatch=dispatch,
    )
    assert namespace_macro("dev", macro).task_dispatch == dispatch
    workflow = macro_to_workflow(macro)
    namespaced = namespace_workflow("dev", workflow)
    assert namespaced.task_dispatch == dispatch
    assert namespaced.name == "dev/research_swarm" or namespaced.name.startswith("dev/")


def test_invalid_dispatch_is_rejected_not_downgraded() -> None:
    import pytest

    bad = dict(_raw())
    bad["delivery_kind"] = "agents"
    with pytest.raises(MacroValidationError, match="expected `research`"):
        task_dispatch_from_mapping({"task_dispatch": bad}, _inputs())

    bad_stores = dict(_raw())
    bad_stores["output_stores"] = ["research", "research"]
    with pytest.raises(MacroValidationError, match="duplicate store"):
        task_dispatch_from_mapping({"task_dispatch": bad_stores}, _inputs())

    with pytest.raises(
        MacroValidationError, match=r"src.md: task_dispatch\.delivery_kind"
    ):
        task_dispatch_from_mapping(
            {"task_dispatch": bad}, _inputs(), source_path="src.md"
        )


def test_rendered_prompt_with_and_without_bead() -> None:
    from sase.macro._jinja import get_global_template_vars
    from sase.macro.runtime_context import bind_runtime_template_vars
    from sase.macro.source_render import render_source_template
    from sase.macro.cmdsub_source import (
        GeneratedTextGuard,
        resolve_provenance,
    )

    provenance = resolve_provenance(None)
    guard = GeneratedTextGuard()
    with bind_runtime_template_vars({"bead_id": "dev-7.2"}):
        out = render_source_template(
            "bead {{ bead_id }}",
            {},
            provenance=provenance,
            guard=guard,
        )
        assert "dev-7.2" in guard.unwrap(out)
    # Unbound stays absent: StrictUndefined raises without the key.
    from jinja2 import UndefinedError

    import pytest

    guard2 = GeneratedTextGuard()
    with bind_runtime_template_vars({}):
        assert "bead_id" not in get_global_template_vars()
        with pytest.raises(UndefinedError):
            render_source_template(
                "bead {{ bead_id }}",
                {},
                provenance=provenance,
                guard=guard2,
            )
