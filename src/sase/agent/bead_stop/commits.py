"""Which commits of a turn really landed."""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path
from typing import Any

from sase.agent.bead_stop.report import LandedCommit, unique_commits


def landed_commits(
    artifacts_dir: str | Path, meta: Mapping[str, Any], project: str
) -> tuple[LandedCommit, ...]:
    """Return the commits that the host confirmed for one turn.

    The core's commit rule leaves out failed and superseded attempts and SASE's
    own bookkeeping. A saved diff counts for that rule, but it landed nowhere, so it
    is left out here. A row that names no repository is a commit to *project* itself.
    Raises ``ValueError`` when the evidence cannot be read.
    """
    from sase.finalizers.commit_expectation_core import (
        COMMIT_EXPECTATION_WIRE_SCHEMA_VERSION,
        project_session_commit_status,
    )
    from sase.finalizers.commit_expectation_facts import read_turn_commits

    rows, error = read_turn_commits(Path(artifacts_dir), meta)
    if error is not None:
        raise ValueError(error)
    landed = []
    for row, fact in rows:
        if fact["method"] == "create_proposal":
            continue
        status = project_session_commit_status(
            {
                "schema_version": COMMIT_EXPECTATION_WIRE_SCHEMA_VERSION,
                "mode": "optional",
                "markers": [fact],
                "terminal": "settled",
            }
        )
        if status.commit_count:
            sha = str(fact.get("commit_sha") or fact.get("result"))
            subject, *_ = str(row.get("message") or "").strip().splitlines() or [""]
            landed.append(
                LandedCommit(str(row.get("repo_name") or project), sha, subject)
            )
    return unique_commits(landed)


__all__ = ["landed_commits"]
