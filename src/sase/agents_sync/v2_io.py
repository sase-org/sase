"""Public v2 sidecar I/O API and transactional payload writes."""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
import errno
import hashlib
from pathlib import Path, PurePosixPath
import shutil
import tempfile

from sase.agents_sync.io import (
    AgentsSyncFormatError,
    atomic_write_bytes,
    canonical_json_bytes,
)
from sase.agents_sync.v2_manifest_io import (
    check_manifest_write_size as check_manifest_write_size,
    decode_owner_manifest as _owner_manifest_from_json,
    owner_hood_directory_names as owner_hood_directory_names,
    owner_manifest_from_bytes as owner_manifest_from_bytes,
    owner_manifest_path as owner_manifest_path,
    read_all_owner_manifests as read_all_owner_manifests,
    read_all_owner_manifests_lenient as read_all_owner_manifests_lenient,
    read_owner_manifest as read_owner_manifest,
)
from sase.agents_sync.v2_models import V2FileReference, V2_SCHEMA_VERSION
from sase.agents_sync.v2_snapshot_io import (
    check_snapshot_write_size as check_snapshot_write_size,
    decode_hood_snapshot as _hood_snapshot_from_json,
    decode_hood_snapshot_bytes as decode_hood_snapshot_bytes,
    read_hood_snapshot as read_hood_snapshot,
    read_hood_snapshot_bytes as read_hood_snapshot_bytes,
    validate_snapshot as validate_snapshot,
)
from sase.agents_sync.v2_validation import (
    MAX_CONTAINERS as MAX_CONTAINERS,
    MAX_FILES as MAX_FILES,
    MAX_JSON_BYTES as MAX_JSON_BYTES,
    MAX_MANIFEST_HOODS as MAX_MANIFEST_HOODS,
    MAX_MANIFEST_JSON_BYTES as MAX_MANIFEST_JSON_BYTES,
    MAX_OUTPUT_VARIABLE_DEPTH as MAX_OUTPUT_VARIABLE_DEPTH,
    MAX_OUTPUT_VARIABLE_ENCODED_BYTES as MAX_OUTPUT_VARIABLE_ENCODED_BYTES,
    MAX_OUTPUT_VARIABLE_NODES as MAX_OUTPUT_VARIABLE_NODES,
    MAX_OUTPUT_VARIABLES as MAX_OUTPUT_VARIABLES,
    MAX_OUTPUT_VARIABLE_VALUE_BYTES as MAX_OUTPUT_VARIABLE_VALUE_BYTES,
    MAX_PAYLOAD_BYTES as MAX_PAYLOAD_BYTES,
    MAX_RELATIONSHIPS as MAX_RELATIONSHIPS,
    MAX_RUNS as MAX_RUNS,
    MAX_SNAPSHOT_READ_BYTES as MAX_SNAPSHOT_READ_BYTES,
    MAX_TEXT_BYTES as MAX_TEXT_BYTES,
    V2_METADATA_FIELDS as V2_METADATA_FIELDS,
    is_valid_output_variable_key as is_valid_output_variable_key,
    validate_component as validate_component,
    validate_output_variables as validate_output_variables,
    validate_relative_path as validate_relative_path,
)
from sase.core.agent_publication_batches import (
    AgentPublicationPathRecord,
    plan_agent_publication_batches,
)


@dataclass(frozen=True)
class _PayloadWrite:
    relative: str
    destination: Path
    content: bytes


@dataclass(frozen=True)
class _PayloadDeletion:
    relative: str
    destination: Path


def v2_json_bytes(value: object) -> bytes:
    """Return the persisted canonical JSON representation."""

    return canonical_json_bytes(value) + b"\n"


def content_digest(payload: bytes) -> str:
    return hashlib.sha256(payload).hexdigest()


def file_reference(path: str, payload: bytes) -> V2FileReference:
    validate_relative_path(path)
    return V2FileReference(path, content_digest(payload), len(payload))


def v2_schema_document() -> dict[str, object]:
    from sase.core.agent_identity_facade import AGENT_RELATIONSHIP_SCHEMA_VERSION

    return {
        "schema_version": V2_SCHEMA_VERSION,
        "format": "sase-agents-sidecar",
        "authority": "owner-sharded",
        "relationship_schema_version": AGENT_RELATIONSHIP_SCHEMA_VERSION,
    }


