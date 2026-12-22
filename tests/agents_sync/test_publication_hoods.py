from __future__ import annotations

from pathlib import Path

import pytest

from sase.agents_sync._commit_publication_transaction_steps import prepare_publications
from sase.agents_sync._commit_publication_transaction_types import (
    PublicationTransactionHooks,
)
from sase.agents_sync._publication_legacy_split import split_legacy_research_snapshot
from sase.agents_sync.git import run_git
from sase.agents_sync.inventory import InventoryRun, ProjectHoodInventory
from sase.agents_sync.io import AgentsSyncRepositoryFormatError
from sase.agents_sync.models import ProjectTarget
from sase.agents_sync.publication_outbox import AgentPublicationOutboxItem
from sase.agents_sync.publication import publish_agent_hood, reconcile_agent_hoods
from sase.agents_sync.publication_hoods import in_publication_hood, publication_hood
from sase.agents_sync.publication_planning import (
    plan_hoods,
    plan_targeted_hoods,
    shared_targeted_planning,
)
from sase.agents_sync.v2_io import (
    content_digest,
    decode_hood_snapshot_bytes,
    owner_manifest_path,
    v2_json_bytes,
)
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
        (_run("legacy", "research.alpha--code"),),
    )
    _write_snapshot_and_manifest(repo, {"research": legacy})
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
        (_run("legacy", "research.alpha--code"),),
    )
    _write_snapshot_and_manifest(repo, {"research": legacy})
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
        (_run("legacy", "research.alpha--code"),),
    )
    _write_snapshot_and_manifest(repo, {"research": legacy})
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
        (_run("shared-source", "research.alpha--code"),),
    )
    retained = V2HoodSnapshot(
        OWNER,
        PROJECT,
        "other",
        "alice.athena.other",
        ("alice.athena.other",),
        (_run("shared-source", "other.agent"),),
    )
    _write_snapshot_and_manifest(repo, {"research": legacy, "other": retained})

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


