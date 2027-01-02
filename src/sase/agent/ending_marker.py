"""How an agent ended, kept in its directory when it is dismissed.

Dismissing or killing an agent deletes its ``done.json``, often before anybody
looked at the run it worked on. So the few facts that judge a run stay behind in
a marker of their own. ``done.json`` goes before it, and a revived agent gets
that back.

An agent that was dismissed before this marker existed only has its bundle in the
archive of dismissed agents.
"""

from __future__ import annotations

import json
import os
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from sase.agent.cut_off import read_meta
from sase.agent.ending_error import PROVIDER_FAILED_FIELD, error_line, provider_failed
from sase.core.atomic_json import write_json_marker_atomic

ENDING_MARKER = "run_ending.json"

#: What the marker keeps of ``done.json``.
_DONE_FIELDS = (
    "outcome",
    "finished_at",
    "retried_as_timestamp",
    "error",
    PROVIDER_FAILED_FIELD,
)
#: How the archive calls the ends of an agent that say how it ended. The others
#: are steps on the way, or what a later turn made of it.
_ARCHIVED_OUTCOMES = {"DONE": "completed", "FAILED": "failed"}
#: What the archive says instead of an error if the process only went away.
_NO_ERROR_RECORDED = "Runner exited without recording an error"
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
    if done.get("error"):
        facts = {
            "error": error_line(done),
            PROVIDER_FAILED_FIELD: provider_failed(done),
        }
        done = {**done, **facts}
    ending = {
        field: done[field]
        for field in _DONE_FIELDS
        if done.get(field) not in (None, "")
    }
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


def read_archived_ending(
    artifacts_dir: str | Path, meta: Mapping[str, Any]
) -> dict[str, Any] | None:
    """Return how the archive says that a dismissed agent ended.

    Returns ``None`` if the archive doesn't have this agent, or can't tell.
    """
    from sase.ace.dismissed_agents import dismissed_bundles_dir
    from sase.ace.dismissed_agents_paths import find_bundle

    try:
        path = find_bundle(dismissed_bundles_dir(), f"{Path(artifacts_dir).name}.json")
        bundle = json.loads(path.read_text(encoding="utf-8")) if path else {}
    except (OSError, ValueError):
        return None
    process = meta.get("process_identity")
    if not process or bundle.get("process_identity") != process:
        return None
    outcome = _ARCHIVED_OUTCOMES.get(str(bundle.get("status")))
    error = str(bundle.get("error_message") or "")
    if outcome is None or error.startswith(_NO_ERROR_RECORDED):
        return None
    return {"outcome": outcome, **({"error": error} if error else {})}


__all__ = ["ENDING_MARKER", "keep_ending", "read_archived_ending", "read_ending"]
