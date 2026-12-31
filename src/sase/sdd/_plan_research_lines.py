"""Source lines of a plan's frontmatter ``research:`` field."""

from __future__ import annotations


def research_key_line(content: str) -> int | None:
    """Return the 1-based line of the frontmatter ``research:`` key, if any."""
    from sase.sdd.frontmatter import frontmatter_span

    end = frontmatter_span(content)
    if end is None:
        return None
    for lineno, raw_line in enumerate(content[4:end].splitlines(), start=2):
        stripped = raw_line.strip()
        if stripped.startswith("research:") or stripped.startswith("research :"):
            return lineno
    return None


def research_item_lines(content: str, count: int) -> list[int | None]:
    """Return best-effort 1-based lines for ``research:`` and its items."""
    key_line = research_key_line(content)
    if key_line is None:
        return [None] * count
    from sase.sdd.frontmatter import frontmatter_span

    end = frontmatter_span(content)
    if end is None:
        return [key_line] * count
    raw_lines = content[4:end].splitlines()
    # ``key_line`` counts from the opening fence: index 0 is the fence,
    # so the key sits at raw_lines[key_line - 2].
    key_index = key_line - 2
    key_text = raw_lines[key_index] if 0 <= key_index < len(raw_lines) else ""
    if key_text.split(":", 1)[-1].strip():
        return [key_line] * count
    lines: list[int | None] = []
    item_indent: int | None = None
    for offset in range(key_index + 1, len(raw_lines)):
        if len(lines) >= count:
            break
        text = raw_lines[offset].strip()
        if not text:
            continue
        indent = len(raw_lines[offset]) - len(raw_lines[offset].lstrip())
        is_item = text == "-" or text.startswith("- ")
        if is_item and item_indent in (None, indent):
            item_indent = indent
            lines.append(offset + 2)
        elif indent == 0:
            break
    while len(lines) < count:
        lines.append(key_line)
    return lines
