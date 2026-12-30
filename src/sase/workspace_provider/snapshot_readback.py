"""Offline proof of a stopped writer's saved work across a whole workspace.

The caller owns the stop and the claim. Run this outside the ledger lock,
then revalidate custody before publishing the result. Nothing here releases a
workspace, changes a checkout, or contacts a remote.
"""

from __future__ import annotations

import hashlib
import os
import stat
from collections.abc import Mapping
from dataclasses import asdict, dataclass
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any

from sase.workspace_provider._rescue_store import RESCUE_SCHEMA_VERSION
from sase.workspace_provider._snapshot_capture_payload import prepare_snapshot_objects
from sase.workspace_provider._snapshot_capture_payload_objects import verify_pack
from sase.workspace_provider._snapshot_capture_source import (
    has_snapshot_work,
    read_snapshot_source,
)
from sase.workspace_provider._snapshot_inventory import snapshot_inventory
from sase.workspace_provider._snapshot_model import (
    DIR_OPERATION_MARKERS,
    FILE_OPERATION_MARKERS,
    SNAPSHOT_INDEX_STAGE_NAME,
    SNAPSHOT_PACK_NAME,
    PreservationError,
    SourceState,
)
from sase.workspace_provider._snapshot_restore import load_snapshot_manifest
from sase.workspace_provider.repo_snapshot import (
    RepoSnapshot,
    refresh_repo_snapshot,
)

_PayloadStamp = tuple[tuple[int, int, int, int], ...]


@dataclass(frozen=True, slots=True)
class _WorkspaceReadback:
    """Only successful readbacks are reusable, even on a partial failure."""

    snapshots: tuple[RepoSnapshot, ...] = ()
    clean_repos: tuple[str, ...] = ()
    errors: tuple[str, ...] = ()

    @property
    def work_saved(self) -> bool:
        return not self.errors and bool(self.snapshots or self.clean_repos)

    @property
    def reason(self) -> str | None:
        return "; ".join(self.errors) or None

    def as_save_result(self) -> dict[str, Any]:
        """The save_result field of the ledger's record_save event."""
        return {
            "state": "verified" if self.work_saved else "failed",
            "reason": self.reason,
            "snapshots": [snapshot.as_record() for snapshot in self.snapshots],
        }


def verify_workspace_snapshots(record: Mapping[str, Any]) -> _WorkspaceReadback:
    """Capture and verify a stopped turn using its hijack record.

    Includes both the launch and current turn directories. Persist the
    returned ``as_save_result()`` even on failure so a retry can recheck
    good packs. A matching token only saves re-capture.
    """
    number = record.get("workspace_num")
    directory = record.get("workspace_dir")
    if (
        not isinstance(number, int)
        or isinstance(number, bool)
        or number < 1
        or not isinstance(directory, str)
        or not Path(directory).is_absolute()
    ):
        return _WorkspaceReadback(errors=("missing workspace identity",))

    try:
        workspace = Path(directory).resolve(strict=True)
        inventory = snapshot_inventory(workspace, record)
    except Exception as exc:
        return _WorkspaceReadback(errors=(f"cannot inventory {directory}: {exc}",))
    errors = list(inventory.errors)
    sources: dict[Path, SourceState | None] = {}
    checked: dict[Path, tuple[RepoSnapshot, _PayloadStamp] | None] = {}
    # Bracket the entire save. A clean primary can change while we read a
    # sibling's pack, or a later sibling can move before its capture starts.
    for root in inventory.roots:
        try:
            sources[root] = read_snapshot_source(root)
        except Exception as exc:
            errors.append(f"{root}: cannot read source: {exc}")
    for root, state in sources.items():
        try:
            if state is None or not has_snapshot_work(root, state):
                checked[root] = None
                continue
            saved = _capture_or_reuse(
                root, state, inventory.recorded.get(root), workspace, number
            )
            checked[root] = saved, _readback(root, state, saved, workspace, number)
        except Exception as exc:
            errors.append(f"{root}: snapshot verification failed: {exc}")
    snapshots: list[RepoSnapshot] = []
    clean: list[str] = []
    for root, proof in checked.items():
        try:
            if read_snapshot_source(root) != sources[root]:
                raise PreservationError("source checkout changed during verification")
            if proof is None:
                clean.append(str(root))
                continue
            saved, stamp = proof
            if _payload_stamp(saved) != stamp:
                raise PreservationError("snapshot files changed during verification")
            snapshots.append(saved)
        except Exception as exc:
            errors.append(f"{root}: cannot confirm save: {exc}")
    try:
        after = snapshot_inventory(Path(directory), record)
        errors.extend(after.errors)
        if (
            after.roots != inventory.roots
            or Path(directory).resolve(strict=True) != workspace
        ):
            errors.append("workspace repository inventory changed during verification")
    except Exception as exc:
        errors.append(f"cannot recheck workspace inventory: {exc}")
    return _WorkspaceReadback(
        tuple(snapshots), tuple(clean), tuple(dict.fromkeys(errors))
    )


def saves_checkout(saved: RepoSnapshot, workspace: str | Path, number: int) -> bool:
    """Return whether *saved* still holds everything unsaved in its repository.

    A matching fingerprint cannot detect a damaged pack, so this reads the files
    of the snapshot back and compares them with the checkout.
    """
    root = Path(saved.repo)
    try:
        state = read_snapshot_source(root)
        if state is None or not saved.matches_source(asdict(state.fingerprint)):
            return False
        _readback(root, state, saved, Path(workspace), number)
        return read_snapshot_source(root) == state
    except Exception:  # noqa: BLE001 - whatever is wrong, capture it again.
        return False


