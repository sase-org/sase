"""Display-time rendering of a task bead's typed body block."""

from __future__ import annotations

import re
from collections.abc import Mapping
from typing import Any

from sase.bead.model import Issue
from sase.core.rust import require_rust_binding
from sase.task_types._validation import plain_task_type_spec
from sase.task_types.registry import get_task_type_registry

TASK_TYPE_BODY_SEPARATOR = "---"
_UNKNOWN_TYPE_HEADER = "Task type: {slug} (not installed on this machine)"

#: A code fence line, optionally nested inside list items or block quotes.
_FENCE_LINE_RE = re.compile(r"^(?:\s|>|[-*+]\s|\d+[.)]\s)*(`{3,}|~{3,})(.*)$")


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


def render_task_type_sections_markdown(
    issue: Issue,
    *,
    registry: Any | None = None,
) -> str:
    """Return ``## <Label>`` blocks for a bead's sections.

    Shared helper for detail surfaces: each section emits ``## <Label>``
    plus the stored value, with its single line breaks kept as Markdown hard
    breaks. Returns an empty string when the bead has no sections.
    """

    sections = render_task_type_sections(issue, registry=registry)
    if not sections:
        return ""
    blocks: list[str] = []
    for section in sections:
        label = str(section.get("label") or section.get("field") or "")
        value = str(section.get("value") or "").strip("\n")
        blocks.append(f"## {label}\n\n{preserve_markdown_line_breaks(value)}")
    return "\n\n".join(blocks)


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
        elif match and not (match[1][0] == "`" and "`" in match[2]):
            fence = match[1]
        elif line.strip() and following.strip():
            line = f"{line.rstrip()}  "
        rendered.append(line)
    return "\n".join(rendered)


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
    "task_type_is_installed",
]
