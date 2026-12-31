"""Single-worker SASE block compiler for ``sase bead work``."""

from __future__ import annotations

from collections.abc import Iterator, Sequence
from contextlib import contextmanager, nullcontext
from dataclasses import dataclass
import re
from typing import Any

from jinja2 import TemplateError

from sase.bead._work_sase_block_authored import (
    check_local_macro_trust,
    reject_multi_worker_or_unresolved,
    reject_undeclared_macro_swarms,
    reject_unsupported_typed_directives,
    verify_project_override_agreement,
)
from sase.bead._work_sase_block_errors import (
    MODEL_SET_TWICE,
    SaseBlockCompileError,
    SaseBlockRecipeError,
    diagnostic_compile_error,
)
from sase.bead._work_sase_block_jinja import (
    DEFERRED_RUNTIME_VARS,
    shield_deferred_jinja,
)
from sase.bead._work_sase_block_probe import (
    DirectiveProbe,
    effective_macro_catalog,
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


_ALTERNATION_BEFORE_TAG_RE = re.compile(r"%\{(?=[%#])")
_NOT_JINJA = "\ue0f0"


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
    reject_unsupported_typed_directives(
        raw_block,
        authored_analysis,
        task_id=issue.id,
    )
    reject_undeclared_macro_swarms(
        authored_analysis,
        project=effective_macro_project,
        task_id=issue.id,
    )
    swarm_mode = bool(authored_analysis.dispatch_macros)
    if swarm_mode:
        from sase.bead.work_sase_swarm import check_swarm_composition

        check_swarm_composition(authored_analysis, task_id=issue.id)
    else:
        reject_multi_worker_or_unresolved(authored_analysis, task_id=issue.id)

    stripped_block = strip_spans(
        raw_block,
        [(ref.start, ref.end) for ref in authored_analysis.leading_project_refs],
    )

    provenance = resolve_provenance(None)
    read_only_ctx = read_only_expansion() if dry_run else nullcontext()
    with read_only_ctx:
        rendered_block = render_authored_block(
            stripped_block,
            bead_id=issue.id,
            provenance=provenance,
        )

    rendered_analysis = analyze_sase_block(
        rendered_block,
        project=effective_macro_project,
    )
    with _command_output_may_vary(authored_analysis):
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
        probe = validate_and_probe_directives(
            rendered_block,
            rendered_analysis=rendered_analysis,
            project=effective_macro_project,
            launch_authorship=provenance.launch_authorship,
        )
    chosen = _choose_model(
        issue,
        rendered_block=rendered_block,
        analysis=rendered_analysis,
        probe=probe,
    )

    lines = [
        vcs_launch_prefix(vcs_context.vcs_workflow, vcs_context.project_name),
        f"%id(!{issue.id}, bead={issue.id})",
    ]
    if chosen.line is not None:
        lines.append(chosen.line)

    if not rendered_analysis.worker_macros:
        from sase.bead.macros import BeadMacroNotFoundError, resolve_work_task_macro

        try:
            work_task_macro = resolve_work_task_macro(project=macro_project)
        except (BeadMacroNotFoundError, ValueError) as exc:
            raise SaseBlockCompileError(
                str(exc), safe_reason="no work macro is available on this machine"
            ) from exc
        lines.append(f"#{work_task_macro.name}:{issue.id}")

    trimmed_body = _trim_blank_edges(chosen.body)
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
        model=chosen.display,
        is_planner=has_planning_marker or needs_auto_plan,
        authored_analysis=authored_analysis,
        rendered_analysis=rendered_analysis,
    )


@dataclass(frozen=True)
class _ChosenModel:
    """The worker's model line, how to show it, and the block without it."""

    line: str | None
    display: str
    body: str