def _capture_or_reuse(
    root: Path,
    state: SourceState,
    recorded: RepoSnapshot | None,
    workspace: Path,
    number: int,
) -> RepoSnapshot:
    fingerprint = asdict(state.fingerprint)
    if recorded and recorded.manifest and recorded.matches_source(fingerprint):
        # Never silently replace a missing or corrupt payload on a cache hit.
        return recorded
    # Legacy evidence without a locator cannot be read back. Capture afresh
    # for it and for a checkout edited since the previous save.
    saved = refresh_repo_snapshot(
        str(root),
        None,
        workspace_dir=str(workspace),
        workspace_num=number,
        label="reboot",
        reason="verify paused workspace",
        notify=False,
        fingerprint_fn=lambda _: fingerprint,
    )
    if saved is None:
        raise PreservationError("dirty checkout became clean during capture")
    return saved


def _payload_stamp(saved: RepoSnapshot) -> _PayloadStamp:
    """Catch replacement or damage while checking the rest of the workspace."""
    if not saved.manifest or not saved.reference:
        raise PreservationError("missing snapshot manifest locator or identity")
    path = Path(saved.manifest)
    if not path.is_absolute():
        raise PreservationError("expected an absolute snapshot manifest path")
    stamps = []
    for file in (
        path,
        path.with_name(SNAPSHOT_INDEX_STAGE_NAME),
        path.with_name(SNAPSHOT_PACK_NAME),
    ):
        info = file.lstat()
        if not stat.S_ISREG(info.st_mode):
            raise PreservationError(f"invalid snapshot file: {file}")
        stamps.append((info.st_dev, info.st_ino, info.st_size, info.st_ctime_ns))
    return tuple(stamps)


def _readback(
    root: Path,
    state: SourceState,
    saved: RepoSnapshot,
    workspace: Path,
    number: int,
) -> _PayloadStamp:
    stamp = _payload_stamp(saved)
    assert saved.manifest is not None
    path = Path(saved.manifest)
    manifest = load_snapshot_manifest(path)
    stage = path.parent / SNAPSHOT_INDEX_STAGE_NAME
    if stage.read_bytes() != state.ls_files_z:
        raise PreservationError("index-stage payload does not match the checkout")
    markers = _check_operations(state.git_dir, path.parent / "operation")
    files = [SNAPSHOT_PACK_NAME, SNAPSHOT_INDEX_STAGE_NAME]
    if markers:
        files.append("operation")
    expected = {
        "schema_version": RESCUE_SCHEMA_VERSION,
        "snapshot_id": saved.reference,
        "workspace_dir": str(workspace),
        "workspace_num": number,
        "repo_root": str(root),
        "branch": state.branch,
        "head": state.head,
        "base_tree": state.base_tree,
        "source_fingerprint": asdict(state.fingerprint),
        "unmerged": any(entry.stage != 0 for entry in state.entries),
        "operation_markers": markers,
        "files": sorted(files),
        "payloads": {
            "pack": SNAPSHOT_PACK_NAME,
            "index_stage": SNAPSHOT_INDEX_STAGE_NAME,
        },
    }
    # Rebuild from the source with a private index and object directory.
    # Only this calculation may borrow from the local checkout. In particular,
    # no alternate can fill a hole in the published pack during verification.
    with TemporaryDirectory(prefix="sase-readback-") as scratch:
        objects = prepare_snapshot_objects(root, state, Path(scratch))
        expected.update(
            base=objects.base,
            index_tree=objects.index_tree,
            worktree_tree=objects.worktree_tree,
        )
        for key, value in expected.items():
            if key not in manifest or manifest[key] != value:
                raise PreservationError(
                    f"snapshot manifest {key} does not match the checkout"
                )
        verify_pack(path.parent / SNAPSHOT_PACK_NAME, required_shas=objects.shas)
    return stamp


def _check_operations(git_dir: Path, operation: Path) -> list[str]:
    """Compare merge, rebase and other operation payloads byte for byte."""
    names: list[str] = []
    for name in (*DIR_OPERATION_MARKERS, *FILE_OPERATION_MARKERS):
        source = git_dir / name
        try:
            source.lstat()
        except FileNotFoundError:
            continue
        names.append(name)
        if _marker_contents(source) != _marker_contents(operation / name):
            raise PreservationError(
                f"snapshot operation {name} differs from the source"
            )
    if operation.is_symlink() or (
        operation.exists() and {path.name for path in operation.iterdir()} != set(names)
    ):
        raise PreservationError("unexpected snapshot operation payload")
    return sorted(names)


def _marker_contents(path: Path) -> object:
    mode = path.lstat().st_mode
    if stat.S_ISLNK(mode):
        return ("link", os.readlink(path))
    if stat.S_ISDIR(mode):
        return {p.name: _marker_contents(p) for p in path.iterdir()}
    if stat.S_ISREG(mode):
        with path.open("rb") as stream:
            return hashlib.file_digest(stream, "sha256").digest()
    raise PreservationError(f"unknown operation file type: {path}")