def test_targeted_migration_apply_limit_is_repository_scoped(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from sase.agents_sync import v2_io

    target = _target(tmp_path)
    repo = target.sidecar_path
    repo.mkdir()
    legacy = V2HoodSnapshot(
        OWNER,
        PROJECT,
        "research",
        "alice.athena.research",
        ("alice.athena.research",),
        (_run("legacy", "research.alpha--code"),),
    )
    _write_snapshot_and_manifest(repo, {"research": legacy})
    original_snapshot = _snapshot_path(repo, "research").read_bytes()
    original_manifest = (repo / owner_manifest_path(OWNER)).read_bytes()
    inventory = ProjectHoodInventory(
        OWNER,
        "proj",
        (_inventory_run("research.alpha--code", "28"),),
    )
    monkeypatch.setattr(v2_io, "MAX_PAYLOAD_BYTES", 1)
    charged: list[object] = []
    request = AgentPublicationOutboxItem(
        project_key="proj",
        project="Project",
        local_agent="research.alpha--code",
        global_agent="alice.athena.research.alpha--code",
        primary_revision="a" * 40,
        local_hood="research.alpha",
    )
    hooks = PublicationTransactionHooks(
        build_inventory=lambda *_a, **_k: inventory,
        publish_hood=publish_agent_hood,
        update_publications=lambda *args, **kwargs: charged.append((args, kwargs)),
        acknowledge_publications=lambda *_a, **_k: None,
        configured_max_attempts=lambda: 2,
    )

    with pytest.raises(
        AgentsSyncRepositoryFormatError,
        match="bounded full-reconciliation recovery path",
    ) as error:
        prepare_publications(
            target,
            OWNER,
            (request,),
            AgentIdentitySnapshot(OWNER),
            inventory=inventory,
            git_runner=run_git,
            hooks=hooks,
        )

    assert "sase agent sync --project proj" in str(error.value)
    assert charged == []
    assert _snapshot_path(repo, "research").read_bytes() == original_snapshot
    assert (repo / owner_manifest_path(OWNER)).read_bytes() == original_manifest
    assert not _snapshot_path(repo, "research.alpha").exists()


def test_warm_research_cache_is_evicted_when_split_is_planned(
    tmp_path: Path,
) -> None:
    from sase.agents_sync import _publication_planning_cache as planning_cache

    target = _target(tmp_path)
    repo = target.sidecar_path
    repo.mkdir()
    legacy = V2HoodSnapshot(
        OWNER,
        PROJECT,
        "research",
        "alice.athena.research",
        ("alice.athena.research",),
        (
            _run("alpha", "research.alpha--code"),
            _run("beta", "research.beta.agent"),
        ),
    )
    unrelated = V2HoodSnapshot(
        OWNER,
        PROJECT,
        "foo",
        "alice.athena.foo",
        ("alice.athena.foo",),
        (_run("foo-old", "foo.worker"),),
    )
    _write_snapshot_and_manifest(repo, {"research": legacy, "foo": unrelated})
    inventory = ProjectHoodInventory(
        OWNER,
        "proj",
        (_inventory_run("foo.worker", "24"),),
    )
    cache_key = str(repo.resolve())

    with shared_targeted_planning():
        plan_targeted_hoods(target, repo, inventory, ("foo",), OWNER)
        snapshot_cache = planning_cache._TARGETED_SNAPSHOT_CACHE[cache_key]
        roster_cache = planning_cache._TARGETED_ROSTER_CACHE[cache_key]
        assert (OWNER.username, OWNER.machine_name, "research") in snapshot_cache
        assert any(key[4] == "research" for key in roster_cache)

        payload, counts = plan_targeted_hoods(
            target, repo, inventory, ("research.alpha",), OWNER
        )

        assert counts.legacy_migrated
        assert (
            "users/alice/machines/athena/hoods/research.alpha/snapshot.json" in payload
        )
        assert all(
            key[2] not in {"research", "research.alpha", "research.beta"}
            for key in snapshot_cache
            if key[:2] == (OWNER.username, OWNER.machine_name)
        )
        assert all(
            key[4] not in {"research", "research.alpha", "research.beta"}
            for key in roster_cache
            if key[:2] == (OWNER.username, OWNER.machine_name)
        )

        # The first plan was not applied. Planning the other shard must read
        # the still-present root again instead of serving a selected cache row.
        next_payload, next_counts = plan_targeted_hoods(
            target, repo, inventory, ("research.beta",), OWNER
        )
        assert next_counts.legacy_migrated
        assert (
            "users/alice/machines/athena/hoods/research.beta/snapshot.json"
            in next_payload
        )
        assert all(
            key[2] not in {"research", "research.alpha", "research.beta"}
            for key in snapshot_cache
            if key[:2] == (OWNER.username, OWNER.machine_name)
        )


def test_failed_split_apply_replans_from_disk_without_stale_root_cache(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from sase.agents_sync import _publication_planning_cache as planning_cache, v2_io

    target = _target(tmp_path)
    repo = target.sidecar_path
    repo.mkdir()
    legacy = V2HoodSnapshot(
        OWNER,
        PROJECT,
        "research",
        "alice.athena.research",
        ("alice.athena.research",),
        (
            _run("alpha-prior", "research.alpha.old"),
            _run("beta-prior", "research.beta.agent"),
        ),
    )
    foo = V2HoodSnapshot(
        OWNER,
        PROJECT,
        "foo",
        "alice.athena.foo",
        ("alice.athena.foo",),
        (_run("foo-prior", "foo.worker"),),
    )
    _write_snapshot_and_manifest(repo, {"research": legacy, "foo": foo})
    original_root = _snapshot_path(repo, "research").read_bytes()
    inventory = ProjectHoodInventory(
        OWNER,
        "proj",
        (
            _inventory_run("foo.worker", "29"),
            _inventory_run("research.alpha--code", "30"),
        ),
    )
    cache_key = str(repo.resolve())

    with shared_targeted_planning():
        plan_targeted_hoods(target, repo, inventory, ("foo",), OWNER)
        assert (
            OWNER.username,
            OWNER.machine_name,
            "research",
        ) in planning_cache._TARGETED_SNAPSHOT_CACHE[cache_key]
        real_write = v2_io.atomic_write_bytes
        calls = 0

        def fail_second_write(path: Path, payload: bytes) -> None:
            nonlocal calls
            calls += 1
            if calls == 2:
                raise OSError("injected migration apply failure")
            real_write(path, payload)

        with monkeypatch.context() as patch:
            patch.setattr(v2_io, "atomic_write_bytes", fail_second_write)
            with pytest.raises(
                AgentsSyncRepositoryFormatError,
                match="injected migration apply failure",
            ):
                publish_agent_hood(
                    target,
                    repo,
                    "research.alpha--code",
                    identity=AgentIdentitySnapshot(OWNER),
                    inventory=inventory,
                )

        assert _snapshot_path(repo, "research").read_bytes() == original_root
        assert all(
            key[2] not in {"research", "research.alpha", "research.beta"}
            for key in planning_cache._TARGETED_SNAPSHOT_CACHE[cache_key]
            if key[:2] == (OWNER.username, OWNER.machine_name)
        )
        result = publish_agent_hood(
            target,
            repo,
            "research.alpha--code",
            identity=AgentIdentitySnapshot(OWNER),
            inventory=inventory,
        )

        assert result.legacy_migrated
        assert result.runs_published == 3
        assert not _snapshot_path(repo, "research").exists()
        assert _snapshot_path(repo, "research.alpha").is_file()
        assert _snapshot_path(repo, "research.beta").is_file()


def test_in_publication_hood_covers_prefixes_sessions_fallback_and_similar_names() -> (
    None
):
    identity = AgentIdentitySnapshot(OWNER)
    assert in_publication_hood("research.9o.final", "research.9o", identity)
    assert in_publication_hood(
        "alice.athena.research.9o.final", "research.9o", identity
    )
    assert in_publication_hood("athena.research.9o.final", "research.9o", identity)
    assert in_publication_hood("research.9o.linker.w0--plan", "research.9o", identity)
    assert in_publication_hood("research.9o--plan", "research.9o", identity)
    assert not in_publication_hood("research.9o.final", "research", identity)
    assert not in_publication_hood("research.9o.final", "research.9", identity)
    assert not in_publication_hood("research.9o2.final", "research.9o", identity)
    assert not in_publication_hood("researcher.9o", "research", identity)
    assert in_publication_hood("researcher.9o", "researcher", identity)
    assert in_publication_hood("research--plan", "research", identity)
    assert in_publication_hood("research--plan.9o", "research", identity)
    assert in_publication_hood("research.9o--code.sub", "research", identity)
    assert not in_publication_hood("research.9o--code.sub", "research.9o", identity)
    assert not in_publication_hood(
        "bob.zeus.research.9o.final", "research.9o", identity
    )
    assert in_publication_hood("bob.zeus.research.9o.final", "bob", identity)


def test_legacy_split_rejects_existing_destination_containing_misrouted_run(
    tmp_path: Path,
) -> None:
    from sase.agents_sync.io import AgentsSyncFormatError

    repo = tmp_path / "sidecar"
    repo.mkdir()
    legacy = V2HoodSnapshot(
        OWNER,
        PROJECT,
        "research",
        "alice.athena.research",
        ("alice.athena.research",),
        (_run("alpha", "research.alpha--code"),),
    )
    wrong_shard = V2HoodSnapshot(
        OWNER,
        PROJECT,
        "research.alpha",
        "alice.athena.research.alpha",
        ("alice.athena.research.alpha",),
        (_run("stray", "research.beta.stray"),),
    )
    entries = _write_snapshot_and_manifest(
        repo, {"research": legacy, "research.alpha": wrong_shard}
    )

    with pytest.raises(
        AgentsSyncFormatError,
        match="existing shard 'research.alpha' contains a run routed to another hood",
    ):
        split_legacy_research_snapshot(
            repo,
            OWNER,
            PROJECT,
            entries,
            selected_hoods=frozenset({"research.alpha"}),
        )


def test_two_research_swarms_in_one_prepare_split_publish_and_record_digests(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from sase.agents_sync import v2_io

    target = _target(tmp_path)
    repo = target.sidecar_path
    repo.mkdir()
    legacy = V2HoodSnapshot(
        OWNER,
        PROJECT,
        "research",
        "alice.athena.research",
        ("alice.athena.research",),
        (
            _run("alpha-prior", "research.alpha.old"),
            _run("gamma-prior", "research.gamma.old"),
        ),
    )
    _write_snapshot_and_manifest(repo, {"research": legacy})
    inventory = ProjectHoodInventory(
        OWNER,
        "proj",
        (
            _inventory_run("research.alpha--code", "31"),
            _inventory_run("research.beta.worker", "32"),
        ),
    )
    alpha_req = AgentPublicationOutboxItem(
        project_key="proj",
        project="Project",
        local_agent="research.alpha",
        global_agent="alice.athena.research.alpha",
        primary_revision="a" * 40,
        local_hood="research.alpha",
        last_error="prior transient error",
    )
    beta_req = AgentPublicationOutboxItem(
        project_key="proj",
        project="Project",
        local_agent="research.beta.worker",
        global_agent="alice.athena.research.beta.worker",
        primary_revision="b" * 40,
        local_hood="research.beta",
    )
    updates: list[tuple[tuple[str, str], str | None, str | None]] = []
    monkeypatch.setattr(
        "sase.agents_sync._commit_publication_transaction_steps.prepare_deferred_prompt_archive",
        lambda *_args, **_kwargs: None,
    )

    def record_update(
        _project_key: str,
        keys,
        *,
        hood_digest: str | None = None,
        error: str | None = None,
        **_kwargs: object,
    ) -> None:
        for key in keys:
            updates.append((key, hood_digest, error))

    hooks = PublicationTransactionHooks(
        build_inventory=lambda *_a, **_k: inventory,
        publish_hood=publish_agent_hood,
        update_publications=record_update,
        acknowledge_publications=lambda *_a, **_k: None,
        configured_max_attempts=lambda: 3,
    )

    prepared, errors, withheld_runs, withheld_hoods = prepare_publications(
        target,
        OWNER,
        (alpha_req, beta_req),
        AgentIdentitySnapshot(OWNER),
        inventory=inventory,
        git_runner=run_git,
        hooks=hooks,
    )

    assert errors == ()
    assert withheld_runs == ()
    assert withheld_hoods == ()
    assert [item.logical_key for item in prepared] == [
        alpha_req.logical_key,
        beta_req.logical_key,
    ]
    assert not _snapshot_path(repo, "research").exists()
    assert _snapshot_path(repo, "research.alpha").is_file()
    assert _snapshot_path(repo, "research.beta").is_file()
    assert _snapshot_path(repo, "research.gamma").is_file()

    manifest = v2_io.read_owner_manifest(repo, OWNER, PROJECT).by_hood()
    assert set(manifest) == {"research.alpha", "research.beta", "research.gamma"}
    assert updates == [
        (
            alpha_req.logical_key,
            manifest["research.alpha"].digest,
            "prior transient error",
        ),
        (beta_req.logical_key, manifest["research.beta"].digest, None),
    ]
    alpha_runs = {
        run.local_name
        for run in v2_io.read_hood_snapshot(_snapshot_path(repo, "research.alpha")).runs
    }
    assert alpha_runs == {"research.alpha.old", "research.alpha--code"}
    beta_runs = {
        run.local_name
        for run in v2_io.read_hood_snapshot(_snapshot_path(repo, "research.beta")).runs
    }
    assert beta_runs == {"research.beta.worker"}
