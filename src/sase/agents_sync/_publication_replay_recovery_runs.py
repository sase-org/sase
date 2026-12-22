"""Rebuild inventory runs and lane histories from preserved owner snapshots."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from sase.agents_sync._publication_replay_recovery_support import (
    file_bytes,
    optional_text,
)
from sase.agents_sync._publication_replay_recovery_types import PRESERVED_DIR
from sase.agents_sync.inventory import InventoryRun
from sase.agents_sync.inventory_models import (
    InventoryLaneCommitHistory,
    InventoryRelationship,
)
from sase.agents_sync.io import AgentsSyncFormatError
from sase.agents_sync.publication_validation import snapshot_path
from sase.agents_sync.v2_io import read_hood_snapshot
from sase.agents_sync.v2_models import V2HoodSnapshot
from sase.core.agent_identity_facade import AgentOwnerIdentity
from sase.core.agent_publication_recovery import (
    REPLAY_HOOD_ACTION_MERGE,
    ReplayHoodMergeDecision,
    decide_replay_hood_merge,
)
from sase.plan_chain import AGENT_SESSION_KEY, agent_session_value


def runs_from_backup(
    backup_root: Path,
    owner: AgentOwnerIdentity,
    hoods: tuple[str, ...],
) -> tuple[InventoryRun, ...]:
    preserved = backup_root / PRESERVED_DIR
    runs: list[InventoryRun] = []
    for hood in hoods:
        relative = snapshot_path(owner, hood)
        snapshot_file = preserved / relative
        if not snapshot_file.is_file():
            continue
        snapshot = read_hood_snapshot(snapshot_file)
        merge: ReplayHoodMergeDecision = decide_replay_hood_merge(
            local_owner_username=owner.username,
            local_owner_machine=owner.machine_name,
            local_hood=hood,
            upstream_owner_username=snapshot.owner.username,
            upstream_owner_machine=snapshot.owner.machine_name,
            upstream_hood=snapshot.local_hood,
        )
        if merge.action != REPLAY_HOOD_ACTION_MERGE:
            raise AgentsSyncFormatError(merge.reason)
        runs.extend(runs_from_snapshot(snapshot, preserved))
    return tuple(runs)


def runs_from_snapshot(
    snapshot: V2HoodSnapshot, payload_root: Path
) -> tuple[InventoryRun, ...]:
    runs: list[InventoryRun] = []
    for run in snapshot.runs:
        files = dict(run.files)
        runs.append(
            InventoryRun(
                run.source_run_id,
                run.local_name,
                run.global_name,
                run.state,
                run.started_at,
                run.finished_at,
                run.dismissed_at,
                run.metadata,
                run.commits,
                _payload_bytes(payload_root, files, "prompt"),
                _payload_bytes(payload_root, files, "chat"),
                optional_text(agent_session_value(dict(run.metadata)))
                or optional_text(dict(run.metadata).get(AGENT_SESSION_KEY)),
                optional_text(dict(run.metadata).get("agent_clan")),
                _relationships_for(snapshot, run.source_run_id),
                run.started_at or run.source_run_id,
                _payload_bytes(payload_root, files, "embedded_workflows"),
                _payload_bytes(payload_root, files, "prompt_steps"),
                "replay-backup",
            )
        )
    return tuple(runs)


def lane_histories_from_backup(
    backup_root: Path,
    owner: AgentOwnerIdentity,
    hoods: tuple[str, ...],
) -> tuple[InventoryLaneCommitHistory, ...]:
    """Rebuild session lane histories from preserved snapshot containers."""

    prefix = f"{owner.username}.{owner.machine_name}."
    commits_by_lane: dict[str, dict[str, Any]] = {}
    for hood in hoods:
        snapshot_file = backup_root / PRESERVED_DIR / snapshot_path(owner, hood)
        if not snapshot_file.is_file():
            continue
        snapshot = read_hood_snapshot(snapshot_file)
        for container in snapshot.containers:
            if container.kind != "session" or not container.commits:
                continue
            if not container.global_name.startswith(prefix):
                continue
            lane = container.global_name[len(prefix) :]
            if not lane:
                continue
            commits = commits_by_lane.setdefault(lane, {})
            commits.update({commit.sha: commit for commit in container.commits})
    return tuple(
        InventoryLaneCommitHistory(
            lane,
            True,
            tuple(
                sorted(commits.values(), key=lambda item: (item.committed_at, item.sha))
            ),
        )
        for lane, commits in sorted(commits_by_lane.items())
    )


def _payload_bytes(root: Path, files: dict[str, Any], kind: str) -> bytes | None:
    reference = files.get(kind)
    if reference is None:
        return None
    return file_bytes(root / reference.path)


def _relationships_for(
    snapshot: V2HoodSnapshot, source_run_id: str
) -> tuple[InventoryRelationship, ...]:
    items: list[InventoryRelationship] = []
    for relationship in snapshot.relationships:
        if relationship.source_run_id != source_run_id:
            continue
        target = relationship.target
        items.append(
            InventoryRelationship(
                relationship.kind,
                target.global_name or target.source_run_id or "",
                target.kind,
                relationship.required,
                target_owner=target.owner,
            )
        )
    return tuple(items)
