"""Manifest and padding builders shared by the snapshot size-guard tests.

Names are public so the ``test_snapshot_size_guards_*`` modules can share them
without importing ``_``-prefixed names across files.
"""

from __future__ import annotations

from pathlib import Path

from sase.agents_sync.v2_io import owner_manifest_path, v2_json_bytes
from sase.agents_sync.v2_models import (
    V2OwnerHoodEntry,
    V2OwnerManifest,
    V2ProjectIdentity,
)
from sase.core.agent_identity_facade import AgentOwnerIdentity

OWNER = AgentOwnerIdentity("alice", "athena")
PROJECT = V2ProjectIdentity("proj", "Project")


def write_manifest(
    repo: Path,
    owner: AgentOwnerIdentity,
    entries: dict[str, V2OwnerHoodEntry],
) -> None:
    manifest = V2OwnerManifest(owner, PROJECT, tuple(sorted(entries.items())))
    path = repo / owner_manifest_path(owner)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(v2_json_bytes(manifest.to_json_dict()))


def pad_json_bytes(canonical: bytes, target_size: int) -> bytes:
    assert len(canonical) <= target_size
    assert canonical.endswith(b"\n")
    pad_len = target_size - len(canonical)
    return canonical[:-1] + (b" " * pad_len) + b"\n"
