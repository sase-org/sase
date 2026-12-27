"""Display-time rendering of a task bead's typed body block."""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from sase.bead.model import Issue
from sase.core.rust import require_rust_binding
from sase.task_types._validation import plain_task_type_spec
from sase.task_types.registry import get_task_type_registry

TASK_TYPE_BODY_SEPARATOR = "---"
_UNKNOWN_TYPE_HEADER = "Task type: {slug} (not installed on this machine)"

#: A code fence line, optionally nested inside list items or block quotes.
_FENCE_LINE_RE = re.compile(r"^(?:\s|>|[-*+]\s|\d+[.)]\s)*(`{3,}|~{3,})(.*)$")

#: What ``md_escape`` leaves active in a heading line: entities, strikethrough,
#: and trailing ``#`` marks, which Markdown would drop.
_HEADING_MARKUP_RE = re.compile(r"&(?=#?\w+;)|~(?=~)|(?<=\s)#(?=#*\s*$)")


@dataclass(frozen=True, slots=True)
class _TaskTypeSectionPart:
    """One titled part of a section value; only the first has no heading."""

    heading: str | None
    text: str
    #: Index in the value's lines of the heading, or of the first part's start.
    line: int


def task_type_is_installed(slug: str) -> bool:
    """Return whether the live registry resolves *slug* on this machine."""
    return slug in get_task_type_registry().by_slug


def render_task_type_display_block(
    issue: Issue,
    *,
    registry: Any | None = None,
) -> str:
    """Return the Markdown block appended below a bead's description.

    The stored description is never modified. An unknown type degrades to the
    raw key/value pairs rather than failing the read.
    """

    slug = issue.task_type
    if not slug:
        return ""
    values = dict(issue.task_type_fields)
    resolved = get_task_type_registry() if registry is None else registry
    record = resolved.by_slug.get(slug)
    if record is None:
        return _degraded_unknown_block(slug, values)
    return _render_known_body(record.spec, values)


def _render_known_body(spec: Mapping[str, Any], values: Mapping[str, str]) -> str:
    filled = _values_for_template(spec, values)
    rendered = require_rust_binding("render_task_type_body")(
        plain_task_type_spec(spec),
        filled,
    )
    return str(rendered or "")


def _values_for_template(
    spec: Mapping[str, Any],
    values: Mapping[str, str],
) -> dict[str, str]:
    """Fill missing template-role fields with empty strings so optionals render."""

    filled = dict(values)
    fields = spec.get("fields")
    if not isinstance(fields, list):
        return filled
    for field in fields:
        if not isinstance(field, Mapping):
            continue
        name = field.get("name")
        if not isinstance(name, str) or not name or name in filled:
            continue
        roles = field.get("role") or ()
        if isinstance(roles, str):
            roles = (roles,)
        if "template" in roles:
            filled[name] = ""
    return filled


def render_task_type_sections(
    issue: Issue,
    *,
    registry: Any | None = None,
) -> list[dict[str, Any]]:
    """Return non-blank section fields in spec-declared order.

    Thin adapter over the ``render_task_type_sections`` Rust binding. Returns
    an empty list for untyped beads, uninstalled types, and types without
    sections. Each entry carries ``field``, ``label``, ``value``,
    ``quoted_data``, and an optional ``fence`` (plus ``glyph``/``accent_color``).
    A field marked ``headed`` adds ``parts``; read them with
    ``task_type_section_parts``.
    """

    slug = issue.task_type
    if not slug:
        return []
    values = dict(issue.task_type_fields)
    if not values:
        return []
    resolved = get_task_type_registry() if registry is None else registry
    record = resolved.by_slug.get(slug)
    if record is None:
        return []
    rendered = require_rust_binding("render_task_type_sections")(
        plain_task_type_spec(record.spec),
        values,
    )
    if not rendered:
        return []
    return [dict(section) for section in rendered]


def task_type_section_parts(
    section: Mapping[str, Any],
) -> tuple[_TaskTypeSectionPart, ...] | None:
    """Return the parts ``sase-core`` split a rendered section into.

    ``None`` means the value was never split, so it is shown whole and nothing
    says which of its lines are headings. A single part means it has none.
    """

    raw_parts = section.get("parts")
    if not raw_parts:
        return None
    lines = str(section.get("value") or "").split("\n")
    parts: list[_TaskTypeSectionPart] = []
    after = 0
    for raw in raw_parts:
        heading, text = raw.get("heading"), str(raw["text"])
        line = after
        if heading is not None:
            # Only blank lines can sit between one part's text and the next heading.
            line = lines.index(f"{heading}:", after)
            after = line + 1
        if text:
            after += text.count("\n") + 1
        parts.append(_TaskTypeSectionPart(heading, text, line))
    return tuple(parts)


