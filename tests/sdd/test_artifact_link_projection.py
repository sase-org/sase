"""Tests for the artifact-link Markdown projection."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest

from sase.sdd._artifact_link_projection import render_artifact_link_projection
from sase.sdd._artifact_link_refresh import preview_artifact_link_projection_file
from tests.sdd._hosted_artifact_link_helpers import (
    CORE_COMMIT,
    RESEARCH_BLOB,
    hosted_sidecars,
    stub_stitch_repositories,
)

_SHA = "abcdef1234567"


def test_derived_origin_row_renders_in_the_links_block() -> None:
    resolver = SimpleNamespace(artifact_url=lambda _ref: None)

    rendered = render_artifact_link_projection(
        "# X\n",
        artifact_id="plan:202608/x.md",
        rows=[
            {
                "source_ref": "plan:202608/x.md",
                "relation": "implements",
                "target_ref": "bead:sase-tw",
                "description": "derived from this plan's bead_id: frontmatter",
                "origin": "derived",
                "uses": 1,
            }
        ],
        resolver=resolver,
    )

    assert "## Links" in rendered
    assert "implements" in rendered
    assert "bead:sase-tw" in rendered


def test_plan_links_entry_renders_a_research_link_without_a_research_clone(
    tmp_path: Path,
) -> None:
    """The proposal inlet path links research even where it was never cloned."""

    sidecars = hosted_sidecars(tmp_path, research_cloned=False)
    plan = sidecars.store.kind_root("plans") / "202612" / "x.md"
    plan.parent.mkdir(parents=True)
    plan.write_text("# X\n", encoding="utf-8")

    _document, _current, updated = preview_artifact_link_projection_file(
        plan,
        artifact_id="plan:202612/x.md",
        rows=[
            {
                "source_ref": "plan:202612/x.md",
                "relation": "derives-from",
                "target_ref": "research:202612/x/x__final.md",
                "description": "final research report",
                "origin": "manual",
                "uses": 1,
            }
        ],
        store=sidecars.store,
        resolver=sidecars.resolver,
    )

    assert "| derives-from | [research:202612/x/x__final.md][1] |" in updated
    assert f"[1]: {RESEARCH_BLOB}/202612/x/x__final.md" in updated


def test_stitch_row_in_referenced_by_renders_as_a_commit_link(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sidecars = hosted_sidecars(tmp_path, research_cloned=False)
    stub_stitch_repositories(monkeypatch, sidecars)

    rendered = render_artifact_link_projection(
        "# X\n",
        artifact_id="plan:202612/x.md",
        rows=[
            {
                "source_ref": f"stitch:sase-core@{_SHA}",
                "relation": "cites",
                "target_ref": "plan:202612/x.md",
                "description": "commit cites the plan",
                "origin": "prompt_ref",
                "uses": 2,
            }
        ],
        resolver=sidecars.resolver,
    )

    assert "## Referenced By" in rendered
    assert f"[stitch:sase-core@{_SHA}][1]" in rendered
    assert f"[1]: {CORE_COMMIT}/{_SHA}" in rendered