def apply_payload_atomic(
    repo_root: Path,
    payload: Mapping[str, bytes],
    *,
    deletions: Iterable[str] = (),
) -> bool:
    """Apply a complete prebuilt payload, restoring prior bytes on failure."""

    deletion_inputs = tuple(deletions)
    ordered = sorted(payload.items())
    if sum(len(value) for _path, value in ordered) > MAX_PAYLOAD_BYTES:
        raise AgentsSyncFormatError("publication payload exceeds the byte limit")
    resolved = _resolve_payload(repo_root, ordered)
    resolved_deletions = _resolve_deletions(repo_root, deletion_inputs, resolved)
    changed = _changed_payload(resolved)
    if not changed and not resolved_deletions:
        return False
    batches: tuple[tuple[str, ...], ...] = (
        (tuple(item.relative for item in changed),) if changed else ()
    )
    return _apply_changed_payload(
        repo_root,
        changed,
        batches,
        resolved_deletions,
    )


def apply_payload_batched_atomic(
    repo_root: Path,
    payload: Mapping[str, bytes],
    *,
    batch_budget_bytes: int = MAX_PAYLOAD_BYTES,
    deletions: Iterable[str] = (),
) -> bool:
    """Apply a full reconciliation payload in byte-bounded write batches."""

    deletion_inputs = tuple(deletions)
    resolved = _resolve_payload(repo_root, sorted(payload.items()))
    resolved_deletions = _resolve_deletions(repo_root, deletion_inputs, resolved)
    changed = _changed_payload(resolved)
    if not changed and not resolved_deletions:
        return False
    if changed:
        plan = plan_agent_publication_batches(
            (
                AgentPublicationPathRecord(item.relative, len(item.content))
                for item in changed
            ),
            budget_bytes=batch_budget_bytes,
        )
        batches = tuple(batch.paths for batch in plan.batches)
        if tuple(path for batch in batches for path in batch) != tuple(
            item.relative for item in changed
        ):
            raise RuntimeError(
                "sase_core_rs returned an invalid agent publication batch plan"
            )
    else:
        batches = ()
    return _apply_changed_payload(
        repo_root,
        changed,
        batches,
        resolved_deletions,
    )


def _resolve_payload(
    repo_root: Path, ordered: list[tuple[str, bytes]]
) -> list[_PayloadWrite]:
    root = repo_root.resolve(strict=False)
    resolved: list[_PayloadWrite] = []
    for relative, content in ordered:
        validate_relative_path(relative)
        destination = repo_root / relative
        if not destination.resolve(strict=False).is_relative_to(root):
            raise AgentsSyncFormatError(f"publication escapes repository: {relative!r}")
        resolved.append(_PayloadWrite(relative, destination, bytes(content)))
    return resolved


