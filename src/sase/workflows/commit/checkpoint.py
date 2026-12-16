"""Checkpoint persistence for resumable commit workflows."""

from __future__ import annotations

import dataclasses
import json
import os
import time
import uuid
from collections.abc import Callable
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar, Token
from dataclasses import dataclass, field

from sase.core.atomic_json import write_text_atomic
from sase.core.paths import sase_subdir
from sase.output import print_status

_CHECKPOINT_VERSION = 1
_CHECKPOINT_FILENAME = "commit_state.json"


@dataclass
class CommitCheckpoint:
    """Snapshot of a `CommitWorkflow` invocation, persisted between attempts."""

    method: str
    payload: dict
    cwd: str
    version: int = _CHECKPOINT_VERSION
    cl_name: str | None = None
    project_file: str | None = None
    diff_path: str | None = None
    base_cl_name: str | None = None
    reserved_name: str | None = None
    parent_cl_name: str | None = None
    dispatch_result: str | None = None
    primary_revision: str | None = None
    pre_dispatch_revision: str | None = None
    pre_dispatch_unborn: bool = False
    commit_sha: str | None = None
    commit_tree: str | None = None
    pushed: bool | None = None
    dispatch_error: str | None = None
    publication_agent: str | None = None
    no_commit_dispatched: bool = False
    cs_name: str | None = None
    entry_id: str | None = None
    operation_id: str | None = None
    run_id: str | None = None
    completed_steps: list[str] = field(default_factory=list)
    created_at: float = field(default_factory=time.time)


CheckpointSave = Callable[[CommitCheckpoint], str | None]

_BOUND_CHECKPOINT: ContextVar[tuple[CommitCheckpoint, CheckpointSave | None] | None] = (
    ContextVar("sase_bound_commit_checkpoint", default=None)
)


@contextmanager
def bind_checkpoint_persistence(
    cp: CommitCheckpoint,
    save: CheckpointSave | None = None,
) -> Iterator[None]:
    """Bind the active checkpoint while dispatch mutates its payload.

    The binding lives in a ContextVar rather than the JSON payload, so no
    callable state is persisted and nested workflow calls restore their
    previous binding on exit.
    """
    token: Token[tuple[CommitCheckpoint, CheckpointSave | None] | None] = (
        _BOUND_CHECKPOINT.set((cp, save))
    )
    try:
        yield
    finally:
        _BOUND_CHECKPOINT.reset(token)


def persist_checkpoint_payload(payload: dict) -> None:
    """Save the checkpoint bound to *payload*, if this workflow owns it."""
    bound = _BOUND_CHECKPOINT.get()
    if bound is None:
        return
    cp, save = bound
    if cp.payload is not payload:
        return
    if save is None:
        checkpoint_save(cp)
    else:
        save(cp)


def _new_operation_id() -> str:
    """Return a stable identity for one checkpointed stitch operation."""
    return uuid.uuid4().hex


def ensure_operation_id(cp: CommitCheckpoint) -> str:
    """Assign and return ``cp.operation_id`` when the checkpoint lacks one."""
    if cp.operation_id:
        return cp.operation_id
    cp.operation_id = _new_operation_id()
    return cp.operation_id


def _get_checkpoint_path() -> str:
    """Return the on-disk path used for checkpoint persistence.

    Prefers ``$SASE_ARTIFACTS_DIR/commit_state.json`` when the env var is set,
    otherwise falls back to a per-session file under ``~/.sase/commit_state/``.
    """
    artifacts_dir = os.environ.get("SASE_ARTIFACTS_DIR")
    if artifacts_dir:
        path = os.path.join(artifacts_dir, _CHECKPOINT_FILENAME)
    else:
        session_id = os.environ.get("SASE_AGENT_TIMESTAMP") or str(os.getpid())
        path = str(sase_subdir("commit_state") / f"{session_id}.json")
    os.makedirs(os.path.dirname(path), exist_ok=True)
    return path


def checkpoint_save(cp: CommitCheckpoint, path: str | None = None) -> str | None:
    """Atomically persist *cp* to *path*; return the path written, or None on failure."""
    target = path or _get_checkpoint_path()
    # Serialize before touching the filesystem so encoding errors propagate
    # instead of reporting a missing save.
    text = json.dumps(dataclasses.asdict(cp))
    from pathlib import Path as _Path

    try:
        write_text_atomic(_Path(target), text, mkdir_parents=False, sync_parent=True)
    except OSError as exc:
        print_status(f"Failed to write commit checkpoint to {target}: {exc}", "warning")
        return None
    return target


def checkpoint_load(path: str | None = None) -> CommitCheckpoint | None:
    """Read a checkpoint from *path*; return None if missing, malformed, or unknown version."""
    target = path or _get_checkpoint_path()
    try:
        with open(target) as f:
            data = json.load(f)
    except (OSError, json.JSONDecodeError):
        return None
    version = data.get("version")
    if version != _CHECKPOINT_VERSION:
        print_status(
            f"Refusing to load commit checkpoint at {target}: "
            f"unknown version {version!r} (expected {_CHECKPOINT_VERSION})",
            "warning",
        )
        return None
    try:
        return CommitCheckpoint(**data)
    except TypeError:
        return None


def checkpoint_delete(path: str | None = None) -> None:
    """Best-effort removal of the checkpoint file at *path*."""
    target = path or _get_checkpoint_path()
    try:
        os.remove(target)
    except FileNotFoundError:
        pass
