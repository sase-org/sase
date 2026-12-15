"""Foreign external refs (``bob:`` locators) are not bugs in Artifacts Beads."""

from __future__ import annotations

from pathlib import Path

import pytest

from sase.ace.testing import make_patch
from sase.ace.tui.widgets.artifacts import beads_data
from sase.ace.tui.widgets.artifacts.beads_data_models import ProjectBead
from sase.bead.model import Issue, IssueType
from tests.ace.tui._artifacts_beads_filtering_test_helpers import (
    matched_bead_records,
)
from tests.ace.tui._artifacts_beads_helpers import snapshot


@pytest.fixture(autouse=True)
def _identity_project_aliases(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        "sase.project_aliases.resolve_project_alias_ref", lambda ref: ref
    )


def test_external_issue_links_ignore_bob_locators() -> None:
    bob_task = Issue(
        "alpha-bob",
        "Bob-bound task",
        issue_type=IssueType.TASK,
        external_ref="bob:bob.md#^alt-f",
        refs=["bob:req:0123456789ab"],
    )
    mirrored = Issue(
        "alpha-mirrored",
        "Mirrored task",
        issue_type=IssueType.TASK,
        external_ref="42",
    )
    bob_patch = make_patch(name="bob_patch")
    bob_patch.bug = "bob:bob.md#^alt-f"
    bug_patch = make_patch(name="bug_patch")
    bug_patch.bug = "bug:alpha#42"

    links = beads_data._build_external_issue_links(
        [ProjectBead("alpha", bob_task), ProjectBead("alpha", mirrored)],
        patches=(bob_patch, bug_patch),
        external_projects={},
        display_names={"alpha": "Alpha"},
    )

    assert ("alpha", "alpha-bob") not in links
    (mirrored_link,) = links[("alpha", "alpha-mirrored")]
    assert mirrored_link.external_ref == "bug:alpha#42"
    assert mirrored_link.relation == "mirrored"
    assert mirrored_link.reverse_beads == (mirrored,)
    assert mirrored_link.reverse_patches == (bug_patch,)


def test_has_bug_filter_ignores_bob_locators(tmp_path: Path) -> None:
    value = snapshot(tmp_path)
    value.tasks[0].issue.external_ref = "bob:bob.md#^alt-f"
    value.tasks[1].issue.external_ref = "bug:alpha#42"

    assert [record.bead_id for record in matched_bead_records(value, "has:bug")] == [
        "alpha-open"
    ]
