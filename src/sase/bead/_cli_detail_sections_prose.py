"""Wrapped, highlighted prose shared by the bead detail section renderers."""

from __future__ import annotations

from sase.bead.cli_detail_prose import highlight_prose
from sase.bead.cli_detail_style import DetailStyle
from sase.markdown_wrap import MIN_PROSE_WRAP_WIDTH, wrap_markdown


def prose_lines(
    text: str,
    *,
    style: DetailStyle,
    wrap: int | None,
    indent: str,
) -> list[str]:
    body = text
    if wrap is not None:
        content_width = wrap - len(indent)
        if content_width >= MIN_PROSE_WRAP_WIDTH:
            body = wrap_markdown(text, width=content_width)

    plain_lines = body.split("\n")
    styled_lines = highlight_prose(body, style=style).split("\n")
    if len(styled_lines) != len(plain_lines):
        styled_lines = plain_lines
    return [
        f"{indent}{styled}" if plain else ""
        for plain, styled in zip(plain_lines, styled_lines, strict=True)
    ]
