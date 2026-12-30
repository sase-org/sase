"""Identity, clan, agent-session, and tribe prompt directive edits."""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Literal

from ._directive_edit_core import (
    find_alt_inner_regions,
    format_directive_arg,
    insert_directive,
    is_inside_regions,
    protect_ignored_regions,
    remove_spans,
    rewrite_protected_prompt,
    set_prompt_directive,
)
from ._directive_shorthand import find_directive_double_colon_text_end
from ._directive_types import _DIRECTIVE_ALIASES, _DIRECTIVE_PATTERN
from ._literal_zones import code_literal_ranges
from ._parsing import find_matching_paren_for_args, parse_arg_spans, parse_args
from ._parsing_args import double_colon_text_start


@dataclass(frozen=True)
class _PromptIdDirective:
    start: int
    end: int
    positional: tuple[str, ...]
    named: dict[str, str]


def set_prompt_name(
    prompt: str,
    name: str,
    *,
    directive_alias: Literal["id", "i"] = "id",
    preserve_kwargs: bool = True,
    drop_kwargs: frozenset[str] = frozenset(),
) -> str:
    """Return *prompt* with a canonical ``%id`` and optional existing kwargs."""
    protected, restore = protect_ignored_regions(prompt)
    directive = _find_prompt_id_directive(protected)
    if directive is None:
        return restore(insert_directive(protected, f"%{directive_alias}:{name}"))
    if preserve_kwargs:
        from sase.agent.legacy_agent_family_syntax import (
            normalize_agent_session_directive_args,
        )

        named = normalize_agent_session_directive_args(directive.named)
    else:
        named = {}
    if drop_kwargs:
        named = {key: value for key, value in named.items() if key not in drop_kwargs}
    replacement = _format_id_directive(
        name,
        named,
        directive_alias=directive_alias,
    )
    rewritten = protected[: directive.start] + replacement + protected[directive.end :]
    return restore(rewritten)


def prompt_id_arguments(prompt: str) -> tuple[tuple[str, ...], dict[str, str]] | None:
    """Return the arguments of the ``%id`` in *prompt*, or ``None`` without one.

    Unlike extracting all directives, this never looks for a free name.
    """
    directive = _find_prompt_id_directive(protect_ignored_regions(prompt)[0])
    if directive is None:
        return None
    from sase.agent.legacy_agent_family_syntax import (
        normalize_agent_session_directive_args,
    )

    return directive.positional, normalize_agent_session_directive_args(directive.named)


def set_prompt_bead(prompt: str, bead_id: str) -> str:
    """Return *prompt* with ``bead=<bead_id>`` on its ``%id``, which may be new."""
    protected, restore = protect_ignored_regions(prompt)
    directive = _find_prompt_id_directive(protected)
    if directive is None:
        id_directive = _format_id_directive(None, {"bead": bead_id})
        return restore(insert_directive(protected, id_directive))
    name = directive.positional[0] if directive.positional else None
    replacement = _format_id_directive(name, {**directive.named, "bead": bead_id})
    return restore(
        protected[: directive.start] + replacement + protected[directive.end :]
    )


def demote_prompt_clan_declaration(prompt: str) -> str:
    """Rewrite a declaring clan member into the join form for relaunch."""
    from sase.macro.directives import extract_prompt_directives

    _, directives = extract_prompt_directives(prompt)
    if not directives.clan_declared:
        return prompt
    if directives.clan is None or directives.name is None:
        raise ValueError(
            "Cannot relaunch a clan declaration without an explicit member name."
        )

    return rewrite_prompt_clan_member_name(
        prompt,
        directives.name,
        force_reuse=directives.name_force_reuse,
    )


