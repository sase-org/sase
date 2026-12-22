"""Run, snapshot, and manifest builders shared by the publication-hood tests.

Names are public so the ``test_publication_hoods_*`` modules can share them
without importing ``_``-prefixed names across files.
"""

from __future__ import annotations

from pathlib import Path

from sase.agents_sync.v2_io import content_digest, owner_manifest_path, v2_json_bytes
from sase.agents_sync.v2_models import (
    V2HoodSnapshot,
    V2OwnerHoodEntry,
    V2OwnerManifest,
    V2ProjectIdentity,
    V2RunRecord,
)
from sase.core.agent_identity_facade import AgentOwnerIdentity

OWNER = AgentOwnerIdentity("alice", "athena")
PROJECT = V2ProjectIdentity("proj", "Project")


def run_record(source_id: str, local_name: str) -> V2RunRecord:
    return V2RunRecord(
        source_id,
        local_name,
        f"alice.athena.{local_name}",
        "completed",
    )


def snapshot_path(repo: Path, hood: str) -> Path:
    return (
        repo
        / "users"
        / OWNER.username
        / "machines"
        / OWNER.machine_name
        / "hoods"
        / hood
        / "snapshot.json"
    )


def write_snapshot_and_manifest(
    repo: Path,
    snapshots: dict[str, V2HoodSnapshot],
) -> dict[str, V2OwnerHoodEntry]:
    entries: dict[str, V2OwnerHoodEntry] = {}
    for hood, snapshot in snapshots.items():
        encoded = v2_json_bytes(snapshot.to_json_dict())
        path = snapshot_path(repo, hood)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(encoded)
        entries[hood] = V2OwnerHoodEntry(
            content_digest(encoded), None, len(snapshot.runs), 0
        )
    manifest = V2OwnerManifest(OWNER, PROJECT, tuple(sorted(entries.items())))
    manifest_path = repo / owner_manifest_path(OWNER)
    manifest_path.parent.mkdir(parents=True, exist_ok=True)
    manifest_path.write_bytes(v2_json_bytes(manifest.to_json_dict()))
    return entries