def _resolve_deletions(
    repo_root: Path,
    deletions: tuple[str, ...],
    resolved_writes: list[_PayloadWrite],
) -> list[_PayloadDeletion]:
    if not deletions:
        return []
    root = repo_root.resolve(strict=False)
    write_relatives = {item.relative for item in resolved_writes}
    write_destinations = {
        item.destination.resolve(strict=False) for item in resolved_writes
    }
    existing: dict[str, Path] = {}
    seen_resolved: dict[Path, str] = {}
    for relative in deletions:
        validate_relative_path(relative)
        posix = PurePosixPath(relative)
        parts = posix.parts
        is_hood_deletion = (
            posix.as_posix() == relative
            and len(parts) == 7
            and parts[0] == "users"
            and parts[2] == "machines"
            and parts[4] == "hoods"
            and parts[6] in {"snapshot.json", "README.md"}
        )
        is_promoted_root_deletion = (
            posix.as_posix() == relative
            and len(parts) >= 3
            and parts[0] == "agents"
            and parts[-1] != "README.md"
        )
        if not (is_hood_deletion or is_promoted_root_deletion):
            raise AgentsSyncFormatError(
                f"unsafe or unsupported deletion path: {relative!r}"
            )
        destination = repo_root / relative
        cursor = repo_root
        for part in parts[:-1]:
            cursor = cursor / part
            if cursor.is_symlink():
                raise AgentsSyncFormatError(
                    f"unsafe deletion symlink in path: {relative!r}"
                )
            if cursor.exists() and not cursor.is_dir():
                raise AgentsSyncFormatError(
                    f"deletion parent is not a directory: {relative!r}"
                )
        if destination.is_symlink():
            raise AgentsSyncFormatError(f"unsafe deletion symlink: {relative!r}")
        resolved_dest = destination.resolve(strict=False)
        if not resolved_dest.is_relative_to(root):
            raise AgentsSyncFormatError(f"deletion escapes repository: {relative!r}")
        if relative in write_relatives or resolved_dest in write_destinations:
            raise AgentsSyncFormatError(
                f"deletion overlaps write destination: {relative!r}"
            )
        prior = seen_resolved.get(resolved_dest)
        if prior is not None and prior != relative:
            raise AgentsSyncFormatError(
                f"deletion aliases another deletion path: {relative!r}"
            )
        seen_resolved[resolved_dest] = relative
        if destination.exists():
            if not destination.is_file():
                raise AgentsSyncFormatError(
                    f"deletion destination is not a file: {relative!r}"
                )
            existing[relative] = destination
    return [
        _PayloadDeletion(relative, destination)
        for relative, destination in sorted(existing.items())
    ]


def _changed_payload(resolved: list[_PayloadWrite]) -> list[_PayloadWrite]:
    changed = [item for item in resolved if _payload_destination_changed(item)]
    return changed


def _payload_destination_changed(item: _PayloadWrite) -> bool:
    if item.destination.exists() and not item.destination.is_file():
        raise AgentsSyncFormatError(
            f"publication destination is not a file: {item.relative!r}"
        )
    return (
        not item.destination.is_file() or item.destination.read_bytes() != item.content
    )


def _apply_changed_payload(
    repo_root: Path,
    changed: list[_PayloadWrite],
    batches: tuple[tuple[str, ...], ...],
    deletions: Sequence[_PayloadDeletion] = (),
) -> bool:
    stage: Path | None = None
    backup_root: Path | None = None
    changed_by_relative = {item.relative: item for item in changed}
    backups: dict[str, Path | None] = {}
    unlinked_deletions: list[_PayloadDeletion] = []
    attempted_writes: list[_PayloadWrite] = []
    try:
        stage = Path(tempfile.mkdtemp(prefix=".sase-v2-stage-", dir=repo_root))
        backup_root = Path(tempfile.mkdtemp(prefix=".sase-v2-backup-", dir=repo_root))
        _stage_changed_payload(stage, changed)
        backups = _backup_changed_payload(backup_root, changed, deletions)
        for deletion in deletions:
            # Record the attempt first. unlink() can remove the file and then
            # raise (for example, when a drain deadline interrupts it), so
            # recording only after return leaves no rollback path.
            unlinked_deletions.append(deletion)
            deletion.destination.unlink()
        for batch in batches:
            for relative in batch:
                item = changed_by_relative[relative]
                attempted_writes.append(item)
                atomic_write_bytes(
                    item.destination, (stage / item.relative).read_bytes()
                )
        _prune_empty_hood_dirs(unlinked_deletions)
    except BaseException as error:
        rollback_errors = (
            _rollback_changed_payload(attempted_writes, backups, unlinked_deletions)
            if unlinked_deletions or attempted_writes
            else ()
        )
        cleanup_errors = _cleanup_transaction_dirs(
            tuple(path for path in (stage, backup_root) if path is not None)
        )
        if rollback_errors or cleanup_errors:
            details = "; ".join((*rollback_errors, *cleanup_errors))
            raise RuntimeError(
                f"publication apply failed and cleanup was incomplete: {details}"
            ) from error
        raise
    cleanup_errors = _cleanup_transaction_dirs(
        tuple(path for path in (stage, backup_root) if path is not None)
    )
    if cleanup_errors:
        raise RuntimeError(
            "publication apply succeeded but cleanup was incomplete: "
            + "; ".join(cleanup_errors)
        )
    return True


