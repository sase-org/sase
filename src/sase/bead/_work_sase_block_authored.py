"""Checks on an authored SASE block before any of it is rendered."""

from __future__ import annotations

from collections.abc import Mapping
import re
from typing import TYPE_CHECKING, Literal

from sase.bead._work_sase_block_errors import (
    SaseBlockCompileError,
    SaseBlockRecipeError,
    UNDECLARED_SWARM,
    UNSUPPORTED_IF,
    UNSUPPORTED_PROC,
)
from sase.bead.work_types import VCSLaunchContext
from sase.macro.sase_block import (
    SaseBlockAnalysis,
    SaseBlockProjectRef,
    SaseBlockResolvedDirective,
    SaseBlockResolvedMacro,
)

if TYPE_CHECKING:
    from sase.macro.models import Macro

_JINJA_STATEMENT_RE = re.compile(r"\{%[\s\S]*?%\}")
_JINJA_TAG_RE = re.compile(r"\{(?:%[\s\S]*?%|\{[\s\S]*?\}|#[\s\S]*?#)\}")
_INLINE_BACKTICK_RE = re.compile(r"`[^`\n]*`")
_PROC_DIRECTIVE_RE = re.compile(r"(?:^|(?<=\s)|(?<=[(\[{\"']))%proc(?=\(|\+|::|:\S)")
_IF_DIRECTIVE_RE = re.compile(r"(?:^|(?<=\s)|(?<=[(\[{\"']))%if(?=\(|\+|::|:\S)")


