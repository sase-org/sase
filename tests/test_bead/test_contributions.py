"""Followers' contributions in the model, search, touches, and bead pages."""

from __future__ import annotations

from typing import Any, cast

from sase.bead.cli_detail_json import issue_to_wire_dict
from sase.bead.cli_query_render import search_field_value
from sase.bead.contribution_codec import contributions_from_list
from sase.bead.model import BeadContribution, ContributionOutcome
from sase.bead.project import BeadProject
from sase.bead.touch_glyphs import EDITED_GLYPH, TOUCH_VERB_ORDER, touch_glyph
from sase.bead_pages.rendering import render_bead_page
from sase.core.bead_wire import issue_from_dict
from tests.test_bead.bead_page_rendering_test_helpers import (
    ReferenceLinks,
    fixtures,
    render_page,
)

_WIRE: dict[str, Any] = {
    "schema_version": 1,
    "agent": "alice.athena.demo.cdx",
    "outcome": "failed",
    "summary": "Order by creation date",
    "model": "gpt",
    "started_at": "2026-12-30T10:00:00-05:00",
    "finished_at": "2026-12-30T10:06:00-05:00",
    "tries": 2,
    "refs": ["plan:202612/demo.md", "abc1234567890"],
    "more_refs": 3,
    "unread": ["demo-7:000004:note_appended"],
}


def test_a_bead_decodes_its_contributions() -> None:
    issue = issue_from_dict({"id": "demo-7", "title": "Demo", "contributions": [_WIRE]})

    assert issue.contributions == [
        BeadContribution(
            agent="alice.athena.demo.cdx",
            outcome=ContributionOutcome.FAILED,
            summary="Order by creation date",
            model="gpt",
            started_at="2026-12-30T10:00:00-05:00",
            finished_at="2026-12-30T10:06:00-05:00",
            tries=2,
            refs=("plan:202612/demo.md", "abc1234567890"),
            more_refs=3,
            unread=("demo-7:000004:note_appended",),
        )
    ]
    assert issue_from_dict({"id": "demo-7", "title": "Demo"}).contributions == []


def test_an_unusable_contribution_does_not_hide_the_others() -> None:
    minimal = {"agent": "demo.cld", "outcome": "stopped"}

    assert contributions_from_list(
        [None, {"outcome": "done"}, {**_WIRE, "outcome": "new-state"}, minimal]
    ) == [BeadContribution(agent="demo.cld", outcome=ContributionOutcome.STOPPED)]
    assert contributions_from_list("not a list") == []


def test_search_snippets_have_the_text_that_core_matches() -> None:
    issue = issue_from_dict({"id": "demo-7", "title": "Demo", "contributions": [_WIRE]})

    assert search_field_value(issue, "contributions").splitlines() == [
        "alice.athena.demo.cdx",
        "Order by creation date",
        "plan:202612/demo.md",
        "abc1234567890",
    ]


def test_issue_json_leaves_contributions_out() -> None:
    # A working researcher may read this JSON, and must not see the others'
    # results in it.
    issue = issue_from_dict({"id": "demo-7", "title": "Demo", "contributions": [_WIRE]})

    assert "contributions" not in issue_to_wire_dict(issue)


def test_contributed_is_a_touch_verb_with_the_edited_glyph() -> None:
    assert "contributed" in TOUCH_VERB_ORDER
    assert touch_glyph({"contributed": 1, "read": 2}) == EDITED_GLYPH


def test_pages_list_one_bullet_per_follower() -> None:
    view, root, _phase, index = fixtures()
    assert "## Contributions" not in render_page(view, root, index)

    root.contributions = contributions_from_list(
        [_WIRE, {"agent": "alice.athena.demo.gem", "outcome": "done"}]
    )
    rendered = render_bead_page(
        cast(BeadProject, view), root, index, link_resolver=ReferenceLinks()
    )

    section = rendered.split("## Contributions\n\n", 1)[1].split("\n\n", 1)[0]
    assert section.splitlines() == [
        "- `alice.athena.demo.cdx` · failed · gpt · 2 tries"
        " · did not read 1 change · Order by creation date",
        "  - [plan:202612/demo.md](https://example.test/plans/202612/demo.md)",
        "  - abc1234567890",
        "  - +3 more",
        "- `alice.athena.demo.gem` · done · no summary",
    ]


def test_page_contributions_cannot_inject_markdown() -> None:
    view, root, _phase, index = fixtures()
    root.contributions = contributions_from_list(
        [{**_WIRE, "summary": "[x](https://evil.test) <b>`", "refs": []}]
    )

    rendered = render_page(view, root, index)

    assert "[x](https://evil.test)" not in rendered
    assert "<b>" not in rendered.split("## Contributions", 1)[1].split("##", 1)[0]
