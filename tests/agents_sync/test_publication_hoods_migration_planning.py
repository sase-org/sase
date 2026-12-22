"""Planner tests for migrating or refusing an on-disk legacy research root."""

from __future__ import annotations

from pathlib import Path

import pytest

from sase.agents_sync.inventory import ProjectHoodInventory
from sase.agents_sync.io import AgentsSyncRepositoryFormatError
from sase.agents_sync.publication import reconcile_agent_hoods
from sase.agents_sync.publication_planning import plan_hoods, plan_targeted_hoods
from sase.agents_sync.v2_io import (
    content_digest,
    decode_hood_snapshot_bytes,
    owner_manifest_path,
    v2_json_bytes,
)
from sase.agents_sync.v2_models import V2HoodSnapshot, V2OwnerManifest
from sase.core.agent_identity_facade import AgentIdentitySnapshot
from tests.agents_sync._publication_hoods_helpers import (
    OWNER,
    PROJECT,
    run_record,
    write_snapshot_and_manifest,
)
from tests.agents_sync.publication_fixtures import _run as _inventory_run, _target


def test_targeted_research_plan_migrates_root_and_keeps_unselected_shard(
    tmp_path: Path,
) -> None:
    target = _target(tmp_path)
    repo = target.sidecar_path
    repo.mkdir()
    alpha = run_record("alpha", "research.alpha--code")
    beta = run_record("beta", "research.beta.agent")
    legacy = V2HoodSnapshot(
        OWNER,
        PROJECT,
        "research",
        "alice.athena.research",
        ("alice.athena.research",),
        (alpha, beta),
    )
    entries = write_snapshot_and_manifest(repo, {"research": legacy})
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


@pytest.mark.parametrize("targeted", [False, True])
def test_research_root_omitted_from_valid_manifest_is_refused_before_publish(
    tmp_path: Path,
    targeted: bool,
) -> None:
    target = _target(tmp_path)
    repo = target.sidecar_path
    repo.mkdir()
    legacy = V2HoodSnapshot(
        OWNER,
        PROJECT,
        "research",
        "alice.athena.research",
        ("alice.athena.research",),
        (run_record("legacy", "research.alpha--code"),),
    )
    write_snapshot_and_manifest(repo, {"research": legacy})
    empty = V2OwnerManifest(OWNER, PROJECT, ())
    (repo / owner_manifest_path(OWNER)).write_bytes(v2_json_bytes(empty.to_json_dict()))
    inventory = ProjectHoodInventory(
        OWNER,
        "proj",
        (_inventory_run("research.alpha--code", "21"),),
    )

    with pytest.raises(
        AgentsSyncRepositoryFormatError,
        match="legacy research root.*repair-manifest",
    ):
        if targeted:
            plan_targeted_hoods(target, repo, inventory, ("research.alpha",), OWNER)
        else:
            plan_hoods(target, repo, inventory, ("research.alpha",), OWNER)


def test_unrelated_omitted_snapshot_remains_diagnostic_only(tmp_path: Path) -> None:
    target = _target(tmp_path)
    repo = target.sidecar_path
    repo.mkdir()
    inventory = ProjectHoodInventory(
        OWNER,
        "proj",
        (_inventory_run("foo.worker", "22"),),
    )
    # Seed a valid manifest for the selected hood, then leave an unrelated
    # on-disk snapshot out of that manifest.
    reconcile_agent_hoods(
        target, repo, identity=AgentIdentitySnapshot(OWNER), inventory=inventory
    )
    orphan = repo / "users/alice/machines/athena/hoods/unselected/snapshot.json"
    orphan.parent.mkdir(parents=True)
    orphan.write_bytes(b"orphan remains diagnostic-only")

    _payload, counts = plan_targeted_hoods(target, repo, inventory, ("foo",), OWNER)

    assert any("omits 1 on-disk hood" in note for note in counts.diagnostics)


@pytest.mark.parametrize("unsafe_alias", [False, True])
def test_omitted_split_destination_is_refused_with_repair_hint(
    tmp_path: Path,
    unsafe_alias: bool,
) -> None:
    target = _target(tmp_path)
    repo = target.sidecar_path
    repo.mkdir()
    legacy = V2HoodSnapshot(
        OWNER,
        PROJECT,
        "research",
        "alice.athena.research",
        ("alice.athena.research",),
        (run_record("legacy", "research.alpha--code"),),
    )
    write_snapshot_and_manifest(repo, {"research": legacy})
    destination = repo / "users/alice/machines/athena/hoods/research.alpha"
    if unsafe_alias:
        outside = tmp_path / "outside"
        outside.mkdir()
        destination.symlink_to(outside, target_is_directory=True)
    else:
        (destination / "snapshot.json").parent.mkdir(parents=True)
        (destination / "snapshot.json").write_bytes(b"untracked authority")

    with pytest.raises(
        AgentsSyncRepositoryFormatError,
        match="research.alpha.*repair-manifest",
    ):
        plan_targeted_hoods(
            target,
            repo,
            ProjectHoodInventory(OWNER, "proj", ()),
            ("research.alpha",),
            OWNER,
        )


def test_selected_bare_research_run_survives_root_migration(tmp_path: Path) -> None:
    target = _target(tmp_path)
    repo = target.sidecar_path
    repo.mkdir()
    legacy = V2HoodSnapshot(
        OWNER,
        PROJECT,
        "research",
        "alice.athena.research",
        ("alice.athena.research",),
        (run_record("legacy", "research.alpha--code"),),
    )
    write_snapshot_and_manifest(repo, {"research": legacy})
    inventory = ProjectHoodInventory(
        OWNER,
        "proj",
        (_inventory_run("research--maintenance", "23"),),
    )

    payload, counts = plan_targeted_hoods(target, repo, inventory, ("research",), OWNER)

    root_path = "users/alice/machines/athena/hoods/research/snapshot.json"
    root = decode_hood_snapshot_bytes(payload[root_path])
    assert [run.local_name for run in root.runs] == ["research--maintenance"]
    assert root_path not in counts.deleted_paths


def test_research_migration_rejects_ownership_collision_with_retained_history(
    tmp_path: Path,
) -> None:
    target = _target(tmp_path)
    repo = target.sidecar_path
    repo.mkdir()
    legacy = V2HoodSnapshot(
        OWNER,
        PROJECT,
        "research",
        "alice.athena.research",
        ("alice.athena.research",),
        (run_record("shared-source", "research.alpha--code"),),
    )
    retained = V2HoodSnapshot(
        OWNER,
        PROJECT,
        "other",
        "alice.athena.other",
        ("alice.athena.other",),
        (run_record("shared-source", "other.agent"),),
    )
    write_snapshot_and_manifest(repo, {"research": legacy, "other": retained})

    with pytest.raises(
        AgentsSyncRepositoryFormatError,
        match="source run 'shared-source' is assigned to multiple shards",
    ):
        plan_targeted_hoods(
            target,
            repo,
            ProjectHoodInventory(OWNER, "proj", ()),
            ("research.alpha",),
            OWNER,
        )
