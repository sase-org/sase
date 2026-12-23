"""Rich ``Text`` primitives for bounded persisted summary documents."""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass, replace
import re

from rich.cells import cell_len
from rich.console import Console
from rich.emoji import Emoji
from rich.markdown import Markdown
from rich.markup import RE_TAGS
from rich.text import Text

_MARKDOWN_CODE_THEME = "monokai"
_MARKDOWN_HINT_RE = re.compile(
    r"(?m)(?:"
    r"^\s{0,3}(?:#{1,6}\s|>\s|[-+*]\s|\d+[.)]\s|```|~~~)|"
    r"(?<!\\)(?:`|\*\*|__|~~|\[[^\]\n]+\]\([^\)\n]+\)|"
    r"(?<!\w)[*_][^*_\n]+[*_](?!\w))"
    r")"
)
_ESCAPED_BRACKET_RE = re.compile(r"(\\+)\[")
_EMOJI_CODE_RE = re.compile(r":(?=([^\s:]+):)")


@dataclass(frozen=True)
class _RenderedMarkdown:
    """Markdown rendered to complete, independently serializable lines."""

    lines: tuple[Text, ...]
    used_markdown: bool
    truncated: bool = False

    def cap(self, max_lines: int, *, width: int) -> _RenderedMarkdown:
        """Return at most ``max_lines``, adding an ellipsis only if truncated."""
        if max_lines < 1:
            return replace(self, lines=(), truncated=bool(self.lines))
        if len(self.lines) <= max_lines:
            return self

        kept = [line.copy() for line in self.lines[:max_lines]]
        last = kept[-1]
        last.truncate(max(width - 1, 0), overflow="crop")
        last.append("…")
        return replace(self, lines=tuple(kept), truncated=True)

    def styled(self, style: str) -> _RenderedMarkdown:
        """Layer a base style under the semantic Markdown styles."""
        lines: list[Text] = []
        for source in self.lines:
            line = source.copy()
            if line:
                line.stylize(style, 0, len(line))
            lines.append(line)
        return replace(self, lines=tuple(lines))

    @property
    def markup(self) -> str:
        """Serialize the styled lines as parseable Rich markup."""
        return "\n".join(line.markup for line in self.lines)


def render_markdown_lines(value: str, *, width: int) -> _RenderedMarkdown:
    """Render Markdown at a deterministic width without capture padding."""
    width = max(width, 1)
    stripped = value.strip()
    if not stripped:
        return _RenderedMarkdown((), used_markdown=False)

    console = summary_console(width)
    uses_markdown = _MARKDOWN_HINT_RE.search(stripped) is not None
    if not uses_markdown:
        lines = Text(stripped).wrap(console, width, overflow="fold")
        return _RenderedMarkdown(_trim_lines(lines), used_markdown=False)

    with console.capture() as capture:
        console.print(
            Markdown(
                stripped,
                code_theme=_MARKDOWN_CODE_THEME,
                inline_code_theme=_MARKDOWN_CODE_THEME,
                hyperlinks=False,
            ),
            end="",
        )
    rendered = Text.from_ansi(capture.get())
    return _RenderedMarkdown(
        _trim_lines(rendered.split("\n", allow_blank=True)),
        used_markdown=True,
    )


def shorten_text(value: Text, *, width: int) -> Text:
    """Shorten one styled line to a visible-cell width."""
    shortened = value.copy()
    shortened.truncate(max(width, 0), overflow="ellipsis")
    return shortened


def visible_width(value: Text | str) -> int:
    """Return terminal cell width rather than Python character count."""
    return cell_len(value.plain if isinstance(value, Text) else value)


def serialize_lines(lines: tuple[Text, ...] | list[Text]) -> str:
    """Serialize only after all line-level sizing and composition is complete."""
    return "\n".join(line.markup for line in lines)


def serialize_literal_lines(lines: Iterable[Text]) -> str:
    """Serialize styled lines so quoted text survives a Rich markup round trip.

    ``Text.markup`` escapes one run at a time, which is not enough for text the
    author did not write as markup: it doubles a trailing backslash, drops the
    one in ``\\[X]``, lets ``[a`` and ``b]`` on neighboring lines join into a tag,
    and leaves ``:bug:`` to become an emoji. Escape the joined document instead,
    one run between emitted tags at a time.
    """
    document = Text("\n").join(lines)
    plain = document.plain
    events: list[tuple[int, int, str]] = []
    for span in document.spans:
        if span.end <= span.start or not span.style:
            continue
        opening, closing = _style_tags(str(span.style))
        events.append((span.start, 1, opening))
        events.append((span.end, 0, closing))
    for match in _EMOJI_CODE_RE.finditer(plain):
        code = f":{match[1]}:"
        if Emoji.replace(code) != code:
            events.append((match.start(1), 1, "[none]"))
            events.append((match.end(1), 0, "[/none]"))
    # Close before opening at one offset so neighboring tags never interleave.
    events.sort(key=lambda event: event[:2])

    output: list[str] = []
    position = 0
    for offset, _order, tag in events:
        if offset > position:
            output.append(_escape_run(plain[position:offset], before_tag=True))
            position = offset
        output.append(tag)
    output.append(_escape_run(plain[position:], before_tag=False))
    return "".join(output)


def _style_tags(style: str) -> tuple[str, str]:
    """Return the markup tags for one span style."""
    name, _, target = style.partition(" ")
    if name == "link" and target:
        # ``[link url]`` breaks on the first ``=`` in the URL; this form does not.
        return f"[link={target}]", "[/link]"
    return f"[{style}]", f"[/{style}]"


def _escape_run(run: str, *, before_tag: bool) -> str:
    """Escape one unstyled stretch of a document for Rich's markup parser."""
    output: list[str] = []
    position = 0
    for match in RE_TAGS.finditer(run):
        output.append(_escape_plain_brackets(run[position : match.start()]))
        # The parser halves backslashes in front of a tag; one more escapes it.
        output.append(f"{match[2] * 2}\\[{match[3]}]")
        position = match.end()
    tail = _escape_plain_brackets(run[position:])
    if before_tag:
        tail += "\\" * (len(tail) - len(tail.rstrip("\\")))
    output.append(tail)
    return "".join(output)


def _escape_plain_brackets(text: str) -> str:
    """Keep the backslash the parser strips from ``\\[`` outside a tag."""
    return _ESCAPED_BRACKET_RE.sub(r"\1\\[", text)


def summary_console(width: int) -> Console:
    """Return a deterministic console for wrapping persisted summaries."""
    return Console(
        width=width,
        color_system="truecolor",
        force_terminal=True,
        force_interactive=False,
        legacy_windows=False,
        highlight=False,
        markup=False,
        emoji=False,
    )


def _trim_lines(lines: Iterable[Text]) -> tuple[Text, ...]:
    trimmed = [line.copy() for line in lines]
    for line in trimmed:
        line.rstrip()
    while trimmed and not trimmed[0].plain:
        trimmed.pop(0)
    while trimmed and not trimmed[-1].plain:
        trimmed.pop()
    return tuple(trimmed)
