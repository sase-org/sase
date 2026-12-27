"""Shared section Markdown and typed-field search text."""

from __future__ import annotations

from html import unescape
from typing import Any

import pytest
from markdown_it import MarkdownIt

from sase.bead.model import Issue, IssueType
from sase.task_types import (
    preserve_markdown_line_breaks,
    render_task_type_sections,
    render_task_type_sections_markdown,
    section_heading_markdown,
    task_type_fields_search_text,
    task_type_section_parts,
)
from tests._task_type_section_helpers import (
    TRICKY_HEADINGS,
    TRICKY_TASK,
    install_section_task_type,
    section_issue,
)


def test_sections_render_in_declared_order_with_hard_breaks(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    install_section_task_type(monkeypatch)

    assert render_task_type_sections_markdown(section_issue()) == (
        "## Bob Task\n\n"
        "Task: bob.md#^cache-fix  \n"
        "Type: FEATURE\n\n"
        "ONLY_IN_TASK\n\n"
        "## Feedback\n\n"
        "Also cover ONLY_IN_FEEDBACK."
    )


@pytest.mark.parametrize(
    "issue",
    [
        Issue("alpha-1", "Untyped", issue_type=IssueType.TASK),
        Issue(
            "alpha-2",
            "No section fields",
            issue_type=IssueType.TASK,
            task_type="bug",
            task_type_fields={"location": "src/a.py"},
        ),
        section_issue(task_type="not_installed"),
        section_issue(task_type_fields={"bob_task": " \n "}),
    ],
)
def test_beads_without_sections_render_nothing(
    monkeypatch: pytest.MonkeyPatch, issue: Issue
) -> None:
    install_section_task_type(monkeypatch)

    assert render_task_type_sections_markdown(issue) == ""


def _sections(**fields: str) -> list[dict[str, Any]]:
    return render_task_type_sections(section_issue(task_type_fields=fields))


def test_headed_section_shows_each_of_its_headings(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    install_section_task_type(monkeypatch)
    issue = section_issue(
        task_type_fields={
            "bob_task": TRICKY_TASK,
            "requested_changes": "Look again.\n\nThe Goal:\n- One cache",
        }
    )

    markdown = render_task_type_sections_markdown(issue)

    # The code's own `Notes:` stays code, and so does every line of it.
    assert "```python\nfirst = 1\n\nNotes:\nsecond = 2\n```\n\n### Notes\n" in markdown
    assert "### The Goal\n\n- One cache  \n- No restarts\n\n" in markdown
    assert "### what's \\*next\\*?\n\n- Ship it\n\n## Feedback" in markdown
    # A field without the mark keeps its text whole.
    assert markdown.endswith("Look again.\n\nThe Goal:  \n- One cache")


def test_unsplit_markdown_keeps_the_layout_from_before_parts(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    install_section_task_type(monkeypatch)
    issue = section_issue(task_type_fields={"bob_task": TRICKY_TASK})

    assert render_task_type_sections_markdown(issue, split_parts=False) == (
        f"## Bob Task\n\n{preserve_markdown_line_breaks(TRICKY_TASK)}"
    )


def test_empty_parts_show_their_heading_alone(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    install_section_task_type(monkeypatch)
    issue = section_issue(task_type_fields={"bob_task": "Title\n\nNotes:\n\nThe Goal:"})

    assert render_task_type_sections_markdown(issue) == (
        "## Bob Task\n\nTitle\n\n### Notes\n\n### The Goal"
    )


@pytest.mark.parametrize("title", ["```sh is broken", "~~~", "Fix ``` in titles:"])
def test_a_title_never_opens_a_code_block(
    monkeypatch: pytest.MonkeyPatch, title: str
) -> None:
    install_section_task_type(monkeypatch)
    issue = section_issue(
        task_type_fields={"bob_task": f"{title}\nTask: a.md#^b\n\nNotes:\n- One"}
    )

    tokens = MarkdownIt().parse(render_task_type_sections_markdown(issue))

    assert [token.type for token in tokens if token.type == "fence"] == []
    assert [token.tag for token in tokens if token.type == "heading_open"] == [
        "h2",
        "h3",
    ]


@pytest.mark.parametrize(
    "heading",
    [
        "The Goal",
        "what's next?",
        "```sh``` and `x",
        "*a* _b_ [c](d) <e> | \\",
        "~~done~~",
        "R&D, &lt; and &#35;",
        "Ideas #",
        "##",
        "C#",
        "1. First",
        "✨ Später",
    ],
)
def test_section_headings_read_exactly_as_written(heading: str) -> None:
    parser = MarkdownIt().enable("strikethrough")

    rendered = parser.render(section_heading_markdown(heading))

    assert unescape(rendered) == f"<h3>{heading}</h3>\n"


def test_parts_name_the_line_each_heading_is_on(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    install_section_task_type(monkeypatch)
    [section] = _sections(bob_task=TRICKY_TASK)

    parts = task_type_section_parts(section)

    assert parts is not None
    lines = TRICKY_TASK.split("\n")
    assert [part.heading for part in parts] == [None, *TRICKY_HEADINGS]
    assert parts[0].line == 0
    assert [lines[part.line] for part in parts[1:]] == [
        f"{heading}:" for heading in TRICKY_HEADINGS
    ]
    # The first `Notes:` line is code.
    assert parts[1].line == lines.index("Notes:", lines.index("Notes:") + 1)


def test_parts_are_found_past_extra_blank_lines(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    install_section_task_type(monkeypatch)
    [section] = _sections(bob_task="\nTitle\n\n\nNotes:\n\n\nThe Goal:\n\n")

    parts = task_type_section_parts(section)

    assert parts is not None
    assert [(part.heading, part.line) for part in parts] == [
        (None, 0),
        ("Notes", 4),
        ("The Goal", 7),
    ]


def test_a_section_that_was_never_split_has_no_parts(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    install_section_task_type(monkeypatch)
    text = "Title\n\nNotes:\n- One"
    [headed, unmarked] = _sections(bob_task=text, requested_changes=text)

    assert task_type_section_parts(headed) is not None
    assert task_type_section_parts(unmarked) is None
    # An older core sends the headed field without parts.
    assert task_type_section_parts({**headed, "parts": []}) is None
    del headed["parts"]
    assert task_type_section_parts(headed) is None


def test_line_breaks_survive_markdown_rendering() -> None:
    rendered = MarkdownIt().render(
        preserve_markdown_line_breaks("one\ntwo\n\nthree\n- a\n  still a")
    )

    assert "one<br />\ntwo" in rendered
    assert "a<br />\nstill a" in rendered


@pytest.mark.parametrize("indent", ["", "  - ", "> "])
def test_code_inside_fences_is_left_untouched(indent: str) -> None:
    pad = ">" if indent == "> " else " " * len(indent)
    text = f"{indent}````sh\n{pad}a\n{pad}```\n{pad}b\n{pad}````"

    assert preserve_markdown_line_breaks(text) == text


def test_breaks_resume_after_a_fence_and_inline_backticks_do_not_open_one() -> None:
    assert preserve_markdown_line_breaks("```\nx\n```\na\nb") == "```\nx\n```\na  \nb"
    assert preserve_markdown_line_breaks("```x``` a\nb\nc") == "```x``` a  \nb  \nc"


def test_tricky_task_keeps_its_code_block_verbatim() -> None:
    assert (
        "```python\nfirst = 1\n\nNotes:\nsecond = 2\n```"
        in preserve_markdown_line_breaks(TRICKY_TASK)
    )


def test_search_text_skips_launch_recipes_and_digests() -> None:
    text = task_type_fields_search_text(section_issue())

    assert "ONLY_IN_TASK" in text
    assert "ONLY_IN_FEEDBACK" in text
    assert "ONLY_IN_BLOCK" not in text
    assert "ONLY_IN_DIGEST" not in text
    assert task_type_fields_search_text(Issue("alpha-1", "Untyped")) == ""
