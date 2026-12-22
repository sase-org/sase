"""Single-worker SASE block compiler for ``sase bead work``."""

from __future__ import annotations

from collections.abc import Sequence
from contextlib import nullcontext
from dataclasses import dataclass
from typing import Any

from jinja2 import TemplateError

from sase.bead._work_sase_block_authored import (
    check_local_macro_trust,
    reject_multi_worker_or_unresolved,
    verify_project_override_agreement,
)
from sase.bead._work_sase_block_errors import SaseBlockCompileError
from sase.bead._work_sase_block_jinja import (
    DEFERRED_RUNTIME_VARS,
    shield_deferred_jinja,
)
from sase.bead._work_sase_block_probe import (
    effective_macro_catalog,
    infer_model_arg_value,
    validate_and_probe_directives,
)
from sase.bead._work_sase_block_rendered import verify_rendered_block
from sase.bead.model import Issue, IssueType
from sase.bead.work_prompt import (
    contains_top_level_segment_separator,
    phase_requires_plan,
    task_model_directive_value,
    validate_vcs_context,
    vcs_launch_prefix,
)
from sase.bead.work_types import ResearchPromptPlan, VCSLaunchContext
from sase.macro._directive_edit_model import format_model_directive
from sase.macro._exceptions import DirectiveError, MacroError
from sase.macro.cmdsub_source import (
    GeneratedTextGuard,
    GeneratedTextLeakError,
    assert_no_generated_text_residue,
    resolve_provenance,
)
from sase.macro.read_only import read_only_expansion
from sase.macro.runtime_context import bind_runtime_template_vars
from sase.macro.sase_block import (
    SaseBlockAnalysis,
    SaseBlockDiagnostic,
    analyze_sase_block,
)
from sase.macro.source_render import render_source_template


@dataclass(frozen=True)
class CompiledSaseBlock:
    """Compiled single-worker task prompt plus resolved launch metadata."""

    query: str
    model: str
    is_planner: bool
    authored_analysis: SaseBlockAnalysis
    rendered_analysis: SaseBlockAnalysis
    swarm_plan: ResearchPromptPlan | None = None


def has_sase_block(issue: Issue) -> bool:
    """Return whether *issue* is a ``bob`` task with a present ``sase_block``."""
    return (
        issue.issue_type is IssueType.TASK
        and issue.task_type == "bob"
        and "sase_block" in issue.task_type_fields
    )


