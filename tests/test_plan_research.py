"""The shared reader for a plan's ``research:`` frontmatter."""

from __future__ import annotations

import pytest

from sase.ace.tui.modals.plan_approval_legend import (
    format_plan_research,
    research_entries_from_content,
)
from sase.sdd.plan_research import plan_research_entries
from tests.ace.tui._legend_tui_review_helpers import render_plain


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        (" research:a.md ", (("research:a.md", None),)),
        (
            ["research:a.md", "docs/b.md"],
            (("research:a.md", None), ("docs/b.md", None)),
        ),
        (
            [{"ref": "research:a.md", "why": " Sets \n the rules "}, "docs/b.md"],
            (("research:a.md", "Sets the rules"), ("docs/b.md", None)),
        ),
        ([{"ref": "research:a.md", "why": " "}], (("research:a.md", None),)),
        ([{"ref": "research:a.md", "why": 3}], (("research:a.md", None),)),
        ([{"why": "No report"}, {"ref": 3}, 7, None, "", ["x"]], ()),
        ({"ref": "research:a.md", "why": "A mapping is not a list"}, ()),
        (None, ()),
        (7, ()),
    ],
)
def test_reads_every_form_and_skips_the_rest(
    value: object, expected: tuple[tuple[str, str | None], ...]
) -> None:
    assert plan_research_entries({"research": value}) == expected


def test_missing_frontmatter_has_no_research() -> None:
    assert plan_research_entries(None) == plan_research_entries({}) == ()


def test_approval_screen_sees_reports_that_carry_a_reason() -> None:
    content = (
        "---\ntier: epic\nresearch:\n"
        "  - ref: research:a.md\n    why: Sets the rules\n"
        "  - docs/b.md\n---\nBody\n"
    )
    entries = research_entries_from_content(content)
    assert entries == (("research:a.md", "Sets the rules"), ("docs/b.md", None))
    lines = render_plain(format_plan_research(entries), width=60).splitlines()
    assert [line.rstrip() for line in lines] == [
        "∴ research:a.md",
        "  Sets the rules",
        "∴ docs/b.md",
    ]