def _prune_empty_hood_dirs(deletions: Sequence[_PayloadDeletion]) -> None:
    for hood_dir in sorted({item.destination.parent for item in deletions}):
        if hood_dir.is_symlink() or not hood_dir.is_dir():
            continue
        try:
            hood_dir.rmdir()
        except OSError as exc:
            if exc.errno not in {errno.ENOENT, errno.ENOTEMPTY, errno.EEXIST}:
                raise


def _stage_changed_payload(stage: Path, changed: list[_PayloadWrite]) -> None:
    for item in changed:
        staged = stage / item.relative
        staged.parent.mkdir(parents=True, exist_ok=True)
        staged.write_bytes(item.content)


def _backup_changed_payload(
    backup_root: Path,
    changed: list[_PayloadWrite],
    deletions: Sequence[_PayloadDeletion] = (),
) -> dict[str, Path | None]:
    backups: dict[str, Path | None] = {}
    for item in changed:
        if item.destination.is_file():
            backup = backup_root / item.relative
            backup.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(item.destination, backup)
            backups[item.relative] = backup
        else:
            backups[item.relative] = None
    for deletion in deletions:
        backup = backup_root / deletion.relative
        backup.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(deletion.destination, backup)
        backups[deletion.relative] = backup
    return backups


def _rollback_changed_payload(
    changed: Sequence[_PayloadWrite],
    backups: dict[str, Path | None],
    deletions: Sequence[_PayloadDeletion] = (),
) -> tuple[str, ...]:
    errors: list[str] = []
    for item in reversed(changed):
        try:
            original = backups.get(item.relative)
            if original is None:
                try:
                    item.destination.unlink()
                except FileNotFoundError:
                    pass
            else:
                atomic_write_bytes(item.destination, original.read_bytes())
        except Exception as exc:  # pragma: no cover - defensive diagnostic path
            errors.append(f"rollback failed for {item.relative!r}: {exc}")
    for deletion in reversed(deletions):
        try:
            original = backups.get(deletion.relative)
            if original is None:  # pragma: no cover - defensive diagnostic path
                errors.append(
                    f"rollback failed for {deletion.relative!r}: missing backup"
                )
                continue
            atomic_write_bytes(deletion.destination, original.read_bytes())
        except Exception as exc:  # pragma: no cover - defensive diagnostic path
            errors.append(f"rollback failed for {deletion.relative!r}: {exc}")
    return tuple(errors)


def _cleanup_transaction_dirs(paths: tuple[Path, ...]) -> tuple[str, ...]:
    errors: list[str] = []
    for path in paths:
        try:
            shutil.rmtree(path)
        except FileNotFoundError:
            pass
        except Exception as exc:  # pragma: no cover - filesystem-specific
            errors.append(f"temporary directory {path} could not be removed: {exc}")
    return tuple(errors)


__all__ = [
    "MAX_JSON_BYTES",
    "MAX_MANIFEST_HOODS",
    "MAX_MANIFEST_JSON_BYTES",
    "MAX_OUTPUT_VARIABLE_DEPTH",
    "MAX_OUTPUT_VARIABLE_ENCODED_BYTES",
    "MAX_OUTPUT_VARIABLE_NODES",
    "MAX_OUTPUT_VARIABLES",
    "MAX_OUTPUT_VARIABLE_VALUE_BYTES",
    "MAX_SNAPSHOT_READ_BYTES",
    "MAX_TEXT_BYTES",
    "V2_METADATA_FIELDS",
    "apply_payload_atomic",
    "apply_payload_batched_atomic",
    "check_manifest_write_size",
    "check_snapshot_write_size",
    "content_digest",
    "decode_hood_snapshot_bytes",
    "file_reference",
    "owner_hood_directory_names",
    "owner_manifest_path",
    "owner_manifest_from_bytes",
    "read_all_owner_manifests",
    "read_all_owner_manifests_lenient",
    "read_hood_snapshot",
    "read_hood_snapshot_bytes",
    "read_owner_manifest",
    "is_valid_output_variable_key",
    "v2_json_bytes",
    "v2_schema_document",
    "validate_component",
    "validate_output_variables",
    "validate_relative_path",
    "validate_snapshot",
]