def _choose_model(
    issue: Issue,
    *,
    rendered_block: str,
    analysis: SaseBlockAnalysis,
    probe: DirectiveProbe,
) -> _ChosenModel:
    """Pick the one model line of a single worker.

    The block's own ``%model`` moves to the prompt head. A macro's stays in the
    macro: for expanded calls the probe says whether it really emits one, so a
    conditional body that emits none gets the bead or size default.
    """
    directives = [
        directive
        for directive in analysis.directives
        if directive.canonical_name == "model"
    ]
    if len(directives) > 1:
        raise SaseBlockRecipeError(
            f"SASE block for task {issue.id} specifies multiple %model directives",
            safe_reason=MODEL_SET_TWICE,
        )
    expanded_overrides = probe.expanded.model_alias_overrides
    expansion_sets_model = bool(probe.expanded.model or expanded_overrides)
    deferred = [
        macro
        for macro in analysis.macros
        if macro.sets_model and macro.name in probe.deferred_names
    ]
    if deferred and (len(deferred) > 1 or directives or expansion_sets_model):
        names = " and ".join(f"#{macro.name}" for macro in deferred)
        other = "" if len(deferred) > 1 else " and something else in the block"
        raise SaseBlockRecipeError(
            f"SASE block for task {issue.id} sets the model twice: "
            f"{names}{other} set it",
            safe_reason=MODEL_SET_TWICE,
        )

    if directives:
        directive = directives[0]
        raw_directive = rendered_block[directive.start : directive.end]
        display_model = _display_model_token(probe.direct.model or "")
        keep_raw = probe.direct.model_alias_overrides or not display_model
        return _ChosenModel(
            line=(
                raw_directive
                if keep_raw
                else format_model_directive(display_model, short=True)
            ),
            display=display_model or raw_directive,
            body=strip_spans(rendered_block, [(directive.start, directive.end)]),
        )
    if probe.expanded.model:
        display = _display_model_token(probe.expanded.model)
        return _ChosenModel(line=None, display=display, body=rendered_block)
    if expanded_overrides:
        # A second `%m` line would collide with the macro's alias overrides.
        pairs = ", ".join(f"{key}={value}" for key, value in expanded_overrides.items())
        return _ChosenModel(line=None, display=f"%m({pairs})", body=rendered_block)
    if deferred:
        display = f"set by #{deferred[0].name}"
        return _ChosenModel(line=None, display=display, body=rendered_block)
    default = task_model_directive_value(issue.model, size=issue.size)
    return _ChosenModel(
        line=format_model_directive(default, short=True),
        display=default,
        body=rendered_block,
    )


@contextmanager
def _command_output_may_vary(authored: SaseBlockAnalysis) -> Iterator[None]:
    """Do not blame the block for a rendered fault that ``$(...)`` could cause."""
    try:
        yield
    except SaseBlockRecipeError as exc:
        if not authored.has_command_substitution:
            raise
        raise SaseBlockCompileError(
            str(exc), safe_reason="a command in the block gave unusable output"
        ) from exc


def _format_diagnostic_errors(errors: Sequence[SaseBlockDiagnostic]) -> str:
    return "; ".join(f"[{err.code}] {err.message}" for err in errors)


def _raise_on_error_diagnostics(
    analysis: SaseBlockAnalysis,
    *,
    task_id: str,
) -> None:
    errors = analysis.errors
    if errors:
        raise diagnostic_compile_error(
            f"Invalid SASE block for task {task_id}: "
            f"{_format_diagnostic_errors(errors)}",
            [error.code for error in errors],
        )


def render_authored_block(
    template: str,
    *,
    bead_id: str,
    provenance: Any,
) -> str:
    """Fill in *template*'s Jinja, leaving values that only a run has as written."""
    from sase.macro._jinja import get_global_template_vars

    guard = GeneratedTextGuard()
    # Jinja would read the brace of `%{%m:opus | ...}` or `%{#plan | ...}` as its
    # own tag, but it opens an alternation.
    template = _ALTERNATION_BEFORE_TAG_RE.sub(f"%{{{_NOT_JINJA}", template)
    with bind_runtime_template_vars({"bead_id": bead_id}):
        globals_now = get_global_template_vars()
        deferred_vars = set(DEFERRED_RUNTIME_VARS)
        if "root" not in globals_now:
            deferred_vars.add("root")

        prepared = shield_deferred_jinja(
            template,
            deferred_vars=deferred_vars,
            guard=guard,
            syntax_error_cls=SaseBlockRecipeError,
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
    return unwrapped.replace(_NOT_JINJA, "")


def _display_model_token(model: str) -> str:
    from sase.llm_provider.config import model_alias_names

    if model and not model.startswith("@") and model in model_alias_names():
        return f"@{model}"
    return model


def strip_spans(text: str, spans: Sequence[tuple[int, int]]) -> str:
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
    "render_authored_block",
    "strip_spans",
]
