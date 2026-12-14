"""Find the workspace targets a prompt already has, and replace them.

A *workspace target* picks the project an agent runs in: a ``+<project>`` tag, a
``#<workflow>:<ref>`` ref, a run of them side by side, or a ``%{+a | +b}`` group
that only picks projects. Code that writes a target into a prompt must replace
the one that is there, because two tags side by side start two agents.
"""

from __future__ import annotations

import re
from typing import TYPE_CHECKING

from ._parsing_vcs_refs import normalize_vcs_underscore_refs

if TYPE_CHECKING:
    from sase.project_tags import ProjectTagCatalog

    from .alt_inspect import AltGroup

_Span = tuple[int, int]


def segment_has_project_tag_target(segment: str) -> bool:
    """Return whether a ``+<project>`` tag picks the project of *segment*.

    A cluster always counts. Any other tag counts when it resolves to a project
    that can launch. A tag in one ``%{...}`` branch counts for the whole segment.
    """
    if "+" not in segment:
        return False
    from .alt_inspect import branch_texts

    return any(
        _has_project_tag_target(text) for text in (segment, *branch_texts(segment))
    )


def _has_project_tag_target(text: str) -> bool:
    if "+" not in text:
        return False
    from sase.project_tags import (
        expand_project_tags_report,
        find_project_tag_clusters,
    )

    # Needs no catalog, so a cold one can never hide a cluster.
    if find_project_tag_clusters(text):
        return True
    try:
        tags = expand_project_tags_report(text)["tags"]
    except Exception:  # noqa: BLE001 - cold catalog means no tag ref.
        return False
    return isinstance(tags, list) and any(
        isinstance(tag, dict)
        and dict(tag.get("resolution", {})).get("kind") == "resolved"
        and tag.get("replacement") is not None
        for tag in tags
    )


def replace_workspace_targets(
    prompt: str,
    new_vcs_prefix: str,
    *,
    line_ref_pattern: re.Pattern[str],
    load_tag_catalog: bool,
) -> str:
    """Return *prompt* with its workspace targets replaced by *new_vcs_prefix*.

    *line_ref_pattern* matches ``#`` refs that start a line, with any leading
    directives in group 1. Those outside code are all replaced. Otherwise each
    launch unit has its first target replaced. A prompt without a target gains the
    prefix.
    """
    from ._literal_zones import literal_zone_ranges

    literal = literal_zone_ranges(prompt)
    edits: list[tuple[int, int, str]] = [
        (match.end(1), match.end(), f"{new_vcs_prefix} ")
        for match in line_ref_pattern.finditer(prompt)
        if not any(start <= match.end(1) < end for start, end in literal)
    ]
    catalog = _tag_catalog(prompt, load=load_tag_catalog)
    for start, end in _prompt_target_spans(prompt, catalog):
        if any(edit[0] == start and end <= edit[1] for edit in edits):
            continue
        edits = [edit for edit in edits if not start <= edit[0] < end]
        separator = " " if end == len(prompt) else ""
        edits.append((start, end, f"{new_vcs_prefix}{separator}"))

    if not edits:
        from ._parsing_vcs_tags import split_frontmatter_block

        frontmatter, body = split_frontmatter_block(prompt)
        # The closing ``---`` may end the prompt, and must keep its own line.
        newline = "\n" if frontmatter and not frontmatter.endswith("\n") else ""
        return f"{frontmatter}{newline}{new_vcs_prefix} {body}"

    for start, end, replacement in sorted(edits, reverse=True):
        prompt = prompt[:start] + replacement + prompt[end:]
    return prompt


def _tag_catalog(prompt: str, *, load: bool) -> ProjectTagCatalog | None:
    if "+" not in prompt:
        return None
    from sase.project_tags import ensure_project_tag_catalog, peek_project_tag_catalog

    return ensure_project_tag_catalog() if load else peek_project_tag_catalog()


def _prompt_target_spans(
    prompt: str,
    catalog: ProjectTagCatalog | None,
) -> list[_Span]:
    """Return the first target of each launch unit in *prompt*, in order."""
    if "+" not in prompt and "#" not in prompt:
        return []
    from ._parsing_vcs_tags import split_frontmatter_block
    from ._prompt_segments import split_prompt_segments

    frontmatter, body = split_frontmatter_block(prompt)
    pieces, separators = split_prompt_segments(body)
    spans: list[_Span] = []
    offset = len(frontmatter)
    for index, piece in enumerate(pieces):
        spans.extend(_shift(_unit_target_spans(piece, catalog), offset))
        offset += len(piece)
        if index < len(separators):
            offset += len(separators[index])
    return spans


