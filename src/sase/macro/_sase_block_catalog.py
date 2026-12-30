"""Encode project targets and macro definitions for ``analyze_sase_block``."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from sase.macro.task_dispatch import TaskDispatch

if TYPE_CHECKING:
    from sase.macro._catalog_models import StructuredCatalogEntry
    from sase.macro.models import Macro
    from sase.macro.workflow_models import Workflow
    from sase.project_tags.catalog import ProjectTagTarget


@dataclass
class MacroWires:
    """Macro metadata, and the bodies that say what a call really does."""

    entries: list[dict[str, Any]] = field(default_factory=list)
    #: Prompt-part text by called name. An alias carries its target's body.
    bodies: dict[str, str] = field(default_factory=dict)


def resolve_project_target_wires(
    project_targets: Sequence[ProjectTagTarget | Mapping[str, Any]] | None,
) -> list[dict[str, Any]]:
    if project_targets is None:
        from sase.project_tags.catalog import load_project_tag_catalog

        return [dict(item) for item in load_project_tag_catalog().wire_targets()]

    wires: list[dict[str, Any]] = []
    for target in project_targets:
        if hasattr(target, "to_wire"):
            wires.append(dict(target.to_wire()))  # type: ignore[union-attr]
        elif isinstance(target, Mapping):
            wires.append(dict(target))
        else:
            raise TypeError(
                f"Expected ProjectTagTarget or mapping, got {type(target).__name__}"
            )
    return wires


def serialize_supplied_macros(
    macros: (
        Sequence[Workflow | Macro | StructuredCatalogEntry | Mapping[str, Any]]
        | Mapping[str, Workflow | Macro | StructuredCatalogEntry | Mapping[str, Any]]
    ),
) -> MacroWires:
    named = (
        [(str(name), item) for name, item in macros.items()]
        if isinstance(macros, Mapping)
        else [(None, item) for item in macros]
    )
    wires = MacroWires()
    for name, item in named:
        wire = _macro_definition_to_wire(item, name_override=name)
        wires.entries.append(wire)
        body = _macro_definition_body(item)
        if body is not None:
            wires.bodies[str(wire["name"])] = body
    return wires


def load_project_macro_wires(
    *,
    project: str | None,
    include_aliases: bool,
) -> MacroWires:
    from sase.macro.loader import get_all_prompts
    from sase.macro.local_trust import blocked_local_macro_message
    from sase.macro.project_identity import canonical_macro_project

    canonical_project = canonical_macro_project(project) if project else None
    loader_project = None if canonical_project == "home" else canonical_project
    prompts = get_all_prompts(project=loader_project)

    by_name: dict[str, dict[str, Any]] = {}
    bodies: dict[str, str] = {}
    for name, wf in prompts.items():
        if (
            blocked_local_macro_message(
                name,
                catalog_item=wf,
                project=loader_project,
            )
            is not None
        ):
            continue
        by_name[name] = _workflow_to_assist_wire(name, wf)
        body = _workflow_body(wf)
        if body is not None:
            bodies[name] = body

    if include_aliases:
        _append_alias_wires(by_name, bodies)

    return MacroWires(entries=list(by_name.values()), bodies=bodies)


def _append_alias_wires(
    by_name: dict[str, dict[str, Any]], bodies: dict[str, str]
) -> None:
    try:
        from sase.config import load_merged_config

        aliases = load_merged_config().get("macro_aliases", {})
    except Exception:
        return
    if not isinstance(aliases, Mapping):
        return
    for alias_name, target_name in aliases.items():
        if not isinstance(alias_name, str) or not isinstance(target_name, str):
            continue
        if alias_name in by_name or target_name not in by_name:
            continue
        target_wire = dict(by_name[target_name])
        target_wire["name"] = alias_name
        target_wire["display_label"] = alias_name
        prefix = str(target_wire.get("reference_prefix") or "#")
        target_wire["insertion"] = f"{prefix}{alias_name}"
        by_name[alias_name] = target_wire
        if target_name in bodies:
            bodies[alias_name] = bodies[target_name]


def _workflow_body(wf: Workflow) -> str | None:
    return wf.get_prompt_part_content() if wf.has_prompt_part() else None


def _macro_definition_body(
    item: Workflow | Macro | StructuredCatalogEntry | Mapping[str, Any],
) -> str | None:
    """Return a definition's body; display-only catalog rows carry none."""
    from sase.macro.models import Macro
    from sase.macro.workflow_models import Workflow

    if isinstance(item, Macro):
        return item.content
    return _workflow_body(item) if isinstance(item, Workflow) else None


def _macro_definition_to_wire(
    item: Workflow | Macro | StructuredCatalogEntry | Mapping[str, Any],
    *,
    name_override: str | None = None,
) -> dict[str, Any]:
    from sase.macro._catalog_models import StructuredCatalogEntry
    from sase.macro.models import Macro, macro_to_workflow
    from sase.macro.workflow_models import Workflow

    if isinstance(item, Mapping):
        wire = dict(item)
        if name_override is not None:
            wire.setdefault("name", name_override)
        dispatch = wire.get("task_dispatch")
        if isinstance(dispatch, TaskDispatch):
            wire["task_dispatch"] = dispatch.to_mapping()
        return wire
    if isinstance(item, StructuredCatalogEntry):
        from sase.macro.highlight import macro_arg_assist_entries_to_wire

        [wire] = macro_arg_assist_entries_to_wire([item])
        if name_override is not None:
            wire["name"] = name_override
        return wire
    if isinstance(item, Macro):
        wf = macro_to_workflow(item)
        return _workflow_to_assist_wire(name_override or item.name, wf)
    if isinstance(item, Workflow):
        return _workflow_to_assist_wire(name_override or item.name, item)
    raise TypeError(f"Unsupported macro catalog item type: {type(item).__name__}")


def _workflow_to_assist_wire(name: str, wf: Workflow) -> dict[str, Any]:
    from sase.macro._catalog_format import format_inputs
    from sase.macro._catalog_structured import display_label, structured_inputs
    from sase.macro._input_hint_wire import macro_input_hint_to_wire
    from sase.macro.reference_display import (
        workflow_kind_value,
        workflow_reference_insertion,
        workflow_reference_prefix,
    )

    inputs = structured_inputs(wf.inputs, include_string_defaults=True)
    dispatch = wf.task_dispatch
    dispatch_wire = (
        dispatch.to_mapping() if isinstance(dispatch, TaskDispatch) else dispatch
    )
    return {
        "name": name,
        "display_label": display_label(name),
        "insertion": workflow_reference_insertion(name, wf),
        "reference_prefix": workflow_reference_prefix(wf),
        "kind": workflow_kind_value(wf),
        "source_bucket": "",
        "project": None,
        "tags": sorted(tag.value for tag in wf.tags),
        "task_dispatch": dispatch_wire,
        "input_signature": format_inputs(wf.inputs) or None,
        "inputs": [
            macro_input_hint_to_wire(
                name=inp.name,
                type=inp.type,
                description=inp.description,
                required=inp.required,
                default_display=inp.default_display,
                position=inp.position,
                repeatable=inp.repeatable,
                keyword_only=inp.keyword_only,
                choices=inp.choices,
                named_type=inp.named_type,
                value_role=inp.value_role,
            )
            for inp in inputs
        ],
        "content_preview": None,
        "description": wf.description,
        "source_path_display": None,
        "definition_path": None,
        "definition_range": None,
        "is_skill": wf.skill_name is not None,
        "skill_name": wf.skill_name,
        "memory_type": wf.memory_type,
    }
