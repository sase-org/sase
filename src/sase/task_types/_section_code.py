"""Safe Markdown for the code blocks in one part of a headed section.

``sase-core`` decides where the parts of a headed value start (``task_type/parts.rs``).
The writer of such a value puts a block's language straight behind the opening
backticks, and that language may hold backticks itself. Markdown reads such a line in
another way, so the block would run on into the parts below it.

This module finds the blocks of a single part, by the core's rules, and rewrites only
what Markdown would misread. It is for display alone and never moves a part's boundary.
"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence

#: A code fence line, optionally nested inside list items or block quotes.
_FENCE_LINE_RE = re.compile(r"^(?:\s|>|[-*+]\s|\d+[.)]\s)*(`{3,}|~{3,})(.*)$")
#: A fence behind nothing but spaces and list markers.
_OPEN_FENCE_RE = re.compile(r"^( *(?:(?:[-*+]|\d+[.)]) +)*)(`{3,}|~{3,})(.*)$")
#: The only fence the writer of a headed value uses.
_WRITTEN_FENCE_RE = re.compile(r"^( *)(`{3,})(.*)$")


def opening_fence(line: str) -> str:
    """Return the fence *line* opens a Markdown code block with, or ``""``."""

    match = _FENCE_LINE_RE.match(line)
    # Backticks behind backticks make an inline code span instead.
    if match is None or (match[1][0] == "`" and "`" in match[2]):
        return ""
    return match[1]


def closes_fence(line: str, fence: str) -> bool:
    """Return whether *line* ends a Markdown code block opened with *fence*."""

    match = _FENCE_LINE_RE.match(line)
    return bool(match and match[1].startswith(fence) and not match[2].strip())


def literal_fence(line: str) -> str:
    """Return *line* with an opening fence, if it has one, escaped to plain text."""

    fence = opening_fence(line)
    return line.replace(fence, f"\\{fence}", 1) if fence else line


def self_contained_code(text: str, *, first: int = 0) -> str:
    """Return a part's *text* so that no code block outlives it in Markdown.

    Blocks keep their language and their exact lines. Ordinary ones stay as they are, and
    so does all text that Markdown reads as the writer did. Lines before *first* are
    never code.
    """

    lines = text.split("\n")
    blocks = _code_blocks(lines, first)
    coded = {index for start, end in blocks.items() for index in range(start, end + 1)}
    rendered: list[str] = []
    index = 0
    while index < len(lines):
        line, end = lines[index], blocks.get(index)
        if end is not None:
            rendered += _block_markdown(lines[index : end + 1])
        elif (end := _markdown_block_end(lines, index)) and end not in coded:
            rendered += lines[index : end + 1]
        else:
            end = index
            # A list item ends an open block by itself.
            nested = line.lstrip(" ")[:1] not in ("`", "~")
            rendered.append(line if nested else literal_fence(line))
        index = end + 1
    return "\n".join(rendered)


def _code_blocks(lines: Sequence[str], first: int) -> Mapping[int, int]:
    """Map the first line of each code block to its last one, as the core reads them.

    The reading that leaves the fewest fences unmatched wins, then the longest fence. A
    line that may start with an inline code span stays prose on a tie.
    """

    longest_runs = [_longest_run("`", line) for line in lines]
    unmatched = [0] * (len(lines) + 1)
    ends: dict[int, int] = {}
    for index in range(len(lines) - 1, first - 1, -1):
        unmatched[index] = unmatched[index + 1]
        opener = _WRITTEN_FENCE_RE.match(lines[index])
        if opener is None or _is_heading(lines, index):
            continue
        indent, fence, info = opener.groups()
        unmatched[index] += "`" not in info
        maybe_span = fence in re.findall("`+", info)
        best: tuple[int, int] | None = None
        longest = 2
        for end in range(index + 1, len(lines)):
            if longest >= len(fence):
                break
            ticks = longest_runs[end]
            if longest < ticks <= len(fence) and lines[end] == indent + "`" * ticks:
                if best is None or unmatched[end + 1] <= best[0]:
                    best = unmatched[end + 1], end
            longest = max(longest, ticks)
        if best is not None and best[0] + maybe_span <= unmatched[index]:
            unmatched[index], ends[index] = best
    blocks: dict[int, int] = {}
    index = first
    while index < len(lines):
        if index in ends:
            blocks[index] = ends[index]
        index = ends.get(index, index) + 1
    return blocks


def _is_heading(lines: Sequence[str], index: int) -> bool:
    line = lines[index]
    after_blank = index > 0 and not lines[index - 1]
    return after_blank and line[1:].endswith(":") and not line[0].isspace()


def _block_markdown(lines: Sequence[str]) -> Sequence[str]:
    """Return a code block's lines with a fence that Markdown reads the same way."""

    opener, *body, closer = lines
    indent = closer.rstrip("`")
    # The opener repeats the closer. Any more backticks belong to the language.
    info = opener.removeprefix(closer)
    # A line further left would end the list item around the block, and so the block.
    exposed = any(line.strip() and not line.startswith(indent) for line in body)
    if "`" not in info and not exposed:
        return lines
    if exposed:
        indent = ""
    fence = "~" * max(3, 1 + max((_longest_run("~", line) for line in body), default=0))
    gap = " " if info.startswith("~") else ""
    return [f"{indent}{fence}{gap}{info}", *body, f"{indent}{fence}"]


def _markdown_block_end(lines: Sequence[str], start: int) -> int | None:
    """Return the last line of a block that only Markdown sees at *start*, if it ends.

    Every line up to there has to stay inside the list item that may hold the block.
    """

    opener = _OPEN_FENCE_RE.match(lines[start])
    if opener is None or not opening_fence(lines[start]):
        return None
    column = opener.end(1)
    deepest = column + 3 if opener[1].strip() else max(3, column)
    for index in range(start + 1, len(lines)):
        line = lines[index]
        indent = len(line) - len(line.lstrip(" "))
        if line.strip() and indent < column:
            return None
        if indent <= deepest and closes_fence(line, opener[2]):
            return index
    return None


def _longest_run(mark: str, line: str) -> int:
    return max((len(run) for run in re.findall(f"{mark}+", line)), default=0)
