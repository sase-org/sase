"""Discoverability cues for copyable items on the question and gate panes.

``user_question_modal.py`` is near the ``toobig`` limit, so the pane-cue
presentation helpers live here as pure functions that are unit-tested
without a TUI. The copying mixin applies them to the live modal.

The Copy shelf lists every declared snippet with the same keys the ``y``
panel uses. Prose chips, key pills, and the shelf title share the house
copy accent (``#00D7AF``). Copied state uses theme success colors.

The gate notes (``gate_notes.py``) share the fence, code, and literal-match
helpers, so both panes agree on what is code and what is a copyable value.
Muted text uses ``$foreground-muted`` and ``$foreground-disabled``: inside a
``Content`` span the ``$text-*`` tokens render at full contrast.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from typing import Literal

from textual.content import Content

from sase.core.question_copy_facade import QuestionCopyItem

from .question_copy_items import SNIPPET_KEY_POOL

TEAL = "#00D7AF"
SHELF_DIRECT_KEYS = True

KEYCAP_STYLE = f"bold #1a1a1a on {TEAL}"
UNCOPIED_CHIP_STYLE = f"bold $text on {TEAL} 20%"
COPIED_CHIP_STYLE = "$text-success on $success-muted"

CodeRole = Literal["fence", "backtick", "code"]
CODE_STYLES: dict[CodeRole, str] = {
    "fence": "$foreground-disabled",
    "backtick": "$foreground-disabled",
    "code": "$text on $foreground 8%",
}

_SHELF_TITLE_HINT_MIN_WIDTH = 48
_SHELF_CHECK_WIDTH = 2
_SHELF_STACK_VALUE_MIN = 28
_LABEL_CAP = 24
_VALUE_MAX_LINES = 8
_VALUE_MAX_CHARS = 640

_FENCE_OPEN_RE = re.compile(r"(?m)^( {0,3})(`{3,}|~{3,})([^\n]*)(?:\n|$)")
_INLINE_CODE_RE = re.compile(r"`([^`\n]+)`")


def _overlaps(start: int, end: int, ranges: tuple[tuple[int, int], ...]) -> bool:
    return any(
        start < block_end and end > block_start for block_start, block_end in ranges
    )


def fence_regions(
    text: str,
) -> tuple[tuple[tuple[int, int], ...], tuple[tuple[int, int], ...]]:
    """Return ``(fence_line_spans, fence_block_spans)`` for closed fences."""
    fence_lines: list[tuple[int, int]] = []
    blocks: list[tuple[int, int]] = []
    pos = 0
    while True:
        match = _FENCE_OPEN_RE.search(text, pos)
        if match is None:
            break
        marker = match.group(2)[0]
        min_len = len(match.group(2))
        open_start = match.start()
        open_line_end = (
            match.end() - 1 if match.group(0).endswith("\n") else match.end()
        )
        close_re = re.compile(
            rf"(?m)^( {{0,3}}){re.escape(marker)}{{{min_len},}}[ \t]*(?:\n|$)"
        )
        close = close_re.search(text, match.end())
        if close is None:
            pos = match.end()
            continue
        close_end = close.end() - 1 if close.group(0).endswith("\n") else close.end()
        fence_lines.append((open_start, open_line_end))
        fence_lines.append((close.start(), close_end))
        blocks.append((open_start, close.end()))
        pos = close.end()
    return tuple(fence_lines), tuple(blocks)


def code_spans(text: str) -> list[tuple[int, int, CodeRole]]:
    """Return role spans for closed fences and single-backtick inline code."""
    fence_lines, blocks = fence_regions(text)
    spans: list[tuple[int, int, CodeRole]] = [
        (start, end, "fence") for start, end in fence_lines
    ]
    for match in _INLINE_CODE_RE.finditer(text):
        if _overlaps(match.start(), match.end(), blocks):
            continue
        spans.append((match.start(), match.start() + 1, "backtick"))
        spans.append((match.start() + 1, match.end() - 1, "code"))
        spans.append((match.end() - 1, match.end(), "backtick"))
    return spans


def literal_spans(
    text: str,
    needles: Iterable[str],
    *,
    covered: bytearray | None = None,
    whole_words: bool = False,
) -> list[tuple[int, int, str]]:
    """Return ``(start, end, needle)`` for every free literal occurrence.

    Longer needles are placed first and a taken range is never marked again,
    so overlapping values resolve to the longest one. Pass the same *covered*
    buffer to a later call to rank its needles below the earlier ones.
    *whole_words* skips an occurrence that starts or ends inside a word.
    """
    taken = bytearray(len(text)) if covered is None else covered
    spans: list[tuple[int, int, str]] = []
    for needle in sorted(needles, key=len, reverse=True):
        if not needle:
            continue
        start = 0
        while True:
            idx = text.find(needle, start)
            if idx < 0:
                break
            start = idx + 1
            end = idx + len(needle)
            if any(taken[idx:end]):
                continue
            if whole_words and (_splits_word(text, idx) or _splits_word(text, end)):
                continue
            spans.append((idx, end, needle))
            taken[idx:end] = b"\x01" * len(needle)
    return spans


def _splits_word(text: str, index: int) -> bool:
    """Return whether *index* falls between two characters of one word."""
    if not 0 < index < len(text):
        return False
    return all(char.isalnum() or char == "_" for char in text[index - 1 : index + 1])


def build_question_prose_text(
    question_text: str,
    items: tuple[QuestionCopyItem, ...],
    copied_texts: frozenset[str] | set[str],
) -> Content:
    """Return the question as ``Content`` with chips and inline-code styling.

    Declared texts are matched longest first and already-marked ranges are
    never re-marked, so overlapping snippets resolve to the longest one.
    Code styling is applied first and chips last, so a chip wins inside
    backticks. The result's ``plain`` always equals ``question_text``.
    """
    content = Content(question_text)
    if not question_text:
        return content
    for start, end, role in code_spans(question_text):
        content = content.stylize(CODE_STYLES[role], start, end)
    for start, end, value in literal_spans(question_text, (i.text for i in items)):
        style = COPIED_CHIP_STYLE if value in copied_texts else UNCOPIED_CHIP_STYLE
        content = content.stylize(style, start, end)
    return content


def pane_keys_for_items(count: int) -> tuple[str, ...]:
    """Return the stable panel keys for ``count`` declared snippets."""
    return SNIPPET_KEY_POOL[:count]


def build_shelf_progress(
    total: int,
    copied_count: int,
    unavailable: int,
) -> Content | str:
    """Return the Copy-shelf border subtitle for copy progress.

    Questions without copy metadata get an empty subtitle so the shelf can
    hide. All-copied uses ``✓ all copied``; otherwise ``k/N copied``.
    """
    if total == 0 and unavailable == 0:
        return ""
    if total == 0:
        base: Content | None = None
    elif copied_count >= total:
        base = Content.styled("✓ all copied", "$success")
    else:
        base = Content.styled(f"{copied_count}/{total} copied", "dim")
    if unavailable <= 0:
        return base if base is not None else ""
    tail = Content.styled(f"{unavailable} unavailable", "$warning")
    if base is None:
        return tail
    return Content.assemble(base, (" · ", "dim"), tail)


def build_shelf_title(width: int, *, direct: bool = SHELF_DIRECT_KEYS) -> Content:
    """Return the Copy-shelf border title, dropping the hint when narrow."""
    title = Content.styled("Copy", f"bold {TEAL}")
    if width < _SHELF_TITLE_HINT_MIN_WIDTH:
        return title
    hint = "press a key or click" if direct else "y then key, or click"
    return Content.assemble(title, (f" · {hint}", "dim"))


def shelf_pill_text(key: str, direct: bool = SHELF_DIRECT_KEYS) -> str:
    """Return the inner pill label for one snippet key.

    Under ``direct``, digit keys are bare (``1``) and letter keys keep the
    ``y`` prefix (``yb``) so they do not collide with modal keys. Under
    ``chord``, every pill prints the full ``y``-then-key chord.
    """
    if not key:
        return ""
    if direct and key.isdigit():
        return key
    return f"y{key}"


def shelf_pill_width(keys: tuple[str, ...], *, direct: bool = SHELF_DIRECT_KEYS) -> int:
    """Return 3, or 4 when any letter key or the chord form is in play."""
    if not direct:
        return 4
    if any(not key.isdigit() for key in keys if key):
        return 4
    return 3


def shelf_label_column_width(labels: tuple[str | None, ...]) -> int:
    """Return the label-column width, or 0 when no item has a label."""
    present = [label for label in labels if label]
    if not present:
        return 0
    return min(max(len(label) for label in present), _LABEL_CAP) + 1


def shelf_is_stacked(content_width: int, label_width: int, pill_width: int) -> bool:
    """Return whether the shelf should stack label above value."""
    return content_width < (
        pill_width + label_width + _SHELF_CHECK_WIDTH + _SHELF_STACK_VALUE_MIN
    )


def shelf_value_display(text: str) -> tuple[str, str | None]:
    """Return display text and an overflow note for one shelf value.

    Tabs expand only for display. The clipboard still receives the exact
    declared text. Caps are 8 logical lines and 640 characters.
    """
    expanded = text.expandtabs()
    lines = expanded.split("\n")
    shown = "\n".join(lines[:_VALUE_MAX_LINES])
    if len(shown) > _VALUE_MAX_CHARS:
        remaining = len(expanded) - _VALUE_MAX_CHARS
        return shown[:_VALUE_MAX_CHARS], f"⋯ +{remaining} more chars"
    if len(lines) > _VALUE_MAX_LINES:
        remaining = len(lines) - _VALUE_MAX_LINES
        return shown, f"⋯ +{remaining} more lines"
    return shown, None


__all__ = [
    "CODE_STYLES",
    "COPIED_CHIP_STYLE",
    "KEYCAP_STYLE",
    "SHELF_DIRECT_KEYS",
    "TEAL",
    "UNCOPIED_CHIP_STYLE",
    "CodeRole",
    "build_question_prose_text",
    "build_shelf_progress",
    "build_shelf_title",
    "code_spans",
    "fence_regions",
    "literal_spans",
    "pane_keys_for_items",
    "shelf_is_stacked",
    "shelf_label_column_width",
    "shelf_pill_text",
    "shelf_pill_width",
    "shelf_value_display",
]
