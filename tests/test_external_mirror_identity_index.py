"""Identity-index coverage for the external issue mirror."""

from __future__ import annotations

import pytest

from sase.bead.model import Issue, IssueType
from sase.external_mirror._issue_planning import build_identity_index


def test_identity_index_skips_foreign_bob_locators(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        "sase.project_aliases.resolve_project_alias_ref", lambda ref: ref
    )
    # Two tasks in one Bob note used to collapse onto ``bug:sase#bob.md``.
    alt_f = Issue(
        "sase-f",
        "Alt-F task",
        issue_type=IssueType.TASK,
        external_ref="bob:bob.md#^alt-f",
    )
    alt_g = Issue(
        "sase-g",
        "Alt-G task",
        issue_type=IssueType.TASK,
        external_ref="bob:bob.md#^alt-g",
    )
    request = Issue(
        "sase-r",
        "Bob request",
        issue_type=IssueType.TASK,
        external_ref="bob:req:0123456789ab",
        refs=["bug:sase#42"],
    )
    mirrored = Issue(
        "sase-m",
        "Mirrored issue",
        issue_type=IssueType.TASK,
        external_ref="https://github.com/sase-org/sase/issues/7",
    )

    index = build_identity_index([alt_f, alt_g, request, mirrored], project="sase")

    assert sorted(index) == ["bug:gh_sase-org__sase#7", "bug:sase#42"]
    assert index["bug:gh_sase-org__sase#7"].bead is mirrored
    assert index["bug:gh_sase-org__sase#7"].mirrored is True
    assert index["bug:sase#42"].bead is request
    assert index["bug:sase#42"].mirrored is False
