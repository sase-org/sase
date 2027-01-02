"""How an agent ended, kept in its directory when it is dismissed.

Dismissing or killing an agent deletes its ``done.json``, often before anybody
looked at the run it worked on. So the few facts that judge a run stay behind in
a marker of their own. ``done.json`` goes before it, and a revived agent gets
that back.
"""

from __future__ import annotations

import os
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from sase.agent.cut_off import read_meta
from sase.core.atomic_json import write_json_marker_atomic

ENDING_MARKER = "run_ending.json"

#: What the marker keeps of ``done.json``.
_DONE_FIELDS = ("outcome", "finished_at", "retried_as_timestamp")
#: The process that ended. Another one means that the agent runs again.
_PROCESS_FIELDS = ("pid", "process_identity")


def keep_ending(artifacts_dir: str | Path) -> None:
    """Write the marker, just before the agent's files are deleted.

    Only an agent with a launch bead needs one. Without a ``done.json`` the
    marker has no outcome, unless an earlier one says more.
    """
    directory = Path(artifacts_dir)
    meta = read_meta(directory, "agent_meta.json")
    if not meta.get("launch_bead_id"):
        return
    done = read_meta(directory, "done.json")
    if not done and read_ending(directory, meta) is not None:
        return
    ending = {field: done[field] for field in _DONE_FIELDS if done.get(field)}
    process = {field: meta.get(field) for field in _PROCESS_FIELDS}
    path = directory / ENDING_MARKER
    write_json_marker_atomic(path, {**ending, **process})
    if done:
        # When the agent ended counts, not when it was dismissed.
        ended_at = (directory / "done.json").stat().st_mtime
        os.utime(path, (ended_at, ended_at))


def read_ending(
    artifacts_dir: str | Path, meta: Mapping[str, Any]
) -> dict[str, Any] | None:
    """Return what the marker kept of ``done.json``, or ``None`` without a marker.

    *meta* is the agent's metadata now. A marker from before the agent ran again
    counts as none.
    """
    marker = read_meta(Path(artifacts_dir), ENDING_MARKER)
    if not marker or any(
        marker.get(field) != meta.get(field) for field in _PROCESS_FIELDS
    ):
        return None
    return {field: marker[field] for field in _DONE_FIELDS if marker.get(field)}


__all__ = ["ENDING_MARKER", "keep_ending", "read_ending"]