def rewrite_prompt_clan_member_name(
    prompt: str,
    agent_name: str,
    *,
    current_agent_name: str | None = None,
    force_reuse: bool = False,
) -> str:
    """Rewrite a clan member to a concrete join-form agent name.

    ``current_agent_name`` resolves an ``@`` clan template from the stored
    prompt before the replacement name is validated. Relaunch callers know
    that concrete name even when the prompt still contains the original
    template.
    """
    from sase.agent.names import (
        is_agent_name_template,
        match_agent_name_template,
        render_agent_name_template,
    )
    from sase.macro.directives import extract_prompt_directives

    _, directives = extract_prompt_directives(prompt)
    if directives.clan is None or directives.name is None:
        raise ValueError("Cannot rewrite a prompt without clan membership.")

    clan_name = directives.clan
    if is_agent_name_template(clan_name) and current_agent_name is not None:
        token = match_agent_name_template(directives.name, current_agent_name)
        if token is None:
            raise ValueError(
                f"Cannot resolve clan template '{clan_name}' from agent "
                f"'{current_agent_name}'."
            )
        clan_name = render_agent_name_template(clan_name, token)
    elif is_agent_name_template(clan_name) and not is_agent_name_template(agent_name):
        if current_agent_name is None:
            raise ValueError(
                f"Cannot resolve clan template '{clan_name}' without the "
                "current concrete agent name."
            )

    prefix = f"{clan_name}."
    if not agent_name.startswith(prefix) or not agent_name.removeprefix(prefix):
        raise ValueError(
            f"Cannot relaunch agent '{agent_name}' as a member of clan "
            f"'{clan_name}': expected the '{prefix}<suffix>' hood."
        )
    member_id = agent_name.removeprefix(prefix)
    if force_reuse:
        member_id = f"!{member_id}"
    replacement_parts = [
        format_directive_arg(member_id),
        f"clan={format_directive_arg(clan_name)}",
    ]
    if directives.bead_id:
        replacement_parts.append(f"bead={format_directive_arg(directives.bead_id)}")
    replacement = f"%id({', '.join(replacement_parts)})"
    rewritten = (
        set_prompt_directive(prompt, {"clan"}, None)
        if directives.clan_declared
        else prompt
    )
    return set_prompt_directive(rewritten, {"id"}, replacement)


def join_prompt_clan(prompt: str, clan: str) -> str:
    """Return *prompt*, which names a member of *clan*, with that membership.

    For a prompt whose ``%id`` has the member's full dotted name and no clan.
    Existing ``bead=`` metadata survives; a ``tribe=`` belongs to the clan.
    """
    from sase.macro.directives import extract_prompt_directives

    _, directives = extract_prompt_directives(prompt)
    name = directives.name or ""
    member_id = name.removeprefix(f"{clan}.")
    if not member_id or member_id == name:
        raise ValueError(
            f"Cannot join agent '{name}' to clan '{clan}': expected the "
            f"'{clan}.<suffix>' hood."
        )
    parts = [format_directive_arg(member_id), f"clan={format_directive_arg(clan)}"]
    if directives.bead_id:
        parts.append(f"bead={format_directive_arg(directives.bead_id)}")
    return set_prompt_directive(prompt, {"id"}, f"%id({', '.join(parts)})")


def rewrite_prompt_agent_session_member_name(
    prompt: str,
    agent_session_name: str,
    role_suffix: str,
    *,
    force_reuse: bool = False,
    bead_id: str | None = None,
) -> str:
    """Rewrite a prompt as an exact serial agent-session attachment.

    Existing ``bead=`` metadata wins over *bead_id*. Clan/tribe membership
    syntax is intentionally dropped: the agent-session resolver restores inherited
    clan and tribe context from the authoritative parent.
    """
    from sase.plan_chain import agent_session_suffix_token, canonical_plan_chain_suffix
    from sase.macro.directives import extract_prompt_directives

    canonical_suffix = canonical_plan_chain_suffix(role_suffix)
    suffix = agent_session_suffix_token(canonical_suffix or role_suffix)
    if not agent_session_name or not suffix:
        raise ValueError(
            "Cannot rewrite an agent-session member without an agent session and suffix."
        )

    _, directives = extract_prompt_directives(prompt)
    effective_bead = directives.bead_id or bead_id
    member_id = f"!{suffix}" if force_reuse else suffix
    replacement_parts = [
        format_directive_arg(member_id),
        f"session={format_directive_arg(agent_session_name)}",
    ]
    if effective_bead:
        replacement_parts.append(f"bead={format_directive_arg(effective_bead)}")
    replacement = f"%id({', '.join(replacement_parts)})"

    rewritten = prompt
    if directives.clan_declared:
        rewritten = set_prompt_directive(rewritten, {"clan"}, None)
    return set_prompt_directive(rewritten, {"id"}, replacement)


