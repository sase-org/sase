"""The sentence a follower leaves about its work, kept with its run records.

SASE reads it when the agent ends. Until then a second one replaces it.
"""

from __future__ import annotations

from collections.abc import Iterable
from pathlib import Path

from sase.core.atomic_json import write_json_marker_atomic

_DRAFT_FILENAME = "bead_contribution.json"


def contribute_command(bead_id: str) -> str:
    """Return the command that leaves the sentence, for an agent to fill in."""
    return f"sase bead contribute {bead_id} -s '<sentence>'"


def write_contribution_draft(
    artifacts_dir: Path | str, bead_id: str, summary: str
) -> None:
    """Keep *summary* as what this run did for *bead_id*."""
    write_json_marker_atomic(
        Path(artifacts_dir) / _DRAFT_FILENAME,
        {"bead_id": bead_id, "summary": summary},
    )


def read_contribution_draft(
    artifact_dirs: Iterable[Path | str], bead_id: str
) -> str | None:
    """Return the sentence about *bead_id* in the first directory that has one."""
    from sase.agent.names._lookup_artifacts import read_json_dict

    for artifacts_dir in artifact_dirs:
        draft = read_json_dict(Path(artifacts_dir) / _DRAFT_FILENAME) or {}
        summary = draft.get("summary")
        if draft.get("bead_id") == bead_id and isinstance(summary, str) and summary:
            return summary
    return None


__all__ = [
    "contribute_command",
    "read_contribution_draft",
    "write_contribution_draft",
]