def _unit_target_spans(
    text: str,
    catalog: ProjectTagCatalog | None,
) -> list[_Span]:
    """Return the first target of *text* and of each branch in it.

    A branch is a launch unit of its own. Targets side by side are one span, so
    replacing it never leaves a stray tag behind.
    """
    from .alt_inspect import alternations

    groups = alternations(text)
    targets: list[_Span] = []
    branch_spans: list[_Span] = []
    for group in groups:
        if _picks_only_projects(group, catalog):
            targets.append((group.start, group.end))
            continue
        for value in group.values:
            branch_spans.extend(
                _shift(_unit_target_spans(value.text, catalog), value.start)
            )

    targets.extend(
        span
        for span in (*_tag_target_spans(text, catalog), *_ref_target_spans(text))
        if not any(group.start <= span[0] < group.end for group in groups)
    )
    targets.sort()
    if targets:
        start, end = targets[0]
        for next_start, next_end in targets[1:]:
            if text[end:next_start].strip():
                break
            end = next_end
        branch_spans.append((start, end))
    return sorted(branch_spans)


def _picks_only_projects(group: AltGroup, catalog: ProjectTagCatalog | None) -> bool:
    """Return whether every branch of *group* holds targets and nothing else.

    One branch is not enough: ``%{X}`` means "with and without X".
    """
    return len(group.values) >= 2 and all(
        value.text and _unit_target_spans(value.text, catalog) == [(0, len(value.text))]
        for value in group.values
    )


def opening_project_tag_spans(text: str, catalog: ProjectTagCatalog) -> list[_Span]:
    """Return the tags that open *text* or one of its branches, in order.

    Only a tag up front picks a project: nothing but directives, whole
    ``%{...}`` groups, and other targets comes before it. A tag after prose only
    mentions one. Tags that name no project are left out.
    """
    from sase.agent._macro_swarm_parsing import split_leading_directive_prefix

    from .alt_inspect import alternations

    targets = {
        **{span[0]: (span, False) for span in _ref_target_spans(text)},
        **{span[0]: (span, True) for span in _resolved_tag_spans(text, catalog)},
    }
    spans = [
        span
        for group in alternations(text)
        for value in group.values
        for span in _shift(opening_project_tag_spans(value.text, catalog), value.start)
    ]
    pos = 0
    while True:
        body = split_leading_directive_prefix(text[pos:]).body.lstrip()
        found = targets.get(len(text) - len(body))
        if found is None:
            return sorted(spans)
        span, is_tag = found
        if is_tag:
            spans.append(span)
        pos = span[1]


def _resolved_tag_spans(text: str, catalog: ProjectTagCatalog) -> list[_Span]:
    if "+" not in text:
        return []
    from sase.project_tags import scan_project_tags_with_catalog

    return [
        (int(str(tag["start"])), int(str(tag["end"])))
        for tag in scan_project_tags_with_catalog(text, catalog)
        if _is_resolved(tag["resolution"])
    ]


def _tag_target_spans(text: str, catalog: ProjectTagCatalog | None) -> list[_Span]:
    """Return the tags launch treats as targets: anchored, or resolved."""
    if "+" not in text:
        return []
    from sase.project_tags import find_project_tags, scan_project_tags_with_catalog

    if catalog is None:
        tags = find_project_tags(text)
    else:
        tags = scan_project_tags_with_catalog(text, catalog)
    return [
        (int(str(tag["start"])), int(str(tag["end"])))
        for tag in tags
        if tag["anchored"] or _is_resolved(tag.get("resolution"))
    ]


def _is_resolved(resolution: object) -> bool:
    return isinstance(resolution, dict) and resolution.get("kind") == "resolved"


def _ref_target_spans(text: str) -> list[_Span]:
    """Return the ``#<workflow>:<ref>`` refs outside literal zones."""
    if "#" not in text:
        return []
    from sase.workspace_provider import get_embedded_vcs_tag_pattern

    from ._literal_zones import literal_zone_ranges
    from ._parsing_vcs_tags import extract_project_from_vcs_tag

    literal = literal_zone_ranges(text)
    spans: list[_Span] = []
    for match in get_embedded_vcs_tag_pattern().finditer(f"{text} "):
        start, end = match.start(), match.end() - 1
        if any(zone_start <= start < zone_end for zone_start, zone_end in literal):
            continue
        # A bare ``#git`` in prose names no project.
        ref = normalize_vcs_underscore_refs(text[start:end])
        if extract_project_from_vcs_tag(ref) is not None:
            spans.append((start, end))
    return spans


def _shift(spans: list[_Span], offset: int) -> list[_Span]:
    return [(start + offset, end + offset) for start, end in spans]


__all__ = [
    "opening_project_tag_spans",
    "replace_workspace_targets",
    "segment_has_project_tag_target",
]
