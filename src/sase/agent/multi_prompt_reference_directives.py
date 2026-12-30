"""Directive parsing and rewriting helpers for multi-prompt launches."""

from collections.abc import Callable, Sequence
from dataclasses import dataclass
import re


@dataclass(frozen=True)
class StaticClanDirective:
    """Top-level clan membership visible before macro expansion."""

    name: str
    tribe: str | None = None
    declared: bool = True


def extract_static_clan_directive(prompt: str) -> StaticClanDirective | None:
    """Return a validated top-level ``%clan:<name>`` declaration, when present."""
    if "%" not in prompt:
        return None

    from sase.macro._directive_collect import collect_prompt_directive_matches
    from sase.macro._directive_values import (
        resolve_clan_membership,
        resolve_clan_tribe,
    )
    from sase.macro._disabled_regions import protect_disabled_regions
    from sase.macro._fenced_blocks import protect_fenced_blocks

    fenced: list[str] = []
    protected = protect_fenced_blocks(prompt, fenced)
    disabled: list[str] = []
    protected = protect_disabled_regions(protected, disabled)
    collected = collect_prompt_directive_matches(protected)
    declared = "clan" in collected.seen
    raw_clan = collected.seen.get("clan") if declared else collected.name_clan_arg
    if raw_clan is None:
        return None
    clan = resolve_clan_membership({"clan": raw_clan})
    assert clan is not None
    clan_tribe = (
        resolve_clan_tribe(
            collected.clan_tribe_arg,
            present=collected.clan_tribe_present,
            process_references=lambda value: value,
        )
        if declared
        else None
    )
    return StaticClanDirective(
        name=clan,
        tribe=clan_tribe,
        declared=declared,
    )


def extract_static_name_directive(prompt: str) -> str | None:
    """Return an explicit top-level ``%id`` value that is safe to reuse."""
    if "%" not in prompt:
        return None

    from sase.macro._directive_types import _DIRECTIVE_ALIASES, _DIRECTIVE_PATTERN
    from sase.macro._disabled_regions import protect_disabled_regions
    from sase.macro._fenced_blocks import protect_fenced_blocks
    from sase.macro._parsing import find_matching_paren_for_args, parse_args

    fenced: list[str] = []
    protected = protect_fenced_blocks(prompt, fenced)
    disabled: list[str] = []
    protected = protect_disabled_regions(protected, disabled)

    for match in re.finditer(_DIRECTIVE_PATTERN, protected, re.MULTILINE):
        raw_name = match.group(1)
        if _DIRECTIVE_ALIASES.get(raw_name, raw_name) != "id":
            continue

        value = ""
        if match.group(2) is not None:
            paren_start = match.end() - 1
            paren_end = find_matching_paren_for_args(protected, paren_start)
            if paren_end is not None:
                inner = protected[paren_start + 1 : paren_end]
                positional_args, named_args = parse_args(inner)
                from sase.agent.agent_session_attach import parse_name_directive_args

                parsed = parse_name_directive_args(
                    positional_args,
                    named_args,
                    source=f"%{raw_name}",
                )
                if parsed.agent_session_parent is not None:
                    return None
                value = parsed.plain_name or ""
                if parsed.clan is not None:
                    value = f"{parsed.clan}.{value}"
        elif match.group(3) is not None:
            colon_arg = match.group(3)
            value = (
                colon_arg[1:-1]
                if colon_arg.startswith("`") and colon_arg.endswith("`")
                else colon_arg
            )

        if value.startswith("!"):
            value = value[1:]
        if not value or "#" in value:
            return None
        return value
    return None


def _bare_wait_directive_spans(protected: str) -> list[tuple[int, int, str]]:
    """Return ``(start, end, raw_name)`` for top-level bare ``%wait`` tokens."""
    from sase.macro._directive_types import _DIRECTIVE_ALIASES, _DIRECTIVE_PATTERN
    from sase.macro._parsing import find_matching_paren_for_args

    spans: list[tuple[int, int, str]] = []
    for match in re.finditer(_DIRECTIVE_PATTERN, protected, re.MULTILINE):
        raw_name = match.group(1)
        if _DIRECTIVE_ALIASES.get(raw_name, raw_name) != "wait":
            continue
        if match.group(2) is not None:
            paren_start = match.end() - 1
            paren_end = find_matching_paren_for_args(protected, paren_start)
            if paren_end is not None and protected[paren_start + 1 : paren_end].strip():
                continue
            end = paren_end + 1 if paren_end is not None else match.end()
        elif match.group(3) is not None or match.group(4) is not None:
            continue
        else:
            end = match.end()
        spans.append((match.start(), end, raw_name))
    return spans


def has_bare_wait_directive(prompt: str) -> bool:
    """Return True when *prompt* contains a top-level bare ``%wait``."""
    if "%" not in prompt:
        return False

    from sase.macro._disabled_regions import protect_disabled_regions
    from sase.macro._fenced_blocks import protect_fenced_blocks

    fenced: list[str] = []
    protected = protect_fenced_blocks(prompt, fenced)
    disabled: list[str] = []
    protected = protect_disabled_regions(protected, disabled)
    return bool(_bare_wait_directive_spans(protected))


def _rewrite_bare_waits(
    prompt: str,
    render_replacement: Callable[[str], str],
) -> str:
    if "%" not in prompt:
        return prompt

    from sase.macro._disabled_regions import (
        protect_disabled_regions,
        unprotect_disabled_regions,
    )
    from sase.macro._fenced_blocks import (
        protect_fenced_blocks,
        unprotect_fenced_blocks,
    )

    fenced: list[str] = []
    protected = protect_fenced_blocks(prompt, fenced)
    disabled: list[str] = []
    protected = protect_disabled_regions(protected, disabled)

    spans = _bare_wait_directive_spans(protected)
    if not spans:
        return prompt

    rewritten = protected
    for start, end, raw_name in reversed(spans):
        value = render_replacement(raw_name)
        rewritten = rewritten[:start] + value + rewritten[end:]
    rewritten = unprotect_disabled_regions(rewritten, disabled)
    return unprotect_fenced_blocks(rewritten, fenced)


def rewrite_bare_wait_directives(
    prompt: str,
    agent_name: str | Sequence[str],
) -> str:
    """Rewrite top-level bare ``%wait``/``%w`` directives to *agent_name*.

    Accepts either one target name or an ordered sequence of names from a
    fanned-out or project-split previous step.
    """
    raw_names = [agent_name] if isinstance(agent_name, str) else list(agent_name)
    targets = list(dict.fromkeys(name for name in raw_names if name))
    if not targets:
        return prompt

    def _render(raw_name: str) -> str:
        if len(targets) == 1:
            return f"%{raw_name}:{targets[0]}"
        return f"%{raw_name}({', '.join(targets)})"

    return _rewrite_bare_waits(prompt, _render)


def rewrite_bare_wait_directives_to_units(
    prompt: str,
    unit_ids: Sequence[str],
) -> str:
    """Rewrite top-level bare ``%wait``/``%w`` directives to logical unit waits."""
    targets = list(dict.fromkeys(unit_id for unit_id in unit_ids if unit_id))
    if not targets:
        return prompt

    def _render(raw_name: str) -> str:
        return " ".join(f"%{raw_name}(unit={unit_id})" for unit_id in targets)

    return _rewrite_bare_waits(prompt, _render)