def set_prompt_tribe(prompt: str, tribe: str | None) -> str:
    """Add, replace, or remove the ``tribe=`` keyword on ``%id``."""
    if _prompt_has_effective_clan(prompt):
        rewritten = set_prompt_clan_tribe(prompt, tribe)
        return set_prompt_directive(rewritten, {"g", "group", "tribe"}, None)

    # Editing an existing agent also migrates launch prompts written before
    # tribes replaced groups. These spellings remain unsupported by the
    # runtime parser; recognizing them here is cleanup, not a legacy alias.
    protected, restore = protect_ignored_regions(prompt)
    protected = rewrite_protected_prompt(
        protected,
        {"g", "group", "tribe"},
        None,
        remove_deprecated=False,
        remove_time_macros=False,
    )
    directive = _find_prompt_id_directive(protected)
    if directive is None:
        if tribe is None:
            return restore(protected)
        return restore(insert_directive(protected, f"%id(tribe={tribe})"))

    from sase.agent.legacy_agent_family_syntax import (
        normalize_agent_session_directive_args,
    )

    named = normalize_agent_session_directive_args(directive.named)
    if tribe is not None:
        conflicting = sorted(key for key in named if key in {"clan", "session"})
        if conflicting:
            keyword = conflicting[0]
            raise ValueError(
                f"Cannot set tribe= on an %id directive that already uses "
                f"{keyword}=; clan=, session=, and tribe= are mutually exclusive."
            )
        named["tribe"] = tribe
    else:
        if "tribe" not in named:
            return restore(protected)
        named.pop("tribe")

    name = directive.positional[0] if directive.positional else None
    if name is None and not named:
        rewritten = remove_spans(
            protected,
            [(directive.start, directive.end)],
        )
    else:
        replacement = _format_id_directive(name, named)
        rewritten = (
            protected[: directive.start] + replacement + protected[directive.end :]
        )
    return restore(rewritten)


def set_prompt_clan_summary_script(prompt: str, script: str) -> str:
    """Give the prompt's clan a ``summary_script=`` in place of a literal summary.

    Replaces an authored ``summary=`` value or ``::`` text, and adds the script
    to a clan that has neither. A clan that already names a script comes back
    unchanged, and so does one that combines summary forms: directive parsing
    reports that conflict, and this edit must not hide it.
    """
    if "]]" in script:
        raise ValueError("Cannot set clan summary script: it must not contain ']]'.")
    protected, restore = protect_ignored_regions(prompt)
    alt_inner_regions = find_alt_inner_regions(protected)
    for match in re.finditer(_DIRECTIVE_PATTERN, protected, re.MULTILINE):
        if is_inside_regions(match.start(), alt_inner_regions):
            continue
        name = _DIRECTIVE_ALIASES.get(match.group(1), match.group(1))
        if name != "clan":
            continue

        raw_args, args_end = _clan_directive_args(protected, match)
        _, named = parse_args(raw_args, reject_duplicate_named_args=True)
        text_start = double_colon_text_start(protected, args_end)
        if "summary_script" in named or ("summary" in named and text_start is not None):
            return prompt

        end = args_end
        if text_start is not None:
            end = find_directive_double_colon_text_end(
                protected,
                text_start,
                ignored_ranges=[*code_literal_ranges(protected), *alt_inner_regions],
            )
        edited_args = _edit_clan_summary_script_arg(raw_args, script)
        replacement = f"%{match.group(1)}({edited_args})"
        return restore(protected[: match.start()] + replacement + protected[end:])

    raise ValueError(
        "Cannot set a clan summary script on this prompt; it has no %clan declaration."
    )


