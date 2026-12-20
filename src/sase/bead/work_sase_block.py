"""Single-worker SASE block compiler for ``sase bead work``."""

from __future__ import annotations

from collections import Counter
from collections.abc import Mapping, Sequence
from contextlib import nullcontext
from dataclasses import dataclass
from typing import Any

from jinja2 import TemplateError

from sase.bead._work_sase_block_jinja import (
    DEFERRED_RUNTIME_VARS,
    shield_deferred_jinja,
)
from sase.bead.model import Issue, IssueType
from sase.bead.work_prompt import (
    contains_top_level_segment_separator,
    phase_requires_plan,
    task_model_directive_value,
    validate_vcs_context,
    vcs_launch_prefix,
)
from sase.bead.work_research import ResearchPromptPlan
from sase.bead.work_types import VCSLaunchContext
from sase.macro._directive_edit_model import format_model_directive
from sase.macro._exceptions import DirectiveError, MacroError
from sase.macro.cmdsub_source import (
    GeneratedTextGuard,
    GeneratedTextLeakError,
    assert_no_generated_text_residue,
    generated_provenance,
    resolve_provenance,
)
from sase.macro.models import Macro
from sase.macro.read_only import read_only_expansion
from sase.macro.runtime_context import bind_runtime_template_vars
from sase.macro.sase_block import (
    SaseBlockAnalysis,
    SaseBlockArg,
    SaseBlockDiagnostic,
    SaseBlockProjectRef,
    SaseBlockResolvedDirective,
    SaseBlockResolvedMacro,
    analyze_sase_block,
)
from sase.macro.source_render import render_source_template


