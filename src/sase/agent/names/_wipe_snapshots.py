"""Remember which snapshots hold the work of a turn that is being replaced.

The record lies in the turn's own directory, so a second attempt finds what the
first one saved. It names the exact claim: a later occupant of the directory or
the workspace never inherits it.
"""

from __future__ import annotations

import json
from collections.abc import Iterator
from dataclasses import asdict
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from sase.turns._workspace_retention.types import WorkspaceRetentionOwner
    from sase.workspace_provider.repo_snapshot import RepoSnapshot

_FILENAME = "diagnostics/replaced_turn_saved_work.json"
_SCHEMA_VERSION = 1


class WorkSnapshots:
    """The snapshots of one turn's repositories, saved as they are made."""

    def __init__(self, turn_dir: Path, owner: WorkspaceRetentionOwner) -> None:
        self._turn_dir = turn_dir
        self._workspace_num = owner.workspace_num
        self._claim = [
            owner.workspace_num,
            owner.workflow,
            owner.cl_name,
            owner.pid,
            owner.artifacts_timestamp,
        ]
        self._by_repo = self._read()

    def refresh(self, repo: Path, checkout: Path, *, label: str) -> None:
        """Make sure that a snapshot holds everything unsaved in *repo* now."""
        from sase.workspace_provider.repo_snapshot import refresh_repo_snapshot
        from sase.workspace_provider.snapshot import snapshot_source_fingerprint
        from sase.workspace_provider.snapshot_readback import saves_checkout

        key = str(repo)
        known = self._by_repo.get(key)
        if known is not None:
            if saves_checkout(known, checkout, self._workspace_num):
                return
            if known.matches_source(snapshot_source_fingerprint(repo)):
                # The files are the same, so the snapshot itself is damaged.
                known = None
                del self._by_repo[key]
        saved = refresh_repo_snapshot(
            key,
            known,
            workspace_dir=str(checkout),
            workspace_num=self._workspace_num,
            label=f"replaced-{label}",
            reason=f"{label} was replaced by a relaunch",
            notify=False,
        )
        if saved is not None and saved != self._by_repo.get(key):
            self._by_repo[key] = saved
            self._write()

    def saved(self) -> Iterator[tuple[str, str]]:
        """Return each repository with the manifest of its snapshot."""
        for repo, snapshot in sorted(self._by_repo.items()):
            yield repo, snapshot.manifest or snapshot.reference

    def _read(self) -> dict[str, RepoSnapshot]:
        from sase.workspace_provider.repo_snapshot import RepoSnapshot

        try:
            loaded = json.loads(
                (self._turn_dir / _FILENAME).read_text(encoding="utf-8")
            )
            if (
                loaded["schema_version"] != _SCHEMA_VERSION
                or loaded["claim"] != self._claim
            ):
                return {}
            snapshots = [RepoSnapshot(**item) for item in loaded["snapshots"]]
        except (OSError, ValueError, TypeError, KeyError):
            return {}
        return {snapshot.repo: snapshot for snapshot in snapshots}

    def _write(self) -> None:
        from sase.core.atomic_json import write_json_marker_atomic

        if not self._turn_dir.is_dir():
            return
        write_json_marker_atomic(
            self._turn_dir / _FILENAME,
            {
                "schema_version": _SCHEMA_VERSION,
                "claim": self._claim,
                "snapshots": [asdict(item) for item in self._by_repo.values()],
            },
        )


__all__ = ["WorkSnapshots"]