def _clan_directive_args(prompt: str, match: re.Match[str]) -> tuple[str, int]:
    """Return a ``%clan`` match's raw arguments and where the directive ends."""
    if match.group(2) is not None:
        paren_end = find_matching_paren_for_args(prompt, match.end() - 1)
        if paren_end is None:
            raise ValueError(
                "Cannot set clan summary script: malformed %clan(...) directive."
            )
        return prompt[match.end() : paren_end], paren_end + 1
    colon_arg = match.group(3)
    if colon_arg is None:
        raise ValueError("Cannot set clan summary script: %clan requires a clan name.")
    if colon_arg.startswith("`") and colon_arg.endswith("`"):
        colon_arg = format_directive_arg(colon_arg[1:-1])
    return colon_arg, match.end()


def _edit_clan_summary_script_arg(raw_args: str, script: str) -> str:
    """Swap ``summary=`` for the script, or append the script argument."""
    argument = f"summary_script=[[{script}]]"
    for span in parse_arg_spans(raw_args):
        if span.name == "summary":
            return raw_args[: span.start] + argument + raw_args[span.end :]
    separator = ", " if raw_args.strip() else ""
    return f"{raw_args.rstrip()}{separator}{argument}"


def set_prompt_clan_tribe(prompt: str, tribe: str | None) -> str:
    """Add, replace, or remove ``tribe=`` on the prompt's clan directive."""
    protected, restore = protect_ignored_regions(prompt)
    alt_inner_regions = find_alt_inner_regions(protected)
    for match in re.finditer(_DIRECTIVE_PATTERN, protected, re.MULTILINE):
        if is_inside_regions(match.start(), alt_inner_regions):
            continue
        name = _DIRECTIVE_ALIASES.get(match.group(1), match.group(1))
        if name != "clan":
            continue

        end = match.end()
        parenthesized = match.group(2) is not None
        if parenthesized:
            paren_end = find_matching_paren_for_args(protected, match.end() - 1)
            if paren_end is None:
                raise ValueError(
                    "Cannot update clan tribe: malformed %clan(...) directive."
                )
            raw_args = protected[match.end() : paren_end]
            positional, named = parse_args(
                raw_args,
                reject_duplicate_named_args=True,
            )
            if len(positional) != 1 or not positional[0]:
                raise ValueError(
                    "Cannot update clan tribe: %clan requires exactly one clan name."
                )
            supported_keys = {"summary", "summary_script", "tribe"}
            unknown_keys = sorted(key for key in named if key not in supported_keys)
            if unknown_keys:
                keys = ", ".join(f"{key}=" for key in unknown_keys)
                raise ValueError(
                    f"Cannot update clan tribe: unsupported keyword on %clan: "
                    f"{keys}. Only summary=, summary_script=, and tribe= are "
                    "supported."
                )
            if "summary" in named and "summary_script" in named:
                raise ValueError(
                    "Cannot update clan tribe: %clan summary= and summary_script= "
                    "are mutually exclusive."
                )
            clan_name = positional[0]
            end = paren_end + 1
        else:
            colon_arg = match.group(3)
            if colon_arg is None:
                raise ValueError(
                    "Cannot update clan tribe: %clan requires a clan name."
                )
            clan_name = (
                colon_arg[1:-1]
                if colon_arg.startswith("`") and colon_arg.endswith("`")
                else colon_arg
            )
            if not clan_name:
                raise ValueError(
                    "Cannot update clan tribe: %clan requires a clan name."
                )

        if parenthesized:
            edited_args = _edit_clan_tribe_arg(raw_args, tribe)
            replacement = f"%clan({edited_args})"
        elif tribe:
            replacement = f"%clan({clan_name}, tribe={tribe})"
        else:
            replacement = f"%clan:{clan_name}"
        rewritten = protected[: match.start()] + replacement + protected[end:]
        return restore(rewritten)

    raise ValueError(
        "Cannot update a clan tribe from this prompt; tribe membership belongs "
        "to the inherited clan and must be supplied by a clan member's "
        "%clan(<clan>, tribe=<tribe>) declaration."
    )


