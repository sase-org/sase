"""Refuse an agent's launch request that only mentions its workspace in prose.

A launch reads a workspace ref anywhere in a prompt as its target, so
``Review how +bob-cli does it`` runs in bob-cli. People may rely on that, but an
agent that writes it nearly always means to mention the project.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from sase.agent.launch_request_types import LaunchRequestError

if TYPE_CHECKING:
    from sase.project_tags import ProjectTagCatalog


def reject_workspace_refs_after_prose(prompt: str) -> None:
    """Raise if some agent *prompt* starts takes its workspace from prose.

    Whitespace, directives, and macro references may come before the ref.
    """
    if "+" not in prompt and "#" not in prompt:
        return
    from sase.agent.launch_configured import launch_catalog

    catalog = launch_catalog()
    for segment in _source_segments(prompt):
        ref = _target_after_prose(segment, catalog)
        if ref is None:
            continue
        name = ref if ref in prompt else _project_tag(ref, catalog)
        raise LaunchRequestError(
            "invalid_request",
            "prompt",
            f"`{name}` comes after other text, but it would still pick the "
            "workspace that agent runs in. If you meant that, move it to the start "
            f"of its segment. If you only mean to mention it, write `{name}` in "
            "backticks.",
        )


def _source_segments(prompt: str) -> list[str]:
    """Return *prompt*'s segments after swarm expansion, as their authors wrote them.

    A planned slot is too late to tell prose from launch syntax: its inline macros
    are expanded, and a leading ``%{a | b}`` has become plain text.
    """
    from sase.agent.macro_swarm import expand_macro_swarms_with_metadata
    from sase.agent.multi_prompt import parse_multi_prompt
    from sase.macro.read_only import read_only_expansion
    from sase.project_aliases import canonicalize_project_aliases_in_prompt

    with read_only_expansion():
        multi = parse_multi_prompt(canonicalize_project_aliases_in_prompt(prompt))
        records = expand_macro_swarms_with_metadata(multi.segments, multi.local_macros)
    return [record.prompt for record in records]


def _target_after_prose(
    text: str, catalog: ProjectTagCatalog, *, after_prose: bool = False
) -> str | None:
    """Return the ref *text* launches in if prose comes before it.

    Each alternation branch becomes a prompt of its own, so it is read on its
    own. *after_prose* says that prose already precedes *text*.
    """
    from sase.macro._directive_alt_project import leading_vcs_tag
    from sase.macro._parsing import (
        find_vcs_workflow_tag_span,
        normalize_vcs_underscore_refs,
    )
    from sase.macro.alt_inspect import alternations
    from sase.project_tags import expand_project_tags_with_catalog

    # Swarm bodies still hold plain tags, and a tag in a ``name=`` branch only
    # expands once the branch is read by itself.
    text = normalize_vcs_underscore_refs(
        expand_project_tags_with_catalog(text, catalog)
    )
    groups = alternations(text)
    outside = text
    for group in groups:
        blank = " " * (group.end - group.start)
        outside = outside[: group.start] + blank + outside[group.end :]
    span = find_vcs_workflow_tag_span(outside)

    for group in groups:
        if span is not None and span[0] < group.start:
            break  # The target is already picked.
        opens = not after_prose and _only_launch_syntax_before(text, group.start)
        picked = 0
        for value in group.values:
            found = _target_after_prose(value.text, catalog, after_prose=not opens)
            if found is not None:
                return found
            branch = expand_project_tags_with_catalog(value.text, catalog)
            picked += leading_vcs_tag(branch) is not None
        if picked == len(group.values):
            return None  # Every branch picked one, so a later ref is a mention.

    if span is None:
        return None
    if not after_prose and _only_launch_syntax_before(text, span[0], catalog):
        return None
    return text[span[0] : span[1]]


def _only_launch_syntax_before(
    text: str, target: int, catalog: ProjectTagCatalog | None = None
) -> bool:
    """Return whether only directives and macro references precede *target*.

    Pass *catalog* when *target* is a ref: one inside a macro's arguments then
    counts only if it opens its argument.
    """
    from sase.agent._macro_swarm_parsing import split_leading_directive_prefix
    from sase.macro._parsing import iter_macro_references

    pos = 0
    while True:
        body = split_leading_directive_prefix(text[pos:]).body.lstrip()
        pos = len(text) - len(body)
        if pos >= target:
            return True
        ref = next(iter(iter_macro_references(body)), None)
        if ref is None or ref.start != 0:
            return False
        if pos + ref.end > target:
            if catalog is None:
                return False
            positional, named = ref.parse_arguments()
            return all(
                _target_after_prose(value, catalog) is None
                for value in (*positional, *named.values())
            )
        pos += ref.end


def _project_tag(ref: str, catalog: ProjectTagCatalog) -> str:
    """Return the ``+<project>`` spelling of *ref*, or *ref* if it has none."""
    from sase.macro._directive_alt_project import project_for_vcs_tag

    target = project_for_vcs_tag(ref, catalog)
    return ref if target is None or target.tag is None else target.tag


__all__ = ["reject_workspace_refs_after_prose"]
