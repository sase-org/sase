"""Bind a task step's local references before retry selection drops any steps."""

from __future__ import annotations

from collections.abc import Mapping, Sequence

from sase.agent.multi_prompt_reference_directives import rewrite_bare_wait_directives
from sase.agent.multi_prompt_reference_resume import rewrite_bare_resume_references
from sase.macro._directive_edit_core import format_directive_arg
from sase.macro.directives import PromptDirectives
from sase.macro.sase_block import SaseBlockAnalysis, SaseBlockArg, analyze_sase_block


def shown_model(directives: PromptDirectives) -> str | None:
    """Return the model as written, with its effort and alias overrides."""
    model = directives.model
    if directives.model_alias:
        model = f"@{directives.model_alias}"
    if directives.model_alias_overrides:
        pairs = ", ".join(
            f"{alias}={target}"
            for alias, target in sorted(directives.model_alias_overrides.items())
        )
        model = f"{model} ({pairs})" if model else f"({pairs})"
    if directives.reasoning_effort:
        model = f"{model or ''}@{directives.reasoning_effort}"
    return model


def step_saves_diff(prompt: str, expanded: str, *, is_fork: bool) -> bool:
    """A fork saves diffs unless it asks to commit, so variants cannot both land."""
    called = _called_macros(prompt, expanded)
    return "propose" in called or (is_fork and not called & {"commit", "pr"})


def step_calls_propose(prompt: str, expanded: str) -> bool:
    return "propose" in _called_macros(prompt, expanded)


def _called_macros(*texts: str) -> set[str]:
    from sase.macro._parsing import iter_macro_references
    from sase.macro.processor import resolve_macro_aliases

    return {
        ref.name
        for text in texts
        for ref in iter_macro_references(resolve_macro_aliases(text))
    }


def bind_step_references(
    prompt: str,
    expanded: str,
    *,
    bead_id: str,
    previous: Sequence[str],
    targets: Mapping[str, tuple[str, ...]],
    skipped: set[str],
) -> str:
    """Keep workflow calls intact unless a macro supplies the references itself."""
    if prompt != expanded and any(token in expanded for token in ("%", "#fork")):
        if _references(expanded) != _references(prompt):
            prompt = expanded
    if previous:
        prompt = rewrite_bare_wait_directives(prompt, previous)
        prompt = rewrite_bare_resume_references(prompt, previous[-1])
    return _rewrite(prompt, bead_id, targets, skipped, strip_id=True)


def bind_retry_references(prompt: str, retries: Mapping[str, str]) -> str:
    """Direct new waits and forks to the kept retry, leaving identities intact."""
    if not retries:
        return prompt
    targets = {name: (retry,) for name, retry in retries.items()}
    return _rewrite(prompt, "", targets, set(), strip_id=False)


def _rewrite(
    prompt: str,
    bead_id: str,
    targets: Mapping[str, tuple[str, ...]],
    skipped: set[str],
    *,
    strip_id: bool,
) -> str:
    analysis = _syntax(prompt)
    replacements: list[tuple[int, int, str]] = []
    for directive in analysis.directives:
        if strip_id and directive.canonical_name == "id":
            # Includes suffixes allocated by the generic fan-out planner.
            replacements.append((directive.start, directive.end, ""))
        elif directive.canonical_name == "wait":
            replacement = _bind("%wait", directive.args, bead_id, targets, skipped)
            if replacement is not None:
                replacements.append((directive.start, directive.end, replacement))
    for call in analysis.macros:
        if call.name == "fork":
            replacement = _bind("#fork", call.args, bead_id, targets, skipped)
            if replacement is not None:
                replacements.append((call.start, call.end, replacement))
    for start, end, replacement in sorted(replacements, reverse=True):
        prompt = prompt[:start] + replacement + prompt[end:]
    return prompt.strip()


def _syntax(prompt: str) -> SaseBlockAnalysis:
    return analyze_sase_block(prompt, include_macros=False, allow_swarms=True)


def _references(prompt: str) -> list[str]:
    syntax = _syntax(prompt)
    return [
        prompt[item.start : item.end]
        for item in syntax.directives
        if item.canonical_name in {"id", "wait"}
    ] + [prompt[call.start : call.end] for call in syntax.macros if call.name == "fork"]


def _bind(
    kind: str,
    args: tuple[SaseBlockArg, ...],
    bead_id: str,
    targets: Mapping[str, tuple[str, ...]],
    skipped: set[str],
) -> str | None:
    """Expand a step name to all its variants, retaining time and target options."""
    names: list[str] = []
    options: list[str] = []
    changed = False
    for arg in args:
        if arg.name not in (None, "agent" if kind == "%wait" else "name"):
            options.append(f"{arg.name}={format_directive_arg(arg.value)}")
            continue
        short = arg.value.removeprefix(f"{bead_id}.") if bead_id else arg.value
        if short in targets:
            names.extend(targets[short])
            changed = True
        elif short in skipped:
            changed = True
        else:
            names.append(arg.value)
    if not changed:
        return None
    if not names:
        options = [
            item for item in options if not item.startswith(("target=", "for_epic="))
        ]
    values = [format_directive_arg(name) for name in dict.fromkeys(names)]
    if not options and len(values) == 1:
        return f"{kind}:{values[0]}"
    parts = [*values, *options]
    return f"{kind}({', '.join(parts)})" if parts else ""