def compile_sase_block_task_prompt(
    issue: Issue,
    *,
    vcs_context: VCSLaunchContext,
    macro_project: str | None = None,
    feedback: str | None = None,
    dry_run: bool = False,
) -> CompiledSaseBlock:
    """Validate, render, and compile a single-worker ``sase_block`` task."""
    validate_vcs_context(vcs_context)
    if not has_sase_block(issue):
        raise SaseBlockCompileError(
            f"task {issue.id} does not carry a bob sase_block field"
        )
    raw_block = issue.task_type_fields.get("sase_block")
    if not isinstance(raw_block, str):
        raise SaseBlockCompileError(
            f"task {issue.id} has non-string sase_block metadata"
        )

    feedback_text = feedback.strip() if feedback else ""
    if feedback_text and contains_top_level_segment_separator(feedback_text):
        raise SaseBlockCompileError(
            "task launch feedback cannot contain a top-level '---' "
            "prompt segment separator"
        )

    # Pass 1: project/syntax discovery before loading effective-project macros.
    discovery = analyze_sase_block(raw_block, include_macros=False)
    _raise_on_error_diagnostics(discovery, task_id=issue.id)
    verify_project_override_agreement(
        discovery,
        issue_id=issue.id,
        vcs_context=vcs_context,
    )

    effective_macro_project = (
        macro_project if macro_project is not None else vcs_context.project_name
    )

    # Pass 2: effective-project semantic analysis of the authored block.
    authored_analysis = analyze_sase_block(
        raw_block,
        project=effective_macro_project,
    )
    _raise_on_error_diagnostics(authored_analysis, task_id=issue.id)
    check_local_macro_trust(authored_analysis, project=effective_macro_project)
    swarm_mode = bool(authored_analysis.dispatch_macros)
    if swarm_mode:
        from sase.bead.work_sase_swarm import check_swarm_composition

        check_swarm_composition(authored_analysis, task_id=issue.id)
    else:
        reject_multi_worker_or_unresolved(authored_analysis, task_id=issue.id)

    stripped_block = _strip_spans(
        raw_block,
        [(ref.start, ref.end) for ref in authored_analysis.leading_project_refs],
    )

    provenance = resolve_provenance(None)
    read_only_ctx = read_only_expansion() if dry_run else nullcontext()
    with read_only_ctx:
        rendered_block = _render_authored_block(
            stripped_block,
            bead_id=issue.id,
            provenance=provenance,
        )

    rendered_analysis = analyze_sase_block(
        rendered_block,
        project=effective_macro_project,
    )
    _raise_on_error_diagnostics(rendered_analysis, task_id=issue.id)
    verify_rendered_block(
        authored_analysis,
        rendered_analysis,
        authored_block=raw_block,
        rendered_block=rendered_block,
        task_id=issue.id,
    )

    if swarm_mode:
        from sase.bead.work_sase_swarm import compile_sase_block_swarm

        with read_only_expansion():
            swarm_plan = compile_sase_block_swarm(
                issue,
                rendered_block=rendered_block,
                rendered_analysis=rendered_analysis,
                vcs_context=vcs_context,
                macro_catalog=effective_macro_catalog(effective_macro_project),
                feedback=feedback_text,
                launch_authorship=provenance.launch_authorship,
            )
        return CompiledSaseBlock(
            query=swarm_plan.query,
            model="",
            is_planner=False,
            authored_analysis=authored_analysis,
            rendered_analysis=rendered_analysis,
            swarm_plan=swarm_plan,
        )

    with read_only_expansion():
        direct_directives, probe_directives = validate_and_probe_directives(
            rendered_block,
            rendered_analysis=rendered_analysis,
            project=effective_macro_project,
            launch_authorship=provenance.launch_authorship,
        )

    model_directives = [
        directive
        for directive in rendered_analysis.directives
        if directive.canonical_name == "model"
    ]
    model_line: str | None
    if len(model_directives) > 1:
        raise SaseBlockCompileError(
            f"SASE block for task {issue.id} specifies multiple %model directives"
        )
    if len(model_directives) == 1:
        if (
            infer_model_arg_value(
                rendered_analysis,
                project=effective_macro_project,
            )
            is not None
        ):
            raise SaseBlockCompileError(
                f"SASE block for task {issue.id} specifies both %model "
                "directive and a model-setting macro"
            )
        directive = model_directives[0]
        raw_directive = rendered_block[directive.start : directive.end]
        directive_model = direct_directives.model or ""
        display_model = _display_model_token(directive_model)
        if direct_directives.model_alias_overrides or not directive_model:
            model_line = raw_directive
        else:
            model_line = format_model_directive(display_model, short=True)
        actual_model = display_model or raw_directive
        body_text = _strip_spans(
            rendered_block,
            [(directive.start, directive.end)],
        )
    elif probe_directives.model:
        model_line = None
        actual_model = _display_model_token(probe_directives.model)
        body_text = rendered_block
    elif rendered_analysis.sets_model:
        model_line = None
        actual_model = infer_model_arg_value(
            rendered_analysis,
            project=effective_macro_project,
        ) or task_model_directive_value(issue.model, size=issue.size)
        body_text = rendered_block
    else:
        actual_model = task_model_directive_value(issue.model, size=issue.size)
        model_line = format_model_directive(actual_model, short=True)
        body_text = rendered_block

    lines = [
        vcs_launch_prefix(vcs_context.vcs_workflow, vcs_context.project_name),
        f"%id(!{issue.id}, bead={issue.id})",
    ]
    if model_line is not None:
        lines.append(model_line)

    if not rendered_analysis.worker_macros:
        from sase.bead.macros import BeadMacroNotFoundError, resolve_work_task_macro

        try:
            work_task_macro = resolve_work_task_macro(project=macro_project)
        except (BeadMacroNotFoundError, ValueError) as exc:
            raise SaseBlockCompileError(str(exc)) from exc
        lines.append(f"#{work_task_macro.name}:{issue.id}")

    trimmed_body = _trim_blank_edges(body_text)
    if trimmed_body:
        lines.append(trimmed_body)

    has_planning_marker = bool(rendered_analysis.planning_markers)
    needs_auto_plan = (not has_planning_marker) and phase_requires_plan(issue.size)
    if needs_auto_plan:
        lines.append("#plan")

    if feedback_text:
        lines.append(feedback_text)

    return CompiledSaseBlock(
        query="\n".join(lines),
        model=actual_model,
        is_planner=has_planning_marker or needs_auto_plan,
        authored_analysis=authored_analysis,
        rendered_analysis=rendered_analysis,
    )


def _format_diagnostic_errors(errors: Sequence[SaseBlockDiagnostic]) -> str:
    return "; ".join(f"[{err.code}] {err.message}" for err in errors)


def _raise_on_error_diagnostics(
    analysis: SaseBlockAnalysis,
    *,
    task_id: str,
) -> None:
    errors = analysis.errors
    if errors:
        raise SaseBlockCompileError(
            f"Invalid SASE block for task {task_id}: "
            f"{_format_diagnostic_errors(errors)}"
        )