class SaseBlockCompileError(ValueError):
    """Raised when a task bead's ``sase_block`` cannot safely compile."""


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
    _verify_project_override_agreement(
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
    _check_local_macro_trust(authored_analysis, project=effective_macro_project)
    swarm_mode = bool(authored_analysis.dispatch_macros)
    if swarm_mode:
        from sase.bead.work_sase_swarm import check_swarm_composition

        check_swarm_composition(authored_analysis, task_id=issue.id)
    else:
        _reject_multi_worker_or_unresolved(authored_analysis, task_id=issue.id)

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
    _verify_rendered_invariants(
        authored_analysis,
        rendered_analysis,
        authored_block=raw_block,
        rendered_block=rendered_block,
        task_id=issue.id,
    )
    _verify_call_extents(rendered_block, rendered_analysis, task_id=issue.id)
    _validate_explicit_worker(rendered_analysis, issue_id=issue.id)

    if swarm_mode:
        from sase.bead.work_sase_swarm import compile_sase_block_swarm

        with read_only_expansion():
            swarm_plan = compile_sase_block_swarm(
                issue,
                rendered_block=rendered_block,
                rendered_analysis=rendered_analysis,
                vcs_context=vcs_context,
                macro_catalog=_effective_macro_catalog(effective_macro_project),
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
        direct_directives, probe_directives = _validate_and_probe_directives(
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
            _infer_model_arg_value(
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
        actual_model = _infer_model_arg_value(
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


def _verify_project_override_agreement(
    analysis: SaseBlockAnalysis,
    *,
    issue_id: str,
    vcs_context: VCSLaunchContext,
) -> None:
    top_refs: tuple[SaseBlockProjectRef, ...] = analysis.top_level_project_refs
    if not top_refs:
        return

    explicit_identity = analysis.explicit_project_identity
    if explicit_identity is None:
        raise SaseBlockCompileError(
            f"Invalid SASE block project override for task {issue_id}"
        )

    expected_identity = _canonical_project_identity(vcs_context.project_name)
    if explicit_identity != expected_identity:
        first_display = _format_project_ref(top_refs[0])
        raise SaseBlockCompileError(
            f"SASE block project override '{first_display}' resolves to "
            f"{explicit_identity!r}, which disagrees with task {issue_id}'s "
            f"resolved project {vcs_context.project_name!r}"
        )


def _canonical_project_identity(project_name: str) -> str:
    from sase.project_tags.catalog import load_project_tag_catalog

    catalog = load_project_tag_catalog()
    folded = project_name.casefold()
    for target in catalog.targets:
        if (
            target.key.casefold() == folded
            or target.name.casefold() == folded
            or any(alias.casefold() == folded for alias in target.aliases)
        ):
            return target.key
    return project_name


def _format_project_ref(ref: SaseBlockProjectRef) -> str:
    if ref.form == "plus_tag":
        return f"+{ref.target}"
    return f"#{ref.workflow or ref.name}:{ref.target}"


def _check_local_macro_trust(
    analysis: SaseBlockAnalysis,
    *,
    project: str | None,
) -> None:
    from sase.macro.local_trust import blocked_local_macro_message

    for macro in analysis.macros:
        message = blocked_local_macro_message(macro.name, project=project)
        if message is not None:
            raise SaseBlockCompileError(message)


def _reject_multi_worker_or_unresolved(
    analysis: SaseBlockAnalysis,
    *,
    task_id: str,
) -> None:
    if analysis.has_unresolved_controls:
        raise SaseBlockCompileError(
            f"SASE block for task {task_id} has unresolvable routing or "
            "delivery controls"
        )
    workers: tuple[SaseBlockResolvedMacro, ...] = analysis.worker_macros
    if len(workers) > 1:
        raise SaseBlockCompileError(
            f"SASE block for task {task_id} names competing workers"
        )
    directives: tuple[SaseBlockResolvedDirective, ...] = analysis.directives
    if any(directive.canonical_name == "repeat" for directive in directives):
        raise SaseBlockCompileError(
            f"Single-worker SASE block for task {task_id} cannot use %repeat fan-out"
        )


def _verify_call_extents(
    rendered_block: str,
    analysis: SaseBlockAnalysis,
    *,
    task_id: str,
) -> None:
    """Refuse a ``:`` / ``::`` payload the launcher would bind differently.

    The analyzer's call extent is authoritative: it ends a payload at the next
    top-level action line. The macro grammar the launcher uses ends a ``::``
    payload only at a line that starts another macro call with arguments, so a
    bare ``#plan`` or ``%wait`` line after a payload would be absorbed into the
    macro's text. Trailing whitespace is not part of either extent. Declared
    swarm calls bind through the exact analyzer slice in the swarm compiler.
    """
    from sase.macro._parsing import MacroReferenceMarker, iter_macro_references

    for macro in analysis.macros:
        if macro.framing is None or macro.is_dispatch:
            continue
        refs = iter_macro_references(rendered_block[macro.start :])
        ref = refs[0] if refs else None
        if (
            ref is None
            or ref.start != 0
            or ref.marker is not MacroReferenceMarker.INLINE
        ):
            raise SaseBlockCompileError(
                f"Cannot bind the payload of '#{macro.name}' for task "
                f"{task_id}: the analyzer and macro grammar disagree about "
                "the call extent"
            )
        python_end = macro.start + ref.end
        if python_end > macro.end:
            absorbed = rendered_block[macro.end : python_end]
            line = next(
                (text.strip() for text in absorbed.splitlines() if text.strip()),
                "",
            )
            if line:
                raise SaseBlockCompileError(
                    f"SASE block for task {task_id}: the line {line!r} follows "
                    f"the payload of '#{macro.name}' and the launcher would "
                    "bind it into the macro's text; move it before the call"
                )
        elif rendered_block[python_end : macro.end].strip():
            raise SaseBlockCompileError(
                f"Cannot bind the payload of '#{macro.name}' for task "
                f"{task_id}: the analyzer and macro grammar disagree about "
                "the call extent"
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


def _macro_invariant_signature(
    analysis: SaseBlockAnalysis,
) -> tuple[tuple[Any, ...], ...]:
    return tuple(
        (
            macro.name,
            macro.is_worker,
            macro.is_dispatch,
            macro.is_planning_marker,
            macro.tags,
            macro.task_dispatch,
            macro.plan_requested,
            macro.linker_requested,
            macro.sets_model,
            macro.resolved_name,
        )
        for macro in analysis.macros
    )


def _has_jinja_syntax(text: str) -> bool:
    return "{{" in text or "{%" in text


def _verify_directive_invariants(
    authored: SaseBlockAnalysis,
    rendered: SaseBlockAnalysis,
    *,
    authored_block: str,
    rendered_block: str,
    task_id: str,
) -> None:
    """Reject rendering that adds, removes, or rewrites an approved directive.

    The approved route, queue, wait, effort, and every other launch control
    come from the authored block. Rendering may fill a directive's value only
    where the author wrote Jinja inside that directive.
    """
    authored_directives: dict[str, list[str]] = {}
    for directive in authored.directives:
        authored_directives.setdefault(directive.canonical_name, []).append(
            authored_block[directive.start : directive.end]
        )
    rendered_directives: dict[str, list[str]] = {}
    for directive in rendered.directives:
        rendered_directives.setdefault(directive.canonical_name, []).append(
            rendered_block[directive.start : directive.end]
        )

    authored_counts = Counter(d.canonical_name for d in authored.directives)
    rendered_counts = Counter(d.canonical_name for d in rendered.directives)
    if authored_counts != rendered_counts:
        changed = sorted(
            f"%{name}"
            for name in authored_counts.keys() | rendered_counts.keys()
            if authored_counts[name] != rendered_counts[name]
        )
        raise SaseBlockCompileError(
            f"Rendering SASE block for task {task_id} added or removed "
            f"directives ({', '.join(changed)}); launch controls must be "
            "authored literally"
        )
    for name, authored_raws in authored_directives.items():
        for authored_raw, rendered_raw in zip(
            authored_raws, rendered_directives[name], strict=True
        ):
            if _has_jinja_syntax(authored_raw) or authored_raw == rendered_raw:
                continue
            raise SaseBlockCompileError(
                f"Rendering SASE block for task {task_id} changed the "
                f"authored directive {authored_raw!r} to {rendered_raw!r}; "
                "only a directive that contains Jinja may vary"
            )


def _verify_rendered_invariants(
    authored: SaseBlockAnalysis,
    rendered: SaseBlockAnalysis,
    *,
    authored_block: str,
    rendered_block: str,
    task_id: str,
) -> None:
    from sase.macro.directives import plan_prompt_fanout_variants

    if rendered.top_level_project_refs:
        raise SaseBlockCompileError(
            f"Rendering SASE block for task {task_id} altered project routing"
        )
    directives: tuple[SaseBlockResolvedDirective, ...] = rendered.directives
    if any(directive.is_identity for directive in directives):
        raise SaseBlockCompileError(
            f"Rendering SASE block for task {task_id} introduced a reserved "
            "identity directive"
        )
    if any(directive.canonical_name == "repeat" for directive in directives):
        raise SaseBlockCompileError(
            f"Rendering SASE block for task {task_id} introduced %repeat fan-out"
        )
    if (
        _macro_invariant_signature(rendered) != _macro_invariant_signature(authored)
        or rendered.output_stores != authored.output_stores
        or rendered.plan_requested != authored.plan_requested
        or rendered.linker_requested != authored.linker_requested
        or rendered.sets_model != authored.sets_model
    ):
        raise SaseBlockCompileError(
            f"Rendering SASE block for task {task_id} altered approved route, "
            "delivery, planning, or model facts"
        )
    _verify_directive_invariants(
        authored,
        rendered,
        authored_block=authored_block,
        rendered_block=rendered_block,
        task_id=task_id,
    )
    try:
        fanout = plan_prompt_fanout_variants(rendered_block)
    except DirectiveError as exc:
        raise SaseBlockCompileError(str(exc)) from exc
    if contains_top_level_segment_separator(rendered_block) or fanout is not None:
        raise SaseBlockCompileError(
            f"Rendering SASE block for task {task_id} introduced fan-out syntax"
        )


def _validate_explicit_worker(
    analysis: SaseBlockAnalysis,
    *,
    issue_id: str,
) -> None:
    workers = analysis.worker_macros
    if not workers:
        return
    if len(workers) > 1:
        raise SaseBlockCompileError(
            f"SASE block for task {issue_id} names competing workers"
        )
    worker = workers[0]
    args: tuple[SaseBlockArg, ...] = worker.args
    if worker.name == "bob":
        for arg in args:
            if arg.name == "bead_id" and arg.value != issue_id:
                raise SaseBlockCompileError(
                    f"SASE block worker '#bob' targets bead {arg.value!r}, "
                    f"which conflicts with task {issue_id!r}"
                )
        return

    named_bead = [arg for arg in args if arg.name == "bead_id"]
    if named_bead:
        for arg in named_bead:
            if arg.value != issue_id:
                raise SaseBlockCompileError(
                    f"SASE block worker '#{worker.name}' targets bead "
                    f"{arg.value!r}, which conflicts with task {issue_id!r}"
                )
        return

    positional = [arg for arg in args if arg.name is None]
    if positional:
        supplied = positional[0].value
    elif worker.framing is not None:
        # `#worker: dev-7` binds its `: ` payload as the bead argument.
        supplied = worker.framing.text.strip()
    else:
        return
    if supplied != issue_id:
        raise SaseBlockCompileError(
            f"SASE block worker '#{worker.name}' targets bead "
            f"{supplied!r}, which conflicts with task {issue_id!r}"
        )


def _effective_macro_catalog(project: str | None) -> dict[str, Macro]:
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


def _validate_and_probe_directives(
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

    macro_catalog = _effective_macro_catalog(project)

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


def _display_model_token(model: str) -> str:
    from sase.llm_provider.config import model_alias_names

    if model and not model.startswith("@") and model in model_alias_names():
        return f"@{model}"
    return model


def _infer_model_arg_value(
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
