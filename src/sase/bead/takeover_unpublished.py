"""Remember takeovers that no other copy of the bead store shows yet.

An agent claims a bead in its own workspace's store and then publishes the
claim. If that fails, or the store has nowhere to publish to, the next launch
would read the old assignee and could take the same bead over again. So the
takeover is also written down here, for this machine, until it is published.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import replace
from pathlib import Path

from sase.bead.model import Issue, Status


def remember_takeover(
    project: str, bead_id: str, *, earlier_owner: str, assignee: str
) -> None:
    """Record that *assignee* now has the bead that a store shows as
    *earlier_owner*'s."""
    from sase.core.atomic_json import write_json_marker_atomic

    path = _path(project, bead_id)
    path.parent.mkdir(parents=True, exist_ok=True)
    write_json_marker_atomic(
        path, {"earlier_owner": earlier_owner, "assignee": assignee}
    )


def forget_takeover(project: str, bead_id: str) -> None:
    """Drop the record once the store shows the takeover to everybody."""
    _path(project, bead_id).unlink(missing_ok=True)


def with_unpublished_takeover(project: str, issue: Issue) -> Issue:
    """Return *issue* with the assignee that this machine knows it has."""
    if issue.status is Status.CLOSED:
        return issue
    try:
        loaded = json.loads(_path(project, issue.id).read_text(encoding="utf-8"))
        earlier_owner, assignee = loaded["earlier_owner"], loaded["assignee"]
    except (OSError, ValueError, KeyError, TypeError):
        return issue
    if issue.assignee != earlier_owner or not isinstance(assignee, str):
        return issue
    return replace(issue, assignee=assignee)


def _path(project: str, bead_id: str) -> Path:
    from sase.core.paths import sase_subdir

    identity = hashlib.sha256(f"{project}\0{bead_id}".encode()).hexdigest()
    return sase_subdir("bead_takeovers") / f"{identity}.json"


__all__ = ["forget_takeover", "remember_takeover", "with_unpublished_takeover"]
