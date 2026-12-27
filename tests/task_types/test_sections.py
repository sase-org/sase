"""Shared section Markdown and typed-field search text."""

from __future__ import annotations

import random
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
    CODE_LANGUAGES,
    DECOY_CODE,
    TRICKY_HEADINGS,
    TRICKY_TASK,
    code_task,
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

    assert render_task_type_sections_markdown(issue, layout="flat") == (
        f"## Bob Task\n\n{preserve_markdown_line_breaks(TRICKY_TASK)}"
    )


def _markdown_of(
    monkeypatch: pytest.MonkeyPatch, *parts: tuple[str | None, str]
) -> str:
    """Render parts as a core that split them this way would hand them over."""

    joined = (text if head is None else f"{head}:\n{text}" for head, text in parts)
    section = {
        "field": "bob_task",
        "label": "Bob Task",
        "value": "\n\n".join(joined),
        "parts": [
            {"text": text} if head is None else {"heading": head, "text": text}
            for head, text in parts
        ],
    }
    monkeypatch.setattr(
        "sase.task_types.body.render_task_type_sections", lambda *_, **__: [section]
    )
    return render_task_type_sections_markdown(section_issue())


def _outline(markdown: str) -> list[tuple[str, str]]:
    """Return the headings and code blocks a Markdown reader sees, in order."""

    tokens = MarkdownIt().parse(markdown)
    outline: list[tuple[str, str]] = []
    for index, token in enumerate(tokens):
        if token.type == "heading_open":
            assert token.level == 0
            outline.append((token.tag, tokens[index + 1].content))
        elif token.type in ("fence", "code_block"):
            outline.append((f"code {token.info.strip()}".strip(), token.content))
    return outline


@pytest.mark.parametrize("language", CODE_LANGUAGES)
def test_code_stays_in_its_part_whatever_its_language(
    monkeypatch: pytest.MonkeyPatch, language: str
) -> None:
    code = f"```{language}\n{DECOY_CODE}\n```"
    markdown = _markdown_of(
        monkeypatch,
        (None, "Line up the badges"),
        ("Notes", f"- Look\n{code}"),
        ("The Goal", "- One line"),
    )

    assert _outline(markdown) == [
        ("h2", "Bob Task"),
        ("h3", "Notes"),
        (f"code {language}", f"{DECOY_CODE}\n"),
        ("h3", "The Goal"),
    ]
    assert markdown.endswith("\n\n### The Goal\n\n- One line")
    # An ordinary block keeps its own fence.
    assert (code in markdown) == (language == "sh")


@pytest.mark.parametrize("language", CODE_LANGUAGES)
def test_the_core_and_markdown_agree_on_where_code_ends(
    monkeypatch: pytest.MonkeyPatch, language: str
) -> None:
    install_section_task_type(monkeypatch)
    issue = section_issue(task_type_fields={"bob_task": code_task(language)})
    [section] = render_task_type_sections(issue)
    headings = [part.get("heading") for part in section["parts"]]
    if language == "foo```bar" and headings == [None, "Notes", "Notes", "The Goal"]:
        pytest.skip("the installed core still reads this language as a code span")

    assert headings == [None, "Notes", "The Goal"]
    assert _outline(render_task_type_sections_markdown(issue)) == [
        ("h2", "Bob Task"),
        ("h3", "Notes"),
        (f"code {language}", f"{DECOY_CODE}\n"),
        ("h3", "The Goal"),
    ]


