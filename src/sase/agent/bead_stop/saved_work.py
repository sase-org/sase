"""Remember what a stop saved for one turn.

The record lives in the turn's own directory. It outlives the workspace claim,
so a later call can finish an interrupted save and every look can say where the
work is. It protects nothing by itself (see :mod:`sase.turns.stop_hold`) and is
no order to stop anybody.
"""

from __future__ import annotations

import json
from collections.abc import Iterator
from contextlib import ExitStack, contextmanager
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

from sase.agent.bead_stop.report import SavedRepo

if TYPE_CHECKING:
    from sase.workspace_provider.repo_snapshot import RepoSnapshot

type ClaimKey = tuple[int, str, str, int, str]
"""Workspace, workflow, Patch, owner PID and timestamp of a workspace claim."""

_FILENAME = "diagnostics/bead_stop_saved_work.json"
_SCHEMA_VERSION = 1


class SaveBusyError(Exception):
    """Another call is saving the same turn's work right now."""


@dataclass(frozen=True, slots=True)
class SavedWork:
    """How far saving one turn's work has come."""

    claim: ClaimKey
    process_identity: str | None
    canceled_bead_id: str
    close_event_id: str
    snapshots: tuple[RepoSnapshot, ...] = ()
    errors: tuple[str, ...] = ()
    """What the last attempt could not save."""

    finished: bool = False
    """The turn is over and its last changes were looked at."""

    @property
    def repos(self) -> tuple[SavedRepo, ...]:
        """Return where each repository's work can be restored from."""
        return tuple(
            SavedRepo(repo=snapshot.repo, ref=snapshot.manifest or snapshot.reference)
            for snapshot in self.snapshots
        )


def read_saved_work(turn_dir: str | Path) -> SavedWork | None:
    """Return the turn's record, or ``None`` without a readable one."""
    from sase.workspace_provider.repo_snapshot import RepoSnapshot

    try:
        loaded = json.loads((Path(turn_dir) / _FILENAME).read_text(encoding="utf-8"))
        if loaded.pop("schema_version") != _SCHEMA_VERSION:
            return None
        workspace, workflow, patch, pid, timestamp = loaded.pop("claim")
        return SavedWork(
            claim=(int(workspace), str(workflow), str(patch), int(pid), str(timestamp)),
            snapshots=tuple(RepoSnapshot(**item) for item in loaded.pop("snapshots")),
            errors=tuple(loaded.pop("errors")),
            **loaded,
        )
    except (OSError, ValueError, TypeError, KeyError, AttributeError):
        return None


def write_saved_work(turn_dir: str | Path, work: SavedWork) -> None:
    """Replace the turn's record. Raises ``OSError`` when that fails."""
    from sase.core.atomic_json import write_json_marker_atomic

    payload: dict[str, Any] = {"schema_version": _SCHEMA_VERSION, **asdict(work)}
    write_json_marker_atomic(Path(turn_dir) / _FILENAME, payload)


def forget_saved_work(turn_dir: str | Path) -> None:
    """Remove the record of a turn that goes on after all."""
    (Path(turn_dir) / _FILENAME).unlink(missing_ok=True)


@contextmanager
def saving(turn_dir: str | Path) -> Iterator[None]:
    """Let one call at a time save this turn's work.

    Raises :class:`SaveBusyError` instead of waiting, because the other call
    may be copying large files.
    """
    from sase.notification_gates.durability import file_lock
    from sase.notification_gates.models import GateError

    with ExitStack() as held:
        try:
            held.enter_context(
                file_lock(Path(turn_dir) / f"{_FILENAME}.lock", timeout=0)
            )
        except GateError as exc:
            raise SaveBusyError("another call is saving its work") from exc
        yield


__all__ = [
    "ClaimKey",
    "SaveBusyError",
    "SavedWork",
    "forget_saved_work",
    "read_saved_work",
    "saving",
    "write_saved_work",
]
