from __future__ import annotations

from pathlib import Path
from types import MappingProxyType
from typing import cast

import pytest

from sase.bead.model import BeadLink, Issue, IssueType, Status
from sase.bead.project import BeadProject
from sase.bead_pages.associations import BeadAssociationIndex
from sase.bead_pages.rendering import render_bead_page
from tests.sdd._hosted_artifact_link_helpers import (
    CORE_COMMIT,
    RESEARCH_BLOB,
    hosted_sidecars,
    stub_stitch_repositories,
)
from tests.test_bead.bead_page_rendering_test_helpers import (
    GOLDEN_DIR,
    ReferenceLinks,
    View,
)


def _linked_pair() -> tuple[View, Issue, Issue]:
    left = Issue(
        "sase-js",
        "Left",
        issue_type=IssueType.PLAN,
        status=Status.OPEN,
        links=[
            BeadLink(
                target_ref="bead:sase-ct",
                relation="related",
                description="shares the ACE-TUI flake root cause",
                origin="manual",
            )
        ],
    )
    right = Issue(
        "sase-ct",
        "Right",
        issue_type=IssueType.PLAN,
        status=Status.OPEN,
    )
    return View((left, right)), left, right


def _derived_pair() -> tuple[View, Issue, Issue]:
    left = Issue(
        "sase-tw",
        "Left",
        issue_type=IssueType.PLAN,
        status=Status.OPEN,
        links=[
            BeadLink(
                target_ref="bead:sase-ct",
                relation="related",
                description="derived from a shared epic",
                origin="derived",
            )
        ],
    )
    right = Issue(
        "sase-ct",
        "Right",
        issue_type=IssueType.PLAN,
        status=Status.OPEN,
    )
    return View((left, right)), left, right


def test_bead_page_renders_derived_origin_links() -> None:
    view, left, _right = _derived_pair()
    rendered = render_bead_page(
        cast(BeadProject, view),
        left,
        BeadAssociationIndex(MappingProxyType({})),
        link_resolver=ReferenceLinks(),
    )
    assert "## Links" in rendered
    assert "related" in rendered
    assert "bead:sase-ct" in rendered
    assert "derived from a shared epic" in rendered


def test_bead_page_renders_links_and_second_refresh_does_not_drop_them() -> None:
    view, left, _right = _linked_pair()
    first = render_bead_page(
        cast(BeadProject, view),
        left,
        BeadAssociationIndex(MappingProxyType({})),
        link_resolver=ReferenceLinks(),
    )
    second = render_bead_page(
        cast(BeadProject, view),
        left,
        BeadAssociationIndex(MappingProxyType({})),
        link_resolver=ReferenceLinks(),
    )
    assert first == second
    assert "<!-- sase:links:start -->" in first
    assert "## Links" in first
    assert "related" in first
    assert "bead:sase-ct" in first
    assert "shares the ACE-TUI flake root cause" in first
    assert "https://example.test/beads/sase-ct.md" in first


class _CountingLinks(ReferenceLinks):
    """A reference resolver that records every ref the renderer asks about."""

    def __init__(self) -> None:
        self.asked: list[str] = []

    def plan_url(self, plan_ref: str) -> str | None:
        self.asked.append(plan_ref)
        return super().plan_url(plan_ref)

    def bead_url(self, bead_id: str) -> str | None:
        self.asked.append(f"bead:{bead_id}")
        return super().bead_url(bead_id)

    def agent_url(self, agent_name: str) -> str | None:
        self.asked.append(f"agent:{agent_name}")
        return super().agent_url(agent_name)