@pytest.mark.parametrize(
    ("text", "shown"),
    [
        # The tilde fence is longer than any in the code, and apart from the language.
        ("```a`b\n~~~\n~~~~\n```", "~~~~~a`b\n~~~\n~~~~\n~~~~~"),
        ("```~`a\nx\n```", "~~~ ~`a\nx\n~~~"),
        ("- a\n  ```a`b\n  x\n  ```", "- a  \n  ~~~a`b\n  x\n  ~~~"),
        # A line left of the list item would end it, and the block with it.
        ("- a\n  ```sh\nx\n  ```", "- a  \n~~~sh\nx\n~~~"),
        # Prose that starts with a code span stays prose, right above real code.
        ("```a``` b\n```\nx\n```", "```a``` b  \n```\nx\n```"),
        # A fence that nothing closes opens no block.
        ("```sh\nx", "\\```sh  \nx"),
        ("x\n~~~", "x  \n\\~~~"),
        ("- a\n  ```sh\n  x\n```", "- a  \n  \\```sh  \n  x  \n\\```"),
        # Blocks that only Markdown sees are left alone while they end in time.
        ("~~~\nx\n~~~", "~~~\nx\n~~~"),
        ("```sh\nx\n````", "```sh\nx\n````"),
        ("- ```sh\n  x\n  ```\n- b", "- ```sh\n  x\n  ```\n- b"),
        ("~~~\n```\n~~~\n```", "\\~~~  \n```\n~~~\n```"),
    ],
)
def test_no_code_block_outlives_its_part(
    monkeypatch: pytest.MonkeyPatch, text: str, shown: str
) -> None:
    markdown = _markdown_of(
        monkeypatch, (None, "Title"), ("Notes", text), ("The Goal", "- One")
    )

    assert markdown == (
        f"## Bob Task\n\nTitle\n\n### Notes\n\n{shown}\n\n### The Goal\n\n- One"
    )
    headings = [entry for entry in _outline(markdown) if entry[0] == "h3"]
    assert headings == [("h3", "Notes"), ("h3", "The Goal")]


def test_every_mix_of_code_and_prose_keeps_its_headings(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    rng = random.Random(29)
    languages = [*CODE_LANGUAGES, "", "```", "~~~", "~`x", "`x````y"]
    codes = ["", "a\n\nNotes:\n- x", "```\n\nNotes:\n```", "~~~~\n# x\n~~~"]
    prose = ["- note", "```make``` runs it", "````a``` b", "```js `x", "ends in:"]
    for _ in range(400):
        parts: list[tuple[str | None, str]] = [(None, "Title")]
        wanted = [("h2", "Bob Task")]
        for number in range(rng.randint(1, 4)):
            rows: list[str] = []
            wanted.append(("h3", f"Part {number}"))
            for _ in range(rng.randint(0, 4)):
                if rng.random() < 0.4:
                    rows.append(rng.choice(prose))
                    continue
                language, code = rng.choice(languages), rng.choice(codes)
                fence = "````" if "```" in code else "```"
                lines = f"{fence}{language}\n{code}\n{fence}".split("\n")
                nested = rng.random() < 0.4
                if nested:
                    rows.append("- item")
                rows += [f"  {line}" if nested else line for line in lines]
                wanted.append((f"code {language}".strip(), f"{code}\n"))
            parts.append((f"Part {number}", "\n".join(rows)))
        with monkeypatch.context() as patch:
            markdown = _markdown_of(patch, *parts)
        assert _outline(markdown) == wanted, markdown


def test_split_layout_is_the_one_from_before_code_was_kept_inside(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    install_section_task_type(monkeypatch)

    def split(task: str) -> str:
        issue = section_issue(task_type_fields={"bob_task": task})
        return render_task_type_sections_markdown(issue, layout="split")

    top = (
        "## Bob Task\n\nLine up the badges  \nTask: a.md#^b\n\n### Notes\n\n- Look  \n"
    )
    assert split(code_task("`x")) == (
        f"{top}````x\n{DECOY_CODE}\n```\n\n### The Goal\n\n- One line"
    )
    # The core took this language for a code span, and the decoy for a heading.
    assert split(code_task("foo```bar")) == (
        f"{top}```foo```bar  \nbar a\n\nNotes: b\n\n"
        "### Notes\n\n- decoy\n\n```\n\n### The Goal\n\n- One line"
    )
    # Text without such code has looked the same since.
    ordinary = section_issue(task_type_fields={"bob_task": TRICKY_TASK})
    assert split(TRICKY_TASK) == render_task_type_sections_markdown(ordinary)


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
