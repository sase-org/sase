"""The runs on a bead: other beads that were created to work on it.

A run names its bead in ``works_on``, and the bead gets an ordinary dependency
on the run. Both facts are needed: a dependency alone is any other blocker, and
a run whose dependency was removed no longer holds the bead.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping

from sase.bead.model import Issue
from sase.core.time import parse_local


#: Glyph and label of a delivered bead's row in the output of a close command.
DELIVERED_ROW = ("↳", "Delivered")


def is_run_on(issue: Issue | None, bead_id: str) -> bool:
    """Return whether *issue* is a run that works on *bead_id*."""
    return (
        issue is not None
        and issue.works_on is not None
        and issue.works_on.bead_id == bead_id
    )


def bead_runs(bead_id: str, dependencies: Iterable[Issue | None]) -> tuple[Issue, ...]:
    """Return the runs among a bead's resolved dependencies, newest first."""
    runs = [
        issue
        for issue in dependencies
        if issue is not None and is_run_on(issue, bead_id)
    ]
    return tuple(sorted(runs, key=_created_order, reverse=True))


def _created_order(run: Issue) -> tuple[float, str]:
    created = parse_local(run.created_at)
    return (0.0 if created is None else created.timestamp(), run.id)


def delivered_bead_ids(outcome: Mapping[str, object]) -> list[str]:
    """Return the beads that closed because a run on them closed.

    *outcome* is what a close mutation reported. Beads that closed with their
    delegated work are not among them.
    """
    cascade_closed = outcome.get("cascade_closed_ids")
    issues = outcome.get("issues")
    if not isinstance(cascade_closed, list) or not isinstance(issues, list):
        return []
    from sase.core.bead_read_facade import delivered_by

    return [
        str(issue["id"])
        for issue in issues
        if issue["id"] in cascade_closed and delivered_by(issue.get("close_reason"))
    ]


def delivered_bead_ids_from_output(text: str) -> list[str]:
    """Return the delivered beads that ``sase bead close`` printed rows for."""
    rows = (line.split(maxsplit=3) for line in text.splitlines())
    return [row[2] for row in rows if len(row) > 2 and tuple(row[:2]) == DELIVERED_ROW]


__all__ = [
    "DELIVERED_ROW",
    "bead_runs",
    "delivered_bead_ids",
    "delivered_bead_ids_from_output",
    "is_run_on",
]