def _render_authored_block(
    template: str,
    *,
    bead_id: str,
    provenance: Any,
) -> str:
    from sase.macro._jinja import get_global_template_vars

    guard = GeneratedTextGuard()
    with bind_runtime_template_vars({"bead_id": bead_id}):
        globals_now = get_global_template_vars()
        deferred_vars = set(DEFERRED_RUNTIME_VARS)
        if "root" not in globals_now:
            deferred_vars.add("root")

        prepared = shield_deferred_jinja(
            template,
            deferred_vars=deferred_vars,
            guard=guard,
            syntax_error_cls=SaseBlockCompileError,
        )
        try:
            rendered = render_source_template(
                prepared,
                {"bead_id": bead_id},
                provenance=provenance,
                guard=guard,
            )
            unwrapped = guard.unwrap(rendered)
            assert_no_generated_text_residue(
                unwrapped, boundary="sase_block compilation"
            )
        except (
            TemplateError,
            GeneratedTextLeakError,
            DirectiveError,
            MacroError,
        ) as exc:
            raise SaseBlockCompileError(
                f"Failed to render SASE block for task {bead_id}: {exc}"
            ) from exc
    return unwrapped


def _display_model_token(model: str) -> str:
    from sase.llm_provider.config import model_alias_names

    if model and not model.startswith("@") and model in model_alias_names():
        return f"@{model}"
    return model


def _strip_spans(text: str, spans: Sequence[tuple[int, int]]) -> str:
    """Remove exact ``(start, end)`` spans and clean resulting whitespace."""
    if not spans:
        return text

    merged: list[tuple[int, int]] = []
    for start, end in sorted(spans):
        if start >= end:
            continue
        if not merged or start > merged[-1][1]:
            merged.append((start, end))
        else:
            prev_start, prev_end = merged[-1]
            merged[-1] = (prev_start, max(prev_end, end))

    if not merged:
        return text

    removal_ranges: list[tuple[int, int]] = []
    line_start = 0
    span_idx = 0
    text_len = len(text)
    while line_start < text_len:
        nl = text.find("\n", line_start)
        line_end = text_len if nl == -1 else nl + 1
        line_spans: list[tuple[int, int]] = []
        while span_idx < len(merged) and merged[span_idx][1] <= line_start:
            span_idx += 1
        look = span_idx
        while look < len(merged) and merged[look][0] < line_end:
            s, e = merged[look]
            line_spans.append((max(s, line_start), min(e, line_end)))
            look += 1
        if not line_spans:
            line_start = line_end
            continue

        # Check whether anything non-whitespace remains on this line.
        parts: list[str] = []
        cur = line_start
        for s, e in line_spans:
            parts.append(text[cur:s])
            cur = e
        parts.append(text[cur:line_end])
        if "".join(parts).strip() == "":
            # Remove the whole line; if it's the last line without a trailing
            # newline and there is a preceding newline, drop the line cleanly.
            removal_ranges.append((line_start, line_end))
        else:
            content_end = (
                line_end - 1
                if line_end > 0 and text[line_end - 1] == "\n"
                else line_end
            )
            for s, e in line_spans:
                adj_start, adj_end = s, e
                if adj_end < content_end and text[adj_end] in (" ", "\t"):
                    while adj_end < content_end and text[adj_end] in (" ", "\t"):
                        adj_end += 1
                elif adj_start > line_start and text[adj_start - 1] in (" ", "\t"):
                    while adj_start > line_start and text[adj_start - 1] in (" ", "\t"):
                        adj_start -= 1
                removal_ranges.append((adj_start, adj_end))
        line_start = line_end

    # Merge any overlapping removal ranges and slice out.
    final_ranges: list[tuple[int, int]] = []
    for s, e in sorted(removal_ranges):
        if not final_ranges or s > final_ranges[-1][1]:
            final_ranges.append((s, e))
        else:
            ps, pe = final_ranges[-1]
            final_ranges[-1] = (ps, max(pe, e))

    out: list[str] = []
    pos = 0
    for s, e in final_ranges:
        out.append(text[pos:s])
        pos = e
    out.append(text[pos:])
    return "".join(out)


def _trim_blank_edges(text: str) -> str:
    lines = text.splitlines()
    while lines and not lines[0].strip():
        lines.pop(0)
    while lines and not lines[-1].strip():
        lines.pop()
    return "\n".join(lines)


__all__ = [
    "CompiledSaseBlock",
    "SaseBlockCompileError",
    "compile_sase_block_task_prompt",
    "has_sase_block",
]
