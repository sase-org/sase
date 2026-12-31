"""Checks that a rendered SASE block still matches the block its author approved."""

from __future__ import annotations

from collections import Counter
from typing import Any

from sase.bead._work_sase_block_authored import reject_unsupported_typed_directives
from sase.bead._work_sase_block_errors import (
    SaseBlockCompileError,
    SaseBlockRecipeError,
)
from sase.bead.work_prompt import contains_top_level_segment_separator
from sase.macro._exceptions import DirectiveError
from sase.macro.sase_block import (
    SaseBlockAnalysis,
    SaseBlockArg,
    SaseBlockResolvedDirective,
)

_OTHER_BEAD = "the block's worker names another bead"


def verify_rendered_block(
    authored: SaseBlockAnalysis,
    rendered: SaseBlockAnalysis,
    *,
    authored_block: str,
    rendered_block: str,
    task_id: str,
    allow_swarms: bool = False,
) -> None:
    """Refuse a rendered block that drifts from its approved authored form."""
    _verify_rendered_invariants(
        authored,
        rendered,
        authored_block=authored_block,
        rendered_block=rendered_block,
        task_id=task_id,
        allow_swarms=allow_swarms,
    )
    reject_unsupported_typed_directives(
        rendered_block,
        rendered,
        task_id=task_id,
    )
    if allow_swarms:
        # The launcher parses each step separately. A line payload cannot
        # absorb the next step across a segment boundary.
        if any(call.framing for call in rendered.macros):
            from sase.agent.multi_prompt import split_segments_protecting_fences
            from sase.macro.sase_block import analyze_sase_block

            for step in split_segments_protecting_fences(rendered_block):
                syntax = analyze_sase_block(
                    step, include_macros=False, allow_swarms=True
                )
                _verify_call_extents(step, syntax, task_id=task_id)
        return
    _verify_call_extents(rendered_block, rendered, task_id=task_id)
    _validate_explicit_worker(rendered, issue_id=task_id)


def _verify_rendered_invariants(
    authored: SaseBlockAnalysis,
    rendered: SaseBlockAnalysis,
    *,
    authored_block: str,
    rendered_block: str,
    task_id: str,
    allow_swarms: bool,
) -> None:
    from sase.macro.directives import plan_prompt_fanout_variants

    if rendered.top_level_project_refs:
        raise SaseBlockCompileError(
            f"Rendering SASE block for task {task_id} altered project routing"
        )
    directives: tuple[SaseBlockResolvedDirective, ...] = rendered.directives
    if not allow_swarms and any(directive.is_identity for directive in directives):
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
    if allow_swarms:
        # The caller compares the complete launch graph with the preview.
        return
    try:
        fanout = plan_prompt_fanout_variants(rendered_block)
    except DirectiveError as exc:
        raise SaseBlockCompileError(str(exc)) from exc
    if contains_top_level_segment_separator(rendered_block) or fanout is not None:
        raise SaseBlockCompileError(
            f"Rendering SASE block for task {task_id} introduced fan-out syntax"
        )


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


def _has_jinja_syntax(text: str) -> bool:
    return "{{" in text or "{%" in text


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
                raise SaseBlockRecipeError(
                    f"SASE block for task {task_id}: the line {line!r} follows "
                    f"the payload of '#{macro.name}' and the launcher would "
                    "bind it into the macro's text; move it before the call",
                    safe_reason="a line follows a macro's text and would join it",
                )
        elif rendered_block[python_end : macro.end].strip():
            raise SaseBlockCompileError(
                f"Cannot bind the payload of '#{macro.name}' for task "
                f"{task_id}: the analyzer and macro grammar disagree about "
                "the call extent"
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
        raise SaseBlockRecipeError(
            f"SASE block for task {issue_id} names competing workers",
            safe_reason="the block names more than one worker",
        )
    worker = workers[0]
    args: tuple[SaseBlockArg, ...] = worker.args
    if worker.name == "bob":
        for arg in args:
            if arg.name == "bead_id" and arg.value != issue_id:
                raise SaseBlockRecipeError(
                    f"SASE block worker '#bob' targets bead {arg.value!r}, "
                    f"which conflicts with task {issue_id!r}",
                    safe_reason=_OTHER_BEAD,
                )
        return

    named_bead = [arg for arg in args if arg.name == "bead_id"]
    if named_bead:
        for arg in named_bead:
            if arg.value != issue_id:
                raise SaseBlockRecipeError(
                    f"SASE block worker '#{worker.name}' targets bead "
                    f"{arg.value!r}, which conflicts with task {issue_id!r}",
                    safe_reason=_OTHER_BEAD,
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
        raise SaseBlockRecipeError(
            f"SASE block worker '#{worker.name}' targets bead "
            f"{supplied!r}, which conflicts with task {issue_id!r}",
            safe_reason=_OTHER_BEAD,
        )
