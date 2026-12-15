"""External issue action helpers for Artifacts Beads."""

from __future__ import annotations

from typing import Any

import pytest

from sase.ace.tui.actions._artifacts_beads_issue_mutations import (
    _attach_external_ref,
    _refs_with_canonical_bug_ref,
)
from sase.bead.model import Issue, IssueType


class _RecordingProject:
    def __init__(self) -> None:
        self.updates: list[tuple[str, dict[str, Any]]] = []

    def update(self, issue_id: str, **fields: Any) -> str:
        self.updates.append((issue_id, fields))
        return issue_id


def test_refs_with_canonical_bug_ref_appends_once_and_preserves_order() -> None:
    refs = ("plan:202608/beads.md",)

    updated = _refs_with_canonical_bug_ref(refs, "bug:alpha#42", "alpha")
    repeated = _refs_with_canonical_bug_ref(updated, "bug:alpha#42", "alpha")

    assert updated == ("plan:202608/beads.md", "bug:alpha#42")
    assert repeated == updated


def test_refs_with_canonical_bug_ref_deduplicates_equivalent_refs() -> None:
    updated = _refs_with_canonical_bug_ref(["bug:alpha#42"], "bug:alpha#42", "alpha")

    assert updated == ("bug:alpha#42",)


@pytest.mark.parametrize(
    ("external_ref", "expected_fields"),
    [
        ("", {"refs": ["bug:alpha#42"], "external_ref": "bug:alpha#42"}),
        ("bug:alpha#7", {"refs": ["bug:alpha#42"]}),
        ("bob:req:0123456789ab", {"refs": ["bug:alpha#42"]}),
        ("bob:bob.md#^alt-f", {"refs": ["bug:alpha#42"]}),
    ],
)
def test_attach_external_ref_claims_only_an_empty_slot(
    monkeypatch: pytest.MonkeyPatch,
    external_ref: str,
    expected_fields: dict[str, Any],
) -> None:
    monkeypatch.setattr(
        "sase.project_aliases.resolve_project_alias_ref", lambda ref: ref
    )
    issue = Issue(
        "alpha-task",
        "Task",
        issue_type=IssueType.TASK,
        external_ref=external_ref,
    )
    project = _RecordingProject()

    _attach_external_ref(project, issue, "bug:alpha#42", "alpha")

    assert project.updates == [("alpha-task", expected_fields)]
