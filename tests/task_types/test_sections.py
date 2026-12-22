"""Shared section Markdown and typed-field search text."""

from __future__ import annotations

import pytest
from markdown_it import MarkdownIt

from sase.bead.model import Issue, IssueType
from sase.task_types import (
    preserve_markdown_line_breaks,
    render_task_type_sections_markdown,
    task_type_fields_search_text,
)
from tests._task_type_section_helpers import (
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
    assert "```python\nfirst = 1\nsecond = 2\n```" in preserve_markdown_line_breaks(
        TRICKY_TASK
    )


def test_search_text_skips_launch_recipes_and_digests() -> None:
    text = task_type_fields_search_text(section_issue())

    assert "ONLY_IN_TASK" in text
    assert "ONLY_IN_FEEDBACK" in text
    assert "ONLY_IN_BLOCK" not in text
    assert "ONLY_IN_DIGEST" not in text
    assert task_type_fields_search_text(Issue("alpha-1", "Untyped")) == ""
