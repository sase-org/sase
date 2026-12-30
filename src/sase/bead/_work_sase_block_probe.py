"""Macro catalog, directive, and model probes for a rendered SASE block."""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

from sase.bead._work_sase_block_errors import (
    FAN_OUT,
    SaseBlockCompileError,
    SaseBlockRecipeError,
    UNDECLARED_SWARM,
    UNSUPPORTED_IF,
    UNSUPPORTED_PROC,
)
from sase.macro._exceptions import DirectiveError, MacroError
from sase.macro.cmdsub_source import generated_provenance
from sase.macro.models import Macro
from sase.macro.sase_block import SaseBlockAnalysis

if TYPE_CHECKING:
    from sase.macro.directives import PromptDirectives


@dataclass(frozen=True)
class DirectiveProbe:
    """What the block's own text and its expansion each direct."""

    direct: PromptDirectives
    expanded: PromptDirectives
    #: Calls left unexpanded, so their directives show only in the analysis.
    deferred_names: frozenset[str]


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
) -> DirectiveProbe:
    from sase.agent.multi_prompt import split_segments_protecting_fences
    from sase.bead._work_sase_block_authored import find_unsupported_typed_directive
    from sase.macro.directives import (
        extract_prompt_directives,
        plan_prompt_fanout_variants,
    )
    from sase.macro.processor import (
        LAUNCH_DEFERRED_MACRO_NAMES,
        process_macro_references_with_catalog,
    )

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
        probe_expanded = process_macro_references_with_catalog(
            rendered_block,
            macro_catalog,
            preserve_segment_separators=True,
            defer_macro_names=defer_names,
            raise_on_error=True,
            cmdsub_provenance=generated_provenance(launch_authorship),
        )
    except (DirectiveError, MacroError) as exc:
        raise SaseBlockCompileError(str(exc)) from exc

    expanded_segments = [
        segment
        for segment in split_segments_protecting_fences(probe_expanded)
        if segment.strip()
    ]
    if len(expanded_segments) > 1:
        raise SaseBlockRecipeError(
            "Single-worker SASE block expands to more than one agent without a "
            "declared swarm",
            safe_reason=UNDECLARED_SWARM,
        )

    try:
        expanded_fanout = plan_prompt_fanout_variants(probe_expanded)
        _, probe_directives = extract_prompt_directives(
            probe_expanded,
            strip_disabled_markers=False,
        )
    except (DirectiveError, MacroError) as exc:
        raise SaseBlockCompileError(str(exc)) from exc

    if expanded_fanout is not None:
        raise SaseBlockRecipeError(
            "Single-worker SASE block expands to fan-out syntax without a "
            "declared swarm",
            safe_reason=FAN_OUT,
        )
    if (
        direct_directives.proc_code is not None
        or probe_directives.proc_code is not None
    ):
        raise SaseBlockRecipeError(
            "Single-worker SASE block cannot use %proc",
            safe_reason=UNSUPPORTED_PROC,
        )
    if direct_directives.if_code is not None or probe_directives.if_code is not None:
        raise SaseBlockRecipeError(
            "Single-worker SASE block cannot use script guard %if::",
            safe_reason=UNSUPPORTED_IF,
        )
    for text in (rendered_block, probe_expanded):
        violation = find_unsupported_typed_directive(text)
        if violation == "proc":
            raise SaseBlockRecipeError(
                "Single-worker SASE block cannot use %proc",
                safe_reason=UNSUPPORTED_PROC,
            )
        if violation == "script_if":
            raise SaseBlockRecipeError(
                "Single-worker SASE block cannot use script guard %if::",
                safe_reason=UNSUPPORTED_IF,
            )

    if (
        direct_directives.repeat_count is not None
        or probe_directives.repeat_count is not None
    ):
        raise SaseBlockRecipeError(
            "Single-worker SASE block cannot use %repeat fan-out",
            safe_reason="the block repeats its worker",
        )

    return DirectiveProbe(
        direct=direct_directives,
        expanded=probe_directives,
        deferred_names=frozenset(defer_names),
    )