def render_task_type_sections_markdown(
    issue: Issue,
    *,
    registry: Any | None = None,
    split_parts: bool = True,
) -> str:
    """Return ``## <Label>`` blocks for a bead's sections.

    Shared helper for detail surfaces: each section emits ``## <Label>``
    plus the stored value, with its single line breaks kept as Markdown hard
    breaks and each of its own headings as ``### <heading>``. Returns an empty
    string when the bead has no sections. Without *split_parts*, every value
    stays whole, which is how gate previews were saved before parts existed.
    """

    sections = render_task_type_sections(issue, registry=registry)
    if not sections:
        return ""
    blocks: list[str] = []
    for section in sections:
        label = str(section.get("label") or section.get("field") or "")
        blocks.append(f"## {label}")
        parts = task_type_section_parts(section) if split_parts else None
        if parts is None:
            value = str(section.get("value") or "").strip("\n")
            blocks.append(preserve_markdown_line_breaks(value))
            continue
        for part in parts:
            text = part.text.strip("\n")
            if part.heading is None:
                text = _literal_title_line(text)
            else:
                blocks.append(section_heading_markdown(part.heading))
            if text.strip():
                blocks.append(preserve_markdown_line_breaks(text))
    return "\n\n".join(blocks)


def section_heading_markdown(heading: str) -> str:
    """Return a section part's heading as an escaped ``###`` line."""

    from sase.agents_sync.rendering_markdown import md_escape

    return _HEADING_MARKUP_RE.sub(r"\\\g<0>", f"### {md_escape(heading)}")


def _literal_title_line(text: str) -> str:
    """Keep a title that starts like a code fence from opening one."""

    match = _FENCE_LINE_RE.match(text.partition("\n")[0])
    if match is None or not _opens_fence(match):
        return text
    start = match.start(1)
    return f"{text[:start]}\\{text[start:]}"


def preserve_markdown_line_breaks(text: str) -> str:
    """Return *text* with single line breaks written as Markdown hard breaks.

    Markdown folds a lone newline into a space, which would run a task's
    locator, metadata, and prose lines together. Two trailing spaces keep each
    break; lines inside code fences are left untouched.
    """

    lines = text.split("\n")
    rendered: list[str] = []
    fence = ""
    for line, following in zip(lines, [*lines[1:], ""], strict=True):
        match = _FENCE_LINE_RE.match(line)
        if fence:
            if match and match[1].startswith(fence) and not match[2].strip():
                fence = ""
        elif match and _opens_fence(match):
            fence = match[1]
        elif line.strip() and following.strip():
            line = f"{line.rstrip()}  "
        rendered.append(line)
    return "\n".join(rendered)


def _opens_fence(match: re.Match[str]) -> bool:
    """Return whether a fence-like line is not an inline code span."""

    return not (match[1][0] == "`" and "`" in match[2])


def _degraded_unknown_block(slug: str, values: Mapping[str, str]) -> str:
    lines = [_UNKNOWN_TYPE_HEADER.format(slug=slug)]
    if values:
        lines.append("")
        for key, value in values.items():
            if "\n" in value:
                fence = _backtick_fence(value)
                lines.append(f"### {key}")
                lines.append(f"{fence}")
                lines.append(value.strip("\n"))
                lines.append(f"{fence}")
            else:
                lines.append(f"- **{key}:** {value}")
    return "\n".join(lines)


def _backtick_fence(value: str) -> str:
    """Return a fence one backtick longer than the longest run in *value*."""

    longest = 0
    current = 0
    for char in value:
        if char == "`":
            current += 1
            longest = max(longest, current)
        else:
            current = 0
    return "`" * max(4, longest + 1)


__all__ = [
    "TASK_TYPE_BODY_SEPARATOR",
    "preserve_markdown_line_breaks",
    "render_task_type_display_block",
    "render_task_type_sections",
    "render_task_type_sections_markdown",
    "section_heading_markdown",
    "task_type_is_installed",
    "task_type_section_parts",
]