def _edit_clan_tribe_arg(raw_args: str, tribe: str | None) -> str:
    """Edit only the raw ``tribe=`` argument inside ``%clan(...)``."""
    spans = parse_arg_spans(raw_args)
    positional = next(span for span in spans if span.name is None)
    tribe_index = next(
        (index for index, span in enumerate(spans) if span.name == "tribe"),
        None,
    )

    if tribe:
        if tribe_index is not None:
            tribe_span = spans[tribe_index]
            assert tribe_span.value_start is not None
            assert tribe_span.value_end is not None
            return (
                raw_args[: tribe_span.value_start]
                + tribe
                + raw_args[tribe_span.value_end :]
            )

        if positional.separator is not None:
            insert_at = positional.separator + 1
            return raw_args[:insert_at] + f" tribe={tribe}," + raw_args[insert_at:]
        return (
            raw_args[: positional.end] + f", tribe={tribe}" + raw_args[positional.end :]
        )

    if tribe_index is None:
        return raw_args

    tribe_span = spans[tribe_index]
    if tribe_span.separator is not None:
        remove_start = tribe_span.segment_start
        remove_end = tribe_span.separator + 1
    else:
        previous_separator = (
            spans[tribe_index - 1].separator if tribe_index > 0 else None
        )
        remove_start = (
            previous_separator
            if previous_separator is not None
            else tribe_span.segment_start
        )
        remove_end = tribe_span.segment_end
    return raw_args[:remove_start] + raw_args[remove_end:]


def _prompt_has_effective_clan(prompt: str) -> bool:
    protected, _restore = protect_ignored_regions(prompt)
    alt_inner_regions = find_alt_inner_regions(protected)
    for match in re.finditer(_DIRECTIVE_PATTERN, protected, re.MULTILINE):
        if is_inside_regions(match.start(), alt_inner_regions):
            continue
        name = _DIRECTIVE_ALIASES.get(match.group(1), match.group(1))
        if name == "clan":
            return True
    return False


def prompt_declares_clan(prompt: str) -> bool:
    """Return whether *prompt* contains an effective top-level ``%clan``."""
    return _prompt_has_effective_clan(prompt)


def _format_id_directive(
    name: str | None,
    named: dict[str, str],
    *,
    directive_alias: Literal["id", "i"] = "id",
) -> str:
    if not named:
        return f"%{directive_alias}" if name is None else f"%{directive_alias}:{name}"
    parts = [] if name is None else [format_directive_arg(name)]
    parts.extend(f"{key}={format_directive_arg(value)}" for key, value in named.items())
    return f"%{directive_alias}({', '.join(parts)})"


def _find_prompt_id_directive(prompt: str) -> _PromptIdDirective | None:
    alt_inner_regions = find_alt_inner_regions(prompt)
    for match in re.finditer(_DIRECTIVE_PATTERN, prompt, re.MULTILINE):
        if is_inside_regions(match.start(), alt_inner_regions):
            continue
        name = _DIRECTIVE_ALIASES.get(match.group(1), match.group(1))
        if name != "id":
            continue

        end = match.end()
        positional: list[str] = []
        named: dict[str, str] = {}
        if match.group(2) is not None:
            paren_end = find_matching_paren_for_args(prompt, match.end() - 1)
            if paren_end is None:
                raise ValueError("Cannot update malformed %id(...) directive.")
            positional, named = parse_args(
                prompt[match.end() : paren_end],
                reject_duplicate_named_args=True,
            )
            end = paren_end + 1
        elif match.group(3) is not None:
            raw_value = match.group(3)
            positional = [
                raw_value[1:-1]
                if raw_value.startswith("`") and raw_value.endswith("`")
                else raw_value
            ]
        return _PromptIdDirective(
            start=match.start(),
            end=end,
            positional=tuple(positional),
            named=named,
        )
    return None
