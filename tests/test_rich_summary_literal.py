"""Literal text must survive the saved-summary markup round trip."""

from __future__ import annotations

import pytest
from rich.text import Text

from sase.ace.tui.widgets.prompt_panel._agent_clan_summary_text import (
    clan_summary_markup_text,
)
from sase.scripts._rich_summary import serialize_literal_lines

HOSTILE_LINES = (
    "[bold]not bold[/bold] and [/] and [/dim]",
    "[[x]] then ]]) and [@file:x] and [@click=app.quit]go[/]",
    "one trailing backslash \\",
    "two trailing backslashes \\\\",
    "three before a tag \\\\\\[red] and before a plain bracket \\[X] \\\\[1]",
    "opens [a bracket that",
    "closes] on the next line",
    "emoji codes :bug: and :bug:warning: but not 10:30:45",
    "[link=https://example.com]fake[/link] `[code]`",
)


@pytest.mark.parametrize("style", ["", "bold", "bold #D7AFFF"])
def test_hostile_lines_round_trip_unchanged(style: str) -> None:
    lines = [Text(line, style=style) for line in HOSTILE_LINES]

    parsed = clan_summary_markup_text(serialize_literal_lines(lines))

    assert parsed.plain == "\n".join(HOSTILE_LINES)


@pytest.mark.parametrize("line", HOSTILE_LINES)
def test_hostile_text_beside_styled_runs_keeps_both(line: str) -> None:
    row = Text().append("│ ", style="dim").append(line).append("tail", style="italic")

    parsed = clan_summary_markup_text(serialize_literal_lines([row, row]))

    assert parsed.plain == f"│ {line}tail\n│ {line}tail"
    italic = [
        parsed.plain[span.start : span.end]
        for span in parsed.spans
        if span.style == "italic"
    ]
    assert italic == ["tail", "tail"]


def test_link_spans_keep_a_target_with_an_equals_sign() -> None:
    url = "https://example.com/page?a=b&c=d"
    line = Text(url, style="bold")
    line.stylize(f"link {url}")

    parsed = clan_summary_markup_text(serialize_literal_lines([line]))

    assert parsed.plain == url
    assert f"link {url}" in {str(span.style) for span in parsed.spans}