def _crowded_store() -> tuple[View, Issue]:
    """One page's curated and automatic rows among many unrelated links."""

    page = Issue(
        "sase-pg",
        "Page under test",
        issue_type=IssueType.PLAN,
        status=Status.OPEN,
        links=[
            BeadLink(
                target_ref="bead:sase-nb",
                relation="related",
                description="curated neighbor",
                origin="manual",
            ),
            BeadLink(
                target_ref="plan:202612/page.md",
                relation="related",
                description="curated plan",
                origin="manual",
            ),
            BeadLink(
                target_ref="agent:alice.athena.sase-pg",
                relation="read",
                description="automatic reader",
                origin="read",
                direction="in",
            ),
        ],
    )
    neighbor = Issue("sase-nb", "Neighbor", issue_type=IssueType.PLAN)
    referrer = Issue(
        "sase-rf",
        "Referrer",
        issue_type=IssueType.PLAN,
        links=[
            BeadLink(
                target_ref="bead:sase-pg",
                relation="related",
                description="automatic referrer",
                origin="prompt_ref",
            )
        ],
    )
    unrelated = tuple(
        Issue(
            f"sase-u{index}",
            f"Unrelated {index}",
            issue_type=IssueType.PLAN,
            links=[
                BeadLink(
                    target_ref=f"plan:202612/unrelated_{index}.md",
                    relation="related",
                    description="elsewhere",
                    origin="manual",
                ),
                BeadLink(
                    target_ref=f"bead:sase-u{index + 1}",
                    relation="related",
                    description="elsewhere",
                    origin="derived",
                ),
            ],
        )
        for index in range(200)
    )
    return View((page, neighbor, referrer, *unrelated)), page


def test_link_urls_resolve_only_the_rendered_page_rows() -> None:
    view, page = _crowded_store()
    links = _CountingLinks()

    rendered = render_bead_page(
        cast(BeadProject, view),
        page,
        BeadAssociationIndex(MappingProxyType({})),
        link_resolver=links,
    )

    row_refs = {
        "agent:alice.athena.sase-pg",
        "bead:sase-pg",
        "bead:sase-nb",
        "bead:sase-rf",
        "plan:202612/page.md",
    }
    # Identity rendering may consult the resolver for the page's own plan;
    # the managed link tables must never resolve another bead's rows.
    assert set(links.asked) <= row_refs
    assert not any("unrelated" in ref or "sase-u" in ref for ref in links.asked)
    # Byte-identical to the renderer that resolved every ref in the store.
    assert rendered == (GOLDEN_DIR / "linked_rows.txt").read_text(encoding="utf-8")


def test_research_and_stitch_rows_link_through_the_shared_dispatch(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sidecars = hosted_sidecars(tmp_path, research_cloned=False)
    stub_stitch_repositories(monkeypatch, sidecars)
    sha = "abcdef1234567"
    page = Issue(
        "sase-pg",
        "Page under test",
        issue_type=IssueType.PLAN,
        status=Status.OPEN,
        links=[
            BeadLink(
                target_ref="research:202612/r/r__final.md",
                relation="derives-from",
                description="research behind this bead",
                origin="manual",
            ),
            BeadLink(
                target_ref=f"stitch:sase-core@{sha}",
                relation="related",
                description="landed in sase-core",
                origin="manual",
            ),
        ],
        refs=[
            "research:202612/r/r__notes.md",
            "file:explicit:0123456789abcdef01234567",
        ],
    )

    rendered = render_bead_page(
        cast(BeadProject, View((page,))),
        page,
        BeadAssociationIndex(MappingProxyType({})),
        link_resolver=sidecars.resolver,
    )

    assert "[research:202612/r/r__final.md][" in rendered
    assert f"{RESEARCH_BLOB}/202612/r/r__final.md" in rendered
    assert f"[stitch:sase-core@{sha}][" in rendered
    # The stitch links into its own repository, not the primary checkout's.
    assert f"{CORE_COMMIT}/{sha}" in rendered
    # The References section shares the dispatch and its plain-text fallback.
    assert (
        f"- [research:202612/r/r\\_\\_notes.md]({RESEARCH_BLOB}/202612/r/r__notes.md)"
        in rendered
    )
    assert "- file:explicit:0123456789abcdef01234567" in rendered
