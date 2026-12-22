"""Macro catalog, directive, and model probes for a rendered SASE block."""

from __future__ import annotations

from typing import Any

from sase.bead._work_sase_block_errors import SaseBlockCompileError
from sase.macro._exceptions import DirectiveError, MacroError
from sase.macro.cmdsub_source import generated_provenance
from sase.macro.models import Macro
from sase.macro.sase_block import SaseBlockAnalysis


def effective_macro_catalog(project: str | None) -> dict[str, Macro]:
    """Return the effective project's expandable macro catalog.

    Workflows that carry a prompt part are projected to macros so declared
    swarms and probes see the same definitions the launcher resolves.
    """
    from sase.macro.loader import get_all_macros, get_all_prompts
    from sase.macro.project_identity import canonical_macro_project

    canonical_project = canonical_macro_project(project) if project else None
    loader_project = None if canonical_project == "home" else canonical_project
    macro_catalog: dict[str, Macro] = dict(get_all_macros(project=loader_project))
    for name, wf in get_all_prompts(project=loader_project).items():
        if name not in macro_catalog and wf.has_prompt_part():
            macro_catalog[name] = Macro(
                name=name,
                content=wf.get_prompt_part_content(),
                inputs=wf.inputs,
                source_path=wf.source_path,
                tags=wf.tags,
                description=wf.description,
                local_macros=wf.macros,
                skill_name=wf.skill_name,
                memory_type=wf.memory_type,
                discovery_rank=wf.discovery_rank,
                trust=wf.trust,
                task_dispatch=wf.task_dispatch,
            )
    return macro_catalog


def validate_and_probe_directives(
    rendered_block: str,
    *,
    rendered_analysis: SaseBlockAnalysis,
    project: str | None,
    launch_authorship: str,
) -> tuple[Any, Any]:
    from sase.macro import process_macro_references
    from sase.macro.directives import extract_prompt_directives
    from sase.macro.processor import LAUNCH_DEFERRED_MACRO_NAMES

    try:
        _, direct_directives = extract_prompt_directives(
            rendered_block,
            strip_disabled_markers=False,
        )
    except (DirectiveError, MacroError) as exc:
        raise SaseBlockCompileError(str(exc)) from exc

    macro_catalog = effective_macro_catalog(project)

    defer_names = set(LAUNCH_DEFERRED_MACRO_NAMES) | {"bob"}
    for macro in rendered_analysis.macros:
        if any(arg.unresolved for arg in macro.args):
            defer_names.add(macro.name)

    try:
        probe_expanded = process_macro_references(
            rendered_block,
            macro_catalog=macro_catalog,
            defer_macro_names=defer_names,
            raise_on_error=True,
            cmdsub_provenance=generated_provenance(launch_authorship),
        )
        _, probe_directives = extract_prompt_directives(
            probe_expanded,
            strip_disabled_markers=False,
        )
    except (DirectiveError, MacroError) as exc:
        raise SaseBlockCompileError(str(exc)) from exc

    if (
        direct_directives.repeat_count is not None
        or probe_directives.repeat_count is not None
    ):
        raise SaseBlockCompileError(
            "Single-worker SASE block cannot use %repeat fan-out"
        )

    return direct_directives, probe_directives


def infer_model_arg_value(
    analysis: SaseBlockAnalysis,
    *,
    project: str | None,
) -> str | None:
    from sase.macro.loader import get_all_prompts
    from sase.macro.project_identity import canonical_macro_project

    canonical_project = canonical_macro_project(project) if project else None
    loader_project = None if canonical_project == "home" else canonical_project
    prompts = get_all_prompts(project=loader_project)

    for macro in analysis.macros:
        if not macro.sets_model:
            continue
        wf = prompts.get(macro.resolved_name or macro.name)
        if wf is None:
            continue
        non_kw_inputs = [
            inp for inp in wf.inputs if not inp.is_step_input and not inp.keyword_only
        ]
        positional_idx = 0
        for arg in macro.args:
            target_inp = None
            if arg.name is not None:
                target_inp = wf.get_input_by_name(arg.name)
            else:
                if positional_idx < len(non_kw_inputs):
                    target_inp = non_kw_inputs[positional_idx]
                positional_idx += 1
            if target_inp is not None and target_inp.value_role == "model":
                return arg.value
    return None
