"""Shared builders for publication-replay recovery tests.

Split from ``tests.agents_sync.test_publication_replay_recovery``; the names here
are public so the sibling test modules can import them without touching a
``_``-prefixed symbol across files.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
import hashlib
import json
from pathlib import Path

import sase_core_rs

from sase.agents_sync.git import run_git
from sase.agents_sync.inventory import InventoryRun, ProjectHoodInventory
from sase.agents_sync.inventory_models import (
    InventoryLaneCommitHistory,
    InventoryRelationship,
)
from sase.agents_sync.models import CommitRecord, ProjectTarget
from sase.agents_sync.publication import publish_agent_hood
from sase.agents_sync.publication_replay_recovery import recover_stale_replay
from sase.agents_sync.publication_validation import snapshot_path
from sase.agents_sync.v2_io import (
    content_digest,
    owner_manifest_path,
    read_hood_snapshot,
    v2_json_bytes,
)
from sase.agents_sync.v2_models import (
    V2HoodSnapshot,
    V2OwnerHoodEntry,
    V2OwnerManifest,
    V2ProjectIdentity,
    V2RelationshipRecord,
    V2RelationshipTarget,
    V2RunRecord,
    is_session_container,
)
from sase.core.agent_identity_facade import AgentIdentitySnapshot, AgentOwnerIdentity
from sase.plan_chain import AGENT_SESSION_KEY

from tests.agents_sync.git_sync_fixtures import git, setup_repo, target

SHARED_CHAT = b"shared chat\n"
LOCAL_CHAT = b"LOCAL UNIQUE CHAT\n"
REMOTE_CHAT = b"REMOTE UNIQUE CHAT\n"
SESSION_CHAT = b"LOCAL SESSION CHAT\n"
STALE_BROWSING = "STALE LOCAL BROWSING\n"
PENDING_OBJECT = b"pending unique object\n"

RESEARCH_PROJECT = V2ProjectIdentity("proj", "Project")
RESEARCH_SESSION_COMMIT = CommitRecord(
    "d" * 40, "research.alpha session work", 1753099200
)
ALPHA_CHAT = b"alpha member chat\n"
BETA_CHAT = b"beta agent chat\n"
EXTRA_CHAT = None
EXTERNAL_WAIT = "alice.athena.zzz.external.agent"


@dataclass(frozen=True, slots=True)
class ReplayFixture:
    remote: Path
    sidecar: Path
    target: ProjectTarget
    owner: AgentOwnerIdentity
    backup: Path
    head: str
    object_relpath: str


def research_run(
    owner: AgentOwnerIdentity,
    source_id: str,
    local_name: str,
    *,
    chat: bytes | None,
    agent_session: str | None = None,
    clan: str | None = None,
    commit_work: bool = False,
    relationships: tuple[InventoryRelationship, ...] = (),
) -> InventoryRun:
    metadata: tuple[tuple[str, object], ...] = (("model", "gpt"),)
    if agent_session is not None:
        metadata += ((AGENT_SESSION_KEY, agent_session),)
    if clan is not None:
        metadata += (("agent_clan", clan),)
    return InventoryRun(
        source_id,
        local_name,
        f"{owner.username}.{owner.machine_name}.{local_name}",
        "completed",
        "2026-07-23T12:00:00+00:00",
        "2026-07-23T12:01:00+00:00",
        None,
        metadata,
        (CommitRecord("e" * 40, local_name, 1753099201),) if commit_work else (),
        f"prompt for {local_name}\n".encode(),
        chat,
        agent_session,
        clan,
        relationships,
        f"20260723120{source_id[-2:]}",
    )


def research_pair(owner: AgentOwnerIdentity) -> tuple[InventoryRun, ...]:
    return (
        research_run(
            owner,
            "run-alpha-1",
            "research.alpha--code",
            chat=ALPHA_CHAT,
            agent_session="research.alpha",
            clan="alpha-clan",
            relationships=(
                InventoryRelationship("parent", "run-beta-1", "source_run_id", True),
                InventoryRelationship("wait", EXTERNAL_WAIT, "global_name"),
            ),
        ),
        research_run(
            owner,
            "run-beta-1",
            "research.beta.agent",
            chat=BETA_CHAT,
            clan="beta-clan",
        ),
    )


def research_inventory(owner: AgentOwnerIdentity) -> ProjectHoodInventory:
    lane = InventoryLaneCommitHistory(
        "research.alpha", True, (RESEARCH_SESSION_COMMIT,)
    )
    return ProjectHoodInventory(
        owner, "proj", research_pair(owner), lane_commits=(lane,)
    )


def publish_research_pair(
    sync_target: ProjectTarget,
    repo: Path,
    owner: AgentOwnerIdentity,
    inventory: ProjectHoodInventory,
) -> None:
    identity = AgentIdentitySnapshot(owner)
    publish_agent_hood(
        sync_target,
        repo,
        "research.alpha--code",
        identity=identity,
        inventory=inventory,
    )
    publish_agent_hood(
        sync_target,
        repo,
        "research.beta.agent",
        identity=identity,
        inventory=inventory,
    )


def hood_snapshot(repo: Path, owner: AgentOwnerIdentity, hood: str) -> V2HoodSnapshot:
    return read_hood_snapshot(repo / snapshot_path(owner, hood))


def write_hood_snapshots(
    repo: Path,
    owner: AgentOwnerIdentity,
    snapshots: dict[str, V2HoodSnapshot],
) -> None:
    entries: dict[str, V2OwnerHoodEntry] = {}
    for hood, snapshot in snapshots.items():
        encoded = v2_json_bytes(snapshot.to_json_dict())
        path = repo / snapshot_path(owner, hood)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(encoded)
        entries[hood] = V2OwnerHoodEntry(
            content_digest(encoded),
            None,
            len(snapshot.runs),
            sum(is_session_container(item.kind) for item in snapshot.containers),
        )
    manifest = V2OwnerManifest(owner, RESEARCH_PROJECT, tuple(sorted(entries.items())))
    manifest_file = repo / owner_manifest_path(owner)
    manifest_file.parent.mkdir(parents=True, exist_ok=True)
    manifest_file.write_bytes(v2_json_bytes(manifest.to_json_dict()))


def clone_peer(tmp_path: Path, remote: Path, name: str) -> Path:
    peer = tmp_path / name
    git(tmp_path, "clone", str(remote), str(peer))
    git(peer, "config", "user.name", "Tests")
    git(peer, "config", "user.email", "tests@example.test")
    return peer


def move_run_between_shards(
    repo: Path, owner: AgentOwnerIdentity, source_id: str, hood: str
) -> None:
    """Move one run record into another shard snapshot, fixing the manifest."""
    snapshots: dict[str, V2HoodSnapshot] = {}
    moved = None
    moving_relationships: list[V2RelationshipRecord] = []
    for candidate in ("research.alpha", "research.beta"):
        snapshot = hood_snapshot(repo, owner, candidate)
        remaining = tuple(
            run for run in snapshot.runs if run.source_run_id != source_id
        )
        if len(remaining) != len(snapshot.runs):
            moved = next(run for run in snapshot.runs if run.source_run_id == source_id)
        remaining_ids = {run.source_run_id for run in remaining}
        staying = []
        for relationship in snapshot.relationships:
            if relationship.source_run_id == source_id:
                moving_relationships.append(relationship)
            else:
                staying.append(relationship)
        snapshots[candidate] = replace(
            snapshot,
            runs=remaining,
            relationships=tuple(staying),
            containers=tuple(
                container
                for container in snapshot.containers
                if set(container.member_source_run_ids) <= remaining_ids
            ),
        )
    assert moved is not None
    target_snap = snapshots[hood]
    snapshots[hood] = replace(
        target_snap,
        runs=tuple(
            sorted((*target_snap.runs, moved), key=lambda item: item.source_run_id)
        ),
        relationships=tuple(
            sorted(
                (*target_snap.relationships, *moving_relationships),
                key=lambda item: (
                    item.kind,
                    item.source_run_id,
                    item.target.kind,
                    item.target.source_run_id or item.target.global_name or "",
                ),
            )
        ),
    )
    write_hood_snapshots(repo, owner, snapshots)


def replace_snapshot_runs(
    snapshot: V2HoodSnapshot, runs: tuple[V2RunRecord, ...]
) -> V2HoodSnapshot:
    return replace(snapshot, runs=runs)


def reassemble_legacy_research_root(repo: Path, owner: AgentOwnerIdentity) -> None:
    """Fold the published research shards back into one legacy root snapshot."""
    alpha = hood_snapshot(repo, owner, "research.alpha")
    beta = hood_snapshot(repo, owner, "research.beta")
    relationships = []
    for snapshot in (alpha, beta):
        for relationship in snapshot.relationships:
            rel_target = relationship.target
            if (
                relationship.kind == "parent"
                and rel_target.kind == "global_name"
                and rel_target.global_name
                == f"{owner.username}.{owner.machine_name}.research.beta.agent"
            ):
                relationships.append(
                    replace(
                        relationship,
                        target=V2RelationshipTarget(
                            "source_run_id", source_run_id="run-beta-1"
                        ),
                        required=True,
                    )
                )
            else:
                relationships.append(relationship)
    runs = tuple(sorted((*alpha.runs, *beta.runs), key=lambda item: item.source_run_id))
    containers = tuple(
        sorted(
            (*alpha.containers, *beta.containers),
            key=lambda item: (item.kind, item.global_name),
        )
    )
    ancestors = tuple(sorted({*alpha.structural_ancestors, *beta.structural_ancestors}))
    legacy = V2HoodSnapshot(
        owner,
        RESEARCH_PROJECT,
        "research",
        f"{owner.username}.{owner.machine_name}.research",
        ancestors,
        runs,
        containers,
        tuple(relationships),
    )
    for hood in ("research.alpha", "research.beta"):
        (repo / snapshot_path(owner, hood)).unlink()
    write_hood_snapshots(repo, owner, {"research": legacy})


def snapshot_edge_targets(
    snapshot: V2HoodSnapshot,
) -> set[tuple[str, str | None]]:
    return {
        (
            relationship.kind,
            relationship.target.source_run_id or relationship.target.global_name,
        )
        for relationship in snapshot.relationships
    }


def make_run(
    owner: AgentOwnerIdentity,
    name: str,
    suffix: str,
    *,
    chat: bytes,
    agent_session: str | None = None,
) -> InventoryRun:
    metadata: tuple[tuple[str, object], ...] = (("model", "gpt"),)
    if agent_session is not None:
        metadata += ((AGENT_SESSION_KEY, agent_session),)
    return InventoryRun(
        f"run-{suffix}",
        name,
        f"{owner.username}.{owner.machine_name}.{name}",
        "completed",
        "2026-07-23T12:00:00+00:00",
        "2026-07-23T12:01:00+00:00",
        None,
        metadata,
        (),
        f"prompt for {name}\n".encode(),
        chat,
        agent_session,
        None,
        (),
        f"20260723120{suffix}",
    )


def publish_hood(
    sync_target: ProjectTarget,
    repo: Path,
    owner: AgentOwnerIdentity,
    runs: tuple[InventoryRun, ...],
) -> None:
    publish_agent_hood(
        sync_target,
        repo,
        "foo",
        identity=AgentIdentitySnapshot(owner),
        inventory=ProjectHoodInventory(owner, "proj", runs),
    )


def commit(repo: Path, message: str) -> str:
    git(repo, "add", "-A")
    git(repo, "commit", "-m", message)
    return git(repo, "rev-parse", "HEAD").stdout.strip()


def chat_path(repo: Path, owner: AgentOwnerIdentity, name: str) -> Path:
    return repo / "agents" / f"{owner.username}.{owner.machine_name}.{name}" / "chat.md"


def manifest_path(repo: Path, owner: AgentOwnerIdentity) -> Path:
    return (
        repo
        / "users"
        / owner.username
        / "machines"
        / owner.machine_name
        / "manifest.json"
    )


def readme_path(repo: Path, owner: AgentOwnerIdentity, name: str) -> Path:
    return (
        repo / "agents" / f"{owner.username}.{owner.machine_name}.{name}" / "README.md"
    )


def plant_pending_object(repo: Path) -> str:
    digest = hashlib.sha256(PENDING_OBJECT).hexdigest()
    relative = str(sase_core_rs.artifact_object_relpath(digest))
    path = repo / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(PENDING_OBJECT)
    return relative


def prepare_stale_replay(
    tmp_path: Path, *, shared_chat: bytes = SHARED_CHAT
) -> ReplayFixture:
    remote, _seed, sidecar = setup_repo(tmp_path)
    owner = AgentOwnerIdentity("alice", "athena")
    sync_target = target(tmp_path, remote, sidecar)
    shared = (make_run(owner, "foo", "01", chat=shared_chat),)
    publish_hood(sync_target, sidecar, owner, shared)
    commit(sidecar, "shared hood")
    git(sidecar, "push", "origin", "HEAD")

    peer = clone_peer(tmp_path, remote, "peer")
    peer_primary = tmp_path / "peer-primary"
    peer_primary.mkdir()
    peer_target = ProjectTarget(
        "proj",
        "Project",
        peer_primary,
        (peer_primary.resolve(),),
        peer,
        str(remote),
    )
    publish_hood(
        peer_target,
        peer,
        owner,
        (
            *shared,
            make_run(owner, "foo.remote", "remote", chat=REMOTE_CHAT),
        ),
    )
    commit(peer, "remote unique owner content")
    git(peer, "push", "origin", "HEAD")

    publish_hood(
        sync_target,
        sidecar,
        owner,
        (
            *shared,
            make_run(owner, "foo.local", "local", chat=LOCAL_CHAT),
            make_run(
                owner,
                "foo.bar--code",
                "sess",
                chat=SESSION_CHAT,
                agent_session="foo.bar",
            ),
        ),
    )
    readme_path(sidecar, owner, "foo").write_text(STALE_BROWSING, encoding="utf-8")
    manifest = json.loads(manifest_path(sidecar, owner).read_text(encoding="utf-8"))
    manifest["hoods"]["foo"]["files"] = [
        "agents/alice.athena.foo/README.md",
        "agents/alice.athena.foo.retired/README.md",
    ]
    manifest_path(sidecar, owner).write_text(json.dumps(manifest), encoding="utf-8")
    head = commit(sidecar, "unpublished unique local content")
    object_relpath = plant_pending_object(sidecar)
    git(sidecar, "fetch")
    return ReplayFixture(
        remote,
        sidecar,
        sync_target,
        owner,
        tmp_path / "backup",
        head,
        object_relpath,
    )


def recover_fixture(fixture: ReplayFixture, *, apply: bool) -> object:
    return recover_stale_replay(
        expected_head=fixture.head,
        backup_dir=fixture.backup,
        target=fixture.target,
        apply=apply,
        owner=fixture.owner,
        git_runner=run_git,
        lock_timeout_seconds=2.0,
    )
