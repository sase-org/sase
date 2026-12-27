"""Which bead pages change together."""

from __future__ import annotations

from collections.abc import Iterable

from sase.bead.model import Issue
from sase.bead_pages.paths import bead_lineage_root


def lineage_page_issues(issues: Iterable[Issue], root_id: str) -> tuple[Issue, ...]:
    """Return the beads whose pages a change in one lineage can touch, by ID.

    Those are the lineage itself and every bead that a run in it works on,
    because a bead's page shows the state of its runs.
    """
    every_issue = tuple(issues)
    lineage = {
        issue.id for issue in every_issue if bead_lineage_root(issue.id) == root_id
    }
    named = {
        issue.works_on.bead_id
        for issue in every_issue
        if issue.id in lineage and issue.works_on is not None
    }
    return tuple(
        sorted(
            (issue for issue in every_issue if issue.id in lineage | named),
            key=lambda issue: issue.id,
        )
    )


__all__ = ["lineage_page_issues"]
