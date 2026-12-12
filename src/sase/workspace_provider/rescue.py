"""Public API for durable workspace rescue."""

from sase.workspace_provider._rescue_git import (
    RESCUE_BUNDLE_NAME,
    preserve_local_commits,
    rescue_git_repo,
)
from sase.workspace_provider._rescue_git_commands import RESCUE_GIT_TIMEOUT_SECONDS
from sase.workspace_provider._rescue_git_worktree import (
    RESCUE_PATCH_MAX_BYTES,
    RESCUE_PATCH_NAME,
)
from sase.workspace_provider._rescue_in_place import (
    InPlacePreservation,
    preserve_before_in_place_move,
    settle_in_place_move,
)
from sase.workspace_provider._rescue_store import (
    RESCUE_ENTRY_RETENTION_DAYS,
    RESCUE_MANIFEST_NAME,
    RESCUE_NOTIFICATION_SENDER,
    RESCUE_QUARANTINE_DIRNAME,
    RESCUE_QUARANTINE_RETENTION_DAYS,
    RESCUE_SCHEMA_VERSION,
    RescueRecord,
    quarantine_directory,
    rescue_dedup_key,
)
from sase.workspace_provider.snapshot import (
    PreservationError,
    SnapshotRecord,
    restore_git_snapshot,
    snapshot_git_repo,
)

__all__ = [
    "InPlacePreservation",
    "PreservationError",
    "RESCUE_BUNDLE_NAME",
    "RESCUE_ENTRY_RETENTION_DAYS",
    "RESCUE_GIT_TIMEOUT_SECONDS",
    "RESCUE_MANIFEST_NAME",
    "RESCUE_NOTIFICATION_SENDER",
    "RESCUE_PATCH_MAX_BYTES",
    "RESCUE_PATCH_NAME",
    "RESCUE_QUARANTINE_DIRNAME",
    "RESCUE_QUARANTINE_RETENTION_DAYS",
    "RESCUE_SCHEMA_VERSION",
    "RescueRecord",
    "SnapshotRecord",
    "quarantine_directory",
    "preserve_before_in_place_move",
    "preserve_local_commits",
    "rescue_dedup_key",
    "rescue_git_repo",
    "restore_git_snapshot",
    "settle_in_place_move",
    "snapshot_git_repo",
]