def verify_project_override_agreement(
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

    expected_identity = canonical_project_identity(vcs_context.project_name)
    if explicit_identity != expected_identity:
        first_display = _format_project_ref(top_refs[0])
        raise SaseBlockCompileError(
            f"SASE block project override '{first_display}' resolves to "
            f"{explicit_identity!r}, which disagrees with task {issue_id}'s "
            f"resolved project {vcs_context.project_name!r}"
        )


def canonical_project_identity(project_name: str) -> str:
    """Return the directory key of the project that *project_name* names."""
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


def check_local_macro_trust(
    analysis: SaseBlockAnalysis,
    *,
    project: str | None,
) -> None:
    from sase.macro.local_trust import blocked_local_macro_message

    for macro in analysis.macros:
        message = blocked_local_macro_message(macro.name, project=project)
        if message is not None:
            raise SaseBlockCompileError(
                message, safe_reason="a local macro is not trusted on this machine"
            )


def reject_multi_worker_or_unresolved(
    analysis: SaseBlockAnalysis,
    *,
    task_id: str,
) -> None:
    if analysis.has_unresolved_controls:
        raise SaseBlockRecipeError(
            f"SASE block for task {task_id} has unresolvable routing or "
            "delivery controls",
            safe_reason="the block has controls that cannot be resolved",
        )
    workers: tuple[SaseBlockResolvedMacro, ...] = analysis.worker_macros
    if len(workers) > 1:
        raise SaseBlockRecipeError(
            f"SASE block for task {task_id} names competing workers",
            safe_reason="the block names more than one worker",
        )
    directives: tuple[SaseBlockResolvedDirective, ...] = analysis.directives
    if any(directive.canonical_name == "repeat" for directive in directives):
        raise SaseBlockRecipeError(
            f"Single-worker SASE block for task {task_id} cannot use %repeat fan-out",
            safe_reason="the block repeats its worker",
        )


def reject_unsupported_typed_directives(
    text: str,
    analysis: SaseBlockAnalysis,
    *,
    task_id: str,
) -> None:
    """Refuse ``%if::`` script guards and ``%proc`` while keeping static ``%if``."""
    for directive in analysis.directives:
        if directive.canonical_name == "proc" and _is_directive_like_typed_token(
            text, directive.start, directive.raw_name
        ):
            raise SaseBlockRecipeError(
                f"SASE block for task {task_id} cannot use %proc; run commands "
                "inside an agent prompt or use `sase run` instead",
                safe_reason=UNSUPPORTED_PROC,
            )
        if (
            directive.canonical_name == "if"
            and _is_directive_like_typed_token(
                text, directive.start, directive.raw_name
            )
            and not _is_static_if_directive(text, directive)
        ):
            raise SaseBlockRecipeError(
                f"SASE block for task {task_id} cannot use script guard %if::; "
                "use %if(should_run=...) for static omission or run it through "
                "`sase run`",
                safe_reason=UNSUPPORTED_IF,
            )

    violation = find_unsupported_typed_directive(text)
    if violation == "proc":
        raise SaseBlockRecipeError(
            f"SASE block for task {task_id} cannot use %proc; run commands "
            "inside an agent prompt or use `sase run` instead",
            safe_reason=UNSUPPORTED_PROC,
        )
    if violation == "script_if":
        raise SaseBlockRecipeError(
            f"SASE block for task {task_id} cannot use script guard %if::; "
            "use %if(should_run=...) for static omission or run it through "
            "`sase run`",
            safe_reason=UNSUPPORTED_IF,
        )


def find_unsupported_typed_directive(
    text: str,
) -> Literal["proc", "script_if"] | None:
    """Return ``'proc'`` or ``'script_if'`` if *text* has an active unsupported form."""
    if "%proc" not in text and "%if" not in text:
        return None
    scrubbed = _blank_jinja_tags(text)
    if _has_active_proc_directive(scrubbed):
        return "proc"
    if _has_non_static_if_directive(scrubbed):
        return "script_if"
    return None


def reject_undeclared_macro_swarms(
    analysis: SaseBlockAnalysis,
    *,
    project: str | None,
    task_id: str,
) -> None:
    """Refuse called macros whose body expands to multiple steps without ``task_dispatch``."""
    from sase.bead._work_sase_block_probe import effective_macro_catalog

    non_dispatch = [macro for macro in analysis.macros if not macro.is_dispatch]
    if not non_dispatch:
        return

    macro_catalog = effective_macro_catalog(project)
    aliases = _load_macro_aliases()

    for macro in non_dispatch:
        violation = _macro_body_violation(
            macro.name,
            macro_catalog=macro_catalog,
            aliases=aliases,
            active=set(),
        )
        if violation == "multi_step":
            raise SaseBlockRecipeError(
                f"SASE block for task {task_id} calls '#{macro.name}', which "
                "expands to more than one agent without declaring `task_dispatch`",
                safe_reason=UNDECLARED_SWARM,
            )
        if violation == "proc":
            raise SaseBlockRecipeError(
                f"SASE block for task {task_id} calls '#{macro.name}', which "
                "uses %proc; run commands inside an agent prompt or use `sase run`",
                safe_reason=UNSUPPORTED_PROC,
            )
        if violation == "script_if":
            raise SaseBlockRecipeError(
                f"SASE block for task {task_id} calls '#{macro.name}', which "
                "uses a %if:: script guard; use %if(should_run=...) or `sase run`",
                safe_reason=UNSUPPORTED_IF,
            )


def _is_directive_like_typed_token(text: str, start: int, raw_name: str) -> bool:
    """Whether ``%if``/``%proc`` has directive punctuation rather than bare prose."""
    suffix_start = start + 1 + len(raw_name)
    if suffix_start >= len(text):
        return False
    tail = text[suffix_start:]
    return (
        tail.startswith("(")
        or tail.startswith("+")
        or tail.startswith("::")
        or (tail.startswith(":") and len(tail) > 1 and not tail[1].isspace())
    )


def _is_static_if_directive(text: str, directive: SaseBlockResolvedDirective) -> bool:
    from sase.macro._parsing import find_matching_paren_for_args

    suffix_start = directive.start + 1 + len(directive.raw_name)
    if not text.startswith("(", suffix_start):
        return False
    if directive.is_open:
        return not directive.args or all(
            arg.name == "should_run" for arg in directive.args
        )
    close_idx = find_matching_paren_for_args(text, suffix_start)
    if close_idx is None:
        return False
    if text.startswith(":", close_idx + 1):
        return False
    return len(directive.args) == 1 and directive.args[0].name == "should_run"


def _has_active_proc_directive(text: str) -> bool:
    if "%proc" not in text:
        return False
    from sase.macro._disabled_regions import protect_disabled_regions
    from sase.macro._fenced_blocks import protect_fenced_blocks

    protected = protect_disabled_regions(protect_fenced_blocks(text, []), [])
    protected = _INLINE_BACKTICK_RE.sub(lambda m: " " * len(m.group(0)), protected)
    return bool(_PROC_DIRECTIVE_RE.search(protected))


def _has_non_static_if_directive(text: str) -> bool:
    """Return True if *text* contains an active ``%if`` that is not ``%if(should_run=...)``."""
    if "%if" not in text:
        return False
    from sase.macro._disabled_regions import protect_disabled_regions
    from sase.macro._fenced_blocks import protect_fenced_blocks
    from sase.macro._parsing import find_matching_paren_for_args, parse_args

    protected = protect_disabled_regions(protect_fenced_blocks(text, []), [])
    protected = _INLINE_BACKTICK_RE.sub(lambda m: " " * len(m.group(0)), protected)
    for match in _IF_DIRECTIVE_RE.finditer(protected):
        suffix_start = match.end()
        if not protected.startswith("(", suffix_start):
            return True
        close_idx = find_matching_paren_for_args(protected, suffix_start)
        if close_idx is None:
            return True
        if protected.startswith(":", close_idx + 1):
            return True
        positional, named = parse_args(protected[suffix_start + 1 : close_idx])
        if positional or list(named.keys()) != ["should_run"]:
            return True
    return False


def _load_macro_aliases() -> dict[str, str]:
    try:
        from sase.config import load_merged_config

        raw = load_merged_config().get("macro_aliases", {})
    except Exception:
        return {}
    if not isinstance(raw, Mapping):
        return {}
    return {
        key: value
        for key, value in raw.items()
        if isinstance(key, str) and isinstance(value, str)
    }


def _blank_jinja_statements(body: str) -> str:
    return _JINJA_STATEMENT_RE.sub(
        lambda match: "".join("\n" if ch == "\n" else " " for ch in match.group(0)),
        body,
    )


def _blank_jinja_tags(text: str) -> str:
    return _JINJA_TAG_RE.sub(
        lambda match: "".join("\n" if ch == "\n" else " " for ch in match.group(0)),
        text,
    )


def _macro_body_violation(
    name: str,
    *,
    macro_catalog: Mapping[str, Macro],
    aliases: Mapping[str, str],
    active: set[str],
) -> str | None:
    target = macro_catalog.get(name)
    resolved_name = name
    if target is None:
        alias_target = aliases.get(name)
        if alias_target is not None:
            target = macro_catalog.get(alias_target)
            resolved_name = alias_target
    if target is None or resolved_name in active:
        return None

    active.add(resolved_name)
    try:
        body = target.content
        if not body:
            return None
        blanked = _blank_jinja_statements(body)

        from sase.agent.multi_prompt import split_segments_protecting_fences
        from sase.macro._disabled_regions import protect_disabled_regions
        from sase.macro._exceptions import DirectiveError
        from sase.macro._fenced_blocks import protect_fenced_blocks
        from sase.macro._parsing import iter_macro_references
        from sase.macro.directives import plan_prompt_fanout_variants

        non_blank = [
            seg for seg in split_segments_protecting_fences(blanked) if seg.strip()
        ]
        if len(non_blank) > 1:
            return "multi_step"
        if "%{" in blanked or "%(" in blanked or "%alt(" in blanked:
            try:
                if plan_prompt_fanout_variants(blanked) is not None:
                    return "multi_step"
            except DirectiveError:
                pass
        typed_violation = find_unsupported_typed_directive(blanked)
        if typed_violation is not None:
            return typed_violation

        protected = protect_disabled_regions(protect_fenced_blocks(blanked, []), [])
        protected = _INLINE_BACKTICK_RE.sub(lambda m: " " * len(m.group(0)), protected)
        for ref in iter_macro_references(protected):
            nested = _macro_body_violation(
                ref.name,
                macro_catalog=macro_catalog,
                aliases=aliases,
                active=active,
            )
            if nested is not None:
                return nested
        return None
    finally:
        active.discard(resolved_name)
