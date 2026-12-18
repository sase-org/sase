from __future__ import annotations

from pathlib import Path

from sase.agents_sync._publication_legacy_split import split_legacy_research_snapshot
from sase.agents_sync.inventory import InventoryRun, ProjectHoodInventory
from sase.agents_sync.models import ProjectTarget
from sase.agents_sync.publication import reconcile_agent_hoods
from sase.agents_sync.publication_hoods import publication_hood
from sase.agents_sync.publication_planning import plan_targeted_hoods
from sase.agents_sync.v2_io import content_digest, owner_manifest_path, v2_json_bytes
from sase.agents_sync.v2_models import (
    V2ContainerRecord,
    V2HoodSnapshot,
    V2OwnerHoodEntry,
    V2OwnerManifest,
    V2ProjectIdentity,
    V2RelationshipRecord,
    V2RelationshipTarget,
    V2RunRecord,
)
from sase.core.agent_identity_facade import AgentIdentitySnapshot, AgentOwnerIdentity
from tests.agents_sync.publication_fixtures import _run as _inventory_run, _target

OWNER = AgentOwnerIdentity("alice", "athena")
PROJECT = V2ProjectIdentity("proj", "Project")


def _run(source_id: str, local_name: str) -> V2RunRecord:
    return V2RunRecord(
        source_id,
        local_name,
        f"alice.athena.{local_name}",
        "completed",
    )


def _snapshot_path(repo: Path, hood: str) -> Path:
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


def _write_snapshot_and_manifest(
    repo: Path,
    snapshots: dict[str, V2HoodSnapshot],
) -> dict[str, V2OwnerHoodEntry]:
    entries: dict[str, V2OwnerHoodEntry] = {}
    for hood, snapshot in snapshots.items():
        encoded = v2_json_bytes(snapshot.to_json_dict())
        path = _snapshot_path(repo, hood)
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


def test_research_publication_hoods_are_disjoint_by_swarm() -> None:
    assert publication_hood("research") == "research"
    assert publication_hood("research.9o") == "research.9o"
    assert publication_hood("research.9o.final") == "research.9o"
    assert publication_hood("research.9o.final--code") == "research.9o"
    assert publication_hood("research.muse.worker") == "research.muse"
    assert publication_hood("research.reader--task") == "research.reader"
    assert publication_hood("research--maintenance") == "research"
    assert publication_hood("other.9o.final") == "other"


def test_reconcile_includes_requested_linked_hoods_with_local_runs(
    tmp_path: Path,
    monkeypatch,
) -> None:
    from sase.agents_sync import publication

    owner = OWNER
    target = ProjectTarget(
        "proj", "Project", tmp_path, (tmp_path,), tmp_path / "sidecar", "unused"
    )
    inventory = ProjectHoodInventory(
        owner,
        "proj",
        (
            InventoryRun(
                "one",
                "research.9o.agent",
                "alice.athena.research.9o.agent",
                "completed",
                None,
                None,
                None,
                (),
                (),
                None,
                None,
                None,
                None,
                (),
                "20261218000000",
            ),
            InventoryRun(
                "two",
                "research.muse.agent",
                "alice.athena.research.muse.agent",
                "completed",
                None,
                None,
                None,
                (),
                (),
                None,
                None,
                None,
                None,
                (),
                "20261218000001",
            ),
        ),
    )
    captured: dict[str, object] = {}

    def publish(_target, _repo, _inventory, hoods, _owner, **kwargs):
        captured["hoods"] = hoods
        captured["kwargs"] = kwargs
        return None

    monkeypatch.setattr(publication, "_publish_hoods", publish)
    reconcile_agent_hoods(
        target,
        tmp_path / "sidecar",
        identity=AgentIdentitySnapshot(OWNER),
        inventory=inventory,
        requested_hoods=("research.9o", "research.missing"),
    )

    assert captured["hoods"] == ("research.9o",)


def test_legacy_research_snapshot_splits_and_merges_existing_shards(
    tmp_path: Path,
) -> None:
    repo = tmp_path / "sidecar"
    repo.mkdir()
    alpha_current = _run("alpha-current", "research.alpha--code")
    alpha_prior = _run("alpha-prior", "research.alpha.old")
    beta = _run("beta", "research.beta.agent")
    legacy = V2HoodSnapshot(
        OWNER,
        PROJECT,
        "research",
        "alice.athena.research",
        ("alice.athena.research",),
        (alpha_current, beta),
        (
            V2ContainerRecord(
                "session",
                "alice.athena.research.alpha",
                ("alpha-current",),
            ),
        ),
        (
            V2RelationshipRecord(
                "parent",
                "alpha-current",
                V2RelationshipTarget("source_run_id", source_run_id="beta"),
                True,
            ),
        ),
    )
    alpha = V2HoodSnapshot(
        OWNER,
        PROJECT,
        "research.alpha",
        "alice.athena.research.alpha",
        ("alice.athena.research.alpha",),
        (alpha_prior,),
    )
    entries = _write_snapshot_and_manifest(
        repo, {"research": legacy, "research.alpha": alpha}
    )

    split = split_legacy_research_snapshot(
        repo,
        OWNER,
        PROJECT,
        entries,
        selected_hoods=frozenset({"research.alpha"}),
    )

    assert "research" not in split.entries
    assert set(split.snapshots) == {"research.alpha", "research.beta"}
    alpha_snapshot = split.snapshots["research.alpha"]
    assert {run.source_run_id for run in alpha_snapshot.runs} == {
        "alpha-current",
        "alpha-prior",
    }
    assert len(alpha_snapshot.containers) == 1
    relation = alpha_snapshot.relationships[0]
    assert relation.target.kind == "global_name"
    assert relation.target.global_name == "alice.athena.research.beta.agent"
    assert relation.target.owner == OWNER
    assert relation.required is False
    assert "research.beta" in split.entries
    assert len(split.deleted_paths) == 2
    assert split.affected_hoods == frozenset(
        {"research", "research.alpha", "research.beta"}
    )


def test_targeted_research_plan_migrates_root_and_keeps_unselected_shard(
    tmp_path: Path,
) -> None:
    target = _target(tmp_path)
    repo = target.sidecar_path
    repo.mkdir()
    alpha = _run("alpha", "research.alpha--code")
    beta = _run("beta", "research.beta.agent")
    legacy = V2HoodSnapshot(
        OWNER,
        PROJECT,
        "research",
        "alice.athena.research",
        ("alice.athena.research",),
        (alpha, beta),
    )
    entries = _write_snapshot_and_manifest(repo, {"research": legacy})
    inventory = ProjectHoodInventory(
        OWNER,
        "proj",
        (_inventory_run("research.alpha", "14"),),
    )

    payload, counts = plan_targeted_hoods(
        target, repo, inventory, ("research.alpha",), OWNER
    )

    alpha_path = "users/alice/machines/athena/hoods/research.alpha/snapshot.json"
    beta_path = "users/alice/machines/athena/hoods/research.beta/snapshot.json"
    root_path = "users/alice/machines/athena/hoods/research/snapshot.json"
    assert alpha_path in payload
    assert beta_path in payload
    assert root_path not in payload
    assert counts.legacy_migrated
    assert root_path in counts.deleted_paths
    assert (
        "users/alice/machines/athena/hoods/research/README.md" in counts.deleted_paths
    )
    assert (
        content_digest(v2_json_bytes(legacy.to_json_dict()))
        == entries["research"].digest
    )
