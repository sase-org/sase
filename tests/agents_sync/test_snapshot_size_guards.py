"""Snapshot read-cap and pre-write byte-guard tests."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from sase._interruptions import PublicationDrainTimedOut
from sase.agents_sync import (
    publication_repair,
    publication_validation,
    v2_snapshot_io,
)
from sase.agents_sync._publication_planning_cache import targeted_cache_for
from sase.agents_sync._publication_state_repair_payload import plan_state_payload
from sase.agents_sync._publication_state_repair_types import (
    ResolvedWindow,
    StateRepairAffected,
)
from sase.agents_sync.inventory import InventoryRun, ProjectHoodInventory
from sase.agents_sync.io import AgentsSyncFormatError
from sase.agents_sync.models import CommitRecord, ProjectTarget
from sase.agents_sync.publication import publish_agent_hood, reconcile_agent_hoods
from sase.agents_sync.publication_planning import (
    plan_hoods,
    plan_targeted_hoods,
    shared_targeted_planning,
)
from sase.agents_sync.publication_repair import (
    _repair_explicit_hood_entry,
    _repair_owner_manifest,
    _recovered_hood_entry,
    repair_owner_hood_digests,
)
from sase.agents_sync.publication_validation import (
    load_validated_publication,
    previous_snapshot,
    snapshot_path,
)
from sase.agents_sync.v2_io import (
    MAX_CONTAINERS,
    MAX_FILES,
    MAX_JSON_BYTES,
    MAX_MANIFEST_HOODS,
    MAX_MANIFEST_JSON_BYTES,
    MAX_PAYLOAD_BYTES,
    MAX_RELATIONSHIPS,
    MAX_RUNS,
    MAX_SNAPSHOT_READ_BYTES,
    check_snapshot_write_size,
    content_digest,
    file_reference,
    owner_manifest_path,
    read_hood_snapshot,
    read_hood_snapshot_bytes,
    v2_json_bytes,
)
from sase.agents_sync.v2_models import (
    V2FileReference,
    V2HoodSnapshot,
    V2OwnerHoodEntry,
    V2OwnerManifest,
    V2ProjectIdentity,
    V2RunRecord,
)
from sase.core.agent_identity_facade import AgentIdentitySnapshot, AgentOwnerIdentity
from sase.core.agent_publication_recovery import classify_publication_error
from sase.core.agent_session_manifest import classify_session_manifest_files
from tests.agents_sync.publication_fixtures import _identity, _inventory, _run, _target

OWNER = AgentOwnerIdentity("alice", "athena")
OTHER_OWNER = AgentOwnerIdentity("bob", "zeus")
PROJECT = V2ProjectIdentity("proj", "Project")


def _write_manifest(
    repo: Path,
    owner: AgentOwnerIdentity,
    entries: dict[str, V2OwnerHoodEntry],
) -> None:
    manifest = V2OwnerManifest(owner, PROJECT, tuple(sorted(entries.items())))
    path = repo / owner_manifest_path(owner)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(v2_json_bytes(manifest.to_json_dict()))


def _pad_json_bytes(canonical: bytes, target_size: int) -> bytes:
    assert len(canonical) <= target_size
    assert canonical.endswith(b"\n")
    pad_len = target_size - len(canonical)
    return canonical[:-1] + (b" " * pad_len) + b"\n"


def _seed_padded_legacy_research(
    repo: Path,
    owner: AgentOwnerIdentity,
) -> tuple[bytes, dict[str, tuple[tuple[str, V2FileReference], ...]]]:
    runs: list[V2RunRecord] = []
    expected_files: dict[str, tuple[tuple[str, V2FileReference], ...]] = {}
    for shard in ("alpha", "beta"):
        source_id = f"legacy-{owner.username}-{shard}"
        local_name = f"research.{shard}--legacy"
        payload = f"historical payload for {source_id}\n".encode()
        relative = f"artifacts/{owner.username}/{source_id}.md"
        artifact = repo / relative
        artifact.parent.mkdir(parents=True, exist_ok=True)
        artifact.write_bytes(payload)
        files = (("prompt", file_reference(relative, payload)),)
        runs.append(
            V2RunRecord(
                source_id,
                local_name,
                f"{owner.username}.{owner.machine_name}.{local_name}",
                "completed",
                files=files,
            )
        )
        expected_files[source_id] = files
    snapshot = V2HoodSnapshot(
        owner,
        PROJECT,
        "research",
        f"{owner.username}.{owner.machine_name}.research",
        (f"{owner.username}.{owner.machine_name}.research",),
        tuple(runs),
    )
    raw = _pad_json_bytes(v2_json_bytes(snapshot.to_json_dict()), MAX_JSON_BYTES + 512)
    path = repo / snapshot_path(owner, "research")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(raw)
    _write_manifest(
        repo,
        owner,
        {"research": V2OwnerHoodEntry(content_digest(raw), None, len(runs), 0)},
    )
    return raw, expected_files


def _assert_research_file_references(
    repo: Path,
    owner: AgentOwnerIdentity,
    expected: dict[str, tuple[tuple[str, V2FileReference], ...]],
) -> dict[str, tuple[tuple[str, V2FileReference], ...]]:
    found: dict[str, tuple[tuple[str, V2FileReference], ...]] = {}
    for shard in ("alpha", "beta"):
        snapshot = read_hood_snapshot(repo / snapshot_path(owner, f"research.{shard}"))
        found.update({run.source_run_id: run.files for run in snapshot.runs})
    assert all(found[source_id] == refs for source_id, refs in expected.items())
    return found


def _oversize_inventory(
    owner: AgentOwnerIdentity,
    *,
    hood: str = "foo",
    extra_subject_bytes: int = 0,
) -> ProjectHoodInventory:
    """Build a valid multi-run inventory near 4 MiB in serialized snapshot size."""

    runs: list[InventoryRun] = []
    # 5 runs each with ~837.5 KiB commit subject yields a snapshot right below 4 MiB,
    # keeping every per-run commits.json (~837.5 KiB) and run count (5) well under caps.
    base_subject_len = 837_500
    for index in range(5):
        subject_len = base_subject_len + (extra_subject_bytes if index == 4 else 0)
        name = f"{hood}.w{index}"
        runs.append(
            InventoryRun(
                f"run-big-{index}",
                name,
                f"{owner.username}.{owner.machine_name}.{name}",
                "completed",
                "2026-07-23T12:00:00+00:00",
                "2026-07-23T12:01:00+00:00",
                None,
                (("model", "gpt"),),
                (CommitRecord(f"{index + 1:040x}", "a" * subject_len, index + 1),),
                f"prompt {index}\n".encode(),
                b"chat\n",
                None,
                None,
                (),
                f"2026072312000{index}",
            )
        )
    return ProjectHoodInventory(owner, "proj", tuple(runs))


def _exact_threshold_delta(
    target: ProjectTarget,
    repo: Path,
    owner: AgentOwnerIdentity,
    *,
    hood: str = "foo",
) -> tuple[int, int]:
    """Measure serialized bytes for base oversize inventory and compute delta to 4 MiB."""

    base_inv = _oversize_inventory(owner, hood=hood, extra_subject_bytes=0)
    payload, _ = plan_hoods(target, repo, base_inv, (hood,), owner)
    snap_len = len(payload[snapshot_path(owner, hood)])
    return snap_len, MAX_JSON_BYTES - snap_len


def test_limits_unchanged_and_write_guard_exact_boundary() -> None:
    assert MAX_JSON_BYTES == 4 * 1024 * 1024
    assert MAX_SNAPSHOT_READ_BYTES == 16 * 1024 * 1024
    assert MAX_MANIFEST_JSON_BYTES == 16 * 1024 * 1024
    assert MAX_MANIFEST_HOODS == 16_384
    assert MAX_RUNS == 4_096
    assert MAX_CONTAINERS == 2_048
    assert MAX_RELATIONSHIPS == 16_384
    assert MAX_FILES == 32_768
    assert MAX_PAYLOAD_BYTES == 128 * 1024 * 1024

    check_snapshot_write_size("foo", b"x" * MAX_JSON_BYTES)
    with pytest.raises(AgentsSyncFormatError) as exc_info:
        check_snapshot_write_size("foo", b"x" * (MAX_JSON_BYTES + 1))
    message = str(exc_info.value)
    assert "foo" in message
    assert "exceeds the byte limit" in message
    assert str(MAX_JSON_BYTES + 1) in message
    assert str(MAX_JSON_BYTES) in message
    assert classify_publication_error(message) == "manifest_mismatch"


@pytest.mark.parametrize("first_username", ["alice", "bob"])
def test_full_sync_migrates_padded_owners_in_either_order_without_local_runs(
    tmp_path: Path,
    first_username: str,
) -> None:
    target = _target(tmp_path)
    repo = target.sidecar_path
    repo.mkdir()
    owners = {"alice": OWNER, "bob": OTHER_OWNER}
    expected: dict[
        AgentOwnerIdentity, dict[str, tuple[tuple[str, V2FileReference], ...]]
    ] = {}
    for owner in owners.values():
        raw, references = _seed_padded_legacy_research(repo, owner)
        expected[owner] = references
        assert len(raw) > MAX_JSON_BYTES
        assert (
            previous_snapshot(
                repo,
                owner,
                "research",
                V2OwnerHoodEntry(content_digest(raw), None, 2, 0),
            )
            is not None
        )

    first = owners[first_username]
    second = OTHER_OWNER if first == OWNER else OWNER
    for owner in (first, second):
        untouched = second if owner == first else first
        untouched_root = (
            repo / "users" / untouched.username / "machines" / untouched.machine_name
        )
        untouched_files_before = {
            path.relative_to(untouched_root).as_posix(): path.read_bytes()
            for path in untouched_root.rglob("*")
            if path.is_file() and path.name != "README.md"
        }
        counts = reconcile_agent_hoods(
            target,
            repo,
            identity=AgentIdentitySnapshot(owner),
            inventory=ProjectHoodInventory(owner, "proj", ()),
        )
        assert counts.runs_published == 2
        assert not (repo / snapshot_path(owner, "research")).exists()
        _assert_research_file_references(repo, owner, expected[owner])
        manifests, snapshots, _summaries, _diagnostics = load_validated_publication(
            repo
        )
        assert sum(len(snapshot.runs) for snapshot in snapshots.values()) == 4
        assert {
            manifest.owner: sum(
                len(snapshot.runs)
                for key, snapshot in snapshots.items()
                if key[:2] == (manifest.owner.username, manifest.owner.machine_name)
            )
            for manifest in manifests
        } == {OWNER: 2, OTHER_OWNER: 2}
        untouched_files_after = {
            path.relative_to(untouched_root).as_posix(): path.read_bytes()
            for path in untouched_root.rglob("*")
            if path.is_file() and path.name != "README.md"
        }
        assert all(
            untouched_files_after[path] == content
            for path, content in untouched_files_before.items()
        )


def test_unrelated_publish_leaves_padded_root_and_targeted_fresh_selection_migrates(
    tmp_path: Path,
) -> None:
    target = _target(tmp_path)
    repo = target.sidecar_path
    repo.mkdir()
    raw_root, expected = _seed_padded_legacy_research(repo, OWNER)

    unrelated_inventory = ProjectHoodInventory(
        OWNER, "proj", (_run("other.worker", "31"),)
    )
    publish_agent_hood(
        target,
        repo,
        "other.worker",
        identity=AgentIdentitySnapshot(OWNER),
        inventory=unrelated_inventory,
    )
    assert (repo / snapshot_path(OWNER, "research")).read_bytes() == raw_root

    fresh = _run("research.alpha--fresh", "32")
    publish_agent_hood(
        target,
        repo,
        "research.alpha--fresh",
        identity=AgentIdentitySnapshot(OWNER),
        inventory=ProjectHoodInventory(OWNER, "proj", (fresh,)),
    )

    assert not (repo / snapshot_path(OWNER, "research")).exists()
    migrated = _assert_research_file_references(repo, OWNER, expected)
    assert any(
        run.local_name == "research.alpha--fresh"
        for run in read_hood_snapshot(
            repo / snapshot_path(OWNER, "research.alpha")
        ).runs
    )
    assert len(migrated) == 3


def test_snapshot_read_exact_16mib_boundary_and_padded_past_4mib(
    tmp_path: Path,
) -> None:
    target = _target(tmp_path)
    repo = target.sidecar_path
    repo.mkdir()
    inventory = _inventory(OWNER)
    reconcile_agent_hoods(target, repo, identity=_identity(), inventory=inventory)

    rel = snapshot_path(OWNER, "foo")
    snap_file = repo / rel
    canonical = snap_file.read_bytes()

    # Valid noncanonical snapshot padded past 4 MiB with matching raw digest.
    padded_over_4mib = _pad_json_bytes(canonical, MAX_JSON_BYTES + 512)
    snap_file.write_bytes(padded_over_4mib)
    manifest_entries = dict(
        json.loads((repo / owner_manifest_path(OWNER)).read_text(encoding="utf-8"))[
            "hoods"
        ].items()
    )
    raw_entries = {
        hood: V2OwnerHoodEntry(
            content_digest(padded_over_4mib) if hood == "foo" else data["digest"],
            tuple(data["files"]) if "files" in data else None,
            data["run_count"],
            data["agent_session_count"],
        )
        for hood, data in manifest_entries.items()
    }
    _write_manifest(repo, OWNER, raw_entries)

    assert read_hood_snapshot(snap_file).local_hood == "foo"
    prev = previous_snapshot(repo, OWNER, "foo", raw_entries["foo"])
    assert prev is not None and prev.local_hood == "foo"
    cache_path = tmp_path / "summary-cache.json"
    _m, snaps, _sums, _d = load_validated_publication(
        repo,
        summarize_unselected=True,
        summary_cache_path=cache_path,
    )
    assert snaps[("alice", "athena", "foo")].local_hood == "foo"
    # Warm summary cache hit still validates raw >4 MiB snapshot digest cleanly.
    stats: dict[str, int] = {}
    load_validated_publication(
        repo,
        override_manifest=V2OwnerManifest(
            OWNER, PROJECT, tuple(sorted(raw_entries.items()))
        ),
        override_snapshots={},
        summarize_unselected=True,
        summary_cache_stats=stats,
        summary_cache_path=cache_path,
    )
    assert stats["hits"] >= 1

    # publication_repair helpers hash the noncanonical >4 MiB raw bytes.
    recovered = _recovered_hood_entry(repo, OWNER, PROJECT, "foo")
    assert recovered.digest == content_digest(padded_over_4mib)
    snapshot = read_hood_snapshot(snap_file)
    explicit_files = classify_session_manifest_files(
        owner_username=OWNER.username,
        owner_machine=OWNER.machine_name,
        local_hood="foo",
        run_global_names=tuple(run.global_name for run in snapshot.runs),
        run_file_paths=tuple(
            ref.path for run in snapshot.runs for _kind, ref in run.files
        ),
        containers=tuple((item.kind, item.global_name) for item in snapshot.containers),
        explicit_files=None,
    ).canonical_files
    stale_entry = V2OwnerHoodEntry(
        content_digest(padded_over_4mib),
        tuple(sorted((*explicit_files, "agents/alice.athena.foo.stale/README.md"))),
        len(snapshot.runs),
        1,
    )
    repaired_entry = _repair_explicit_hood_entry(
        repo, OWNER, PROJECT, "foo", stale_entry
    )
    assert repaired_entry is not None
    assert repaired_entry.digest == content_digest(padded_over_4mib)

    # Exact 16 MiB boundary succeeds across readers.
    exact_16mib = _pad_json_bytes(canonical, MAX_SNAPSHOT_READ_BYTES)
    snap_file.write_bytes(exact_16mib)
    raw_entries["foo"] = V2OwnerHoodEntry(
        content_digest(exact_16mib),
        None,
        raw_entries["foo"].run_count,
        raw_entries["foo"].agent_session_count,
    )
    _write_manifest(repo, OWNER, raw_entries)
    assert read_hood_snapshot(snap_file).local_hood == "foo"
    assert previous_snapshot(repo, OWNER, "foo", raw_entries["foo"]) is not None
    assert (
        load_validated_publication(repo)[1][("alice", "athena", "foo")].local_hood
        == "foo"
    )

    # Over 16 MiB fails everywhere with relative path and manifest_mismatch needle.
    over_16mib = _pad_json_bytes(canonical, MAX_SNAPSHOT_READ_BYTES + 1)
    snap_file.write_bytes(over_16mib)
    with pytest.raises(AgentsSyncFormatError) as read_exc:
        read_hood_snapshot(snap_file)
    assert rel in str(read_exc.value)
    assert "exceeds the byte limit" in str(read_exc.value)
    assert classify_publication_error(str(read_exc.value)) == "manifest_mismatch"

    with pytest.raises(AgentsSyncFormatError, match="exceeds the byte limit"):
        previous_snapshot(repo, OWNER, "foo", raw_entries["foo"])
    with pytest.raises(AgentsSyncFormatError, match="exceeds the byte limit"):
        _recovered_hood_entry(repo, OWNER, PROJECT, "foo")
    with pytest.raises(AgentsSyncFormatError, match="exceeds the byte limit"):
        _repair_explicit_hood_entry(
            repo,
            OWNER,
            PROJECT,
            "foo",
            V2OwnerHoodEntry(
                content_digest(over_16mib),
                stale_entry.files,
                raw_entries["foo"].run_count,
                raw_entries["foo"].agent_session_count,
            ),
        )


def test_bounded_reader_reads_cap_plus_one_propagates_timeout_and_keeps_run_files_unbounded(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    snap_rel = snapshot_path(OWNER, "foo")
    snap_path = tmp_path / snap_rel
    snap_path.parent.mkdir(parents=True)
    snap_path.write_bytes(b'{"a":1}\n' + b" " * 100)

    # Even if stat().st_size lies small, reading cap+1 bytes rejects the file.
    fake_stat = snap_path.stat()

    class _SmallStat:
        st_size = 10
        st_mode = fake_stat.st_mode

    real_stat = Path.stat
    monkeypatch.setattr(
        Path,
        "stat",
        lambda self, *a, **k: (
            _SmallStat() if self == snap_path else real_stat(self, *a, **k)
        ),
    )
    with pytest.raises(AgentsSyncFormatError, match="exceeds the byte limit"):
        read_hood_snapshot_bytes(snap_path, max_bytes=32)

    # PublicationDrainTimedOut propagates before OSError handlers.
    def raise_timeout(_self: Path, *_a: object, **_k: object) -> object:
        raise PublicationDrainTimedOut("alarm during stat")

    monkeypatch.setattr(Path, "stat", raise_timeout)
    with pytest.raises(PublicationDrainTimedOut, match="alarm during stat"):
        read_hood_snapshot(snap_path)
    monkeypatch.setattr(Path, "stat", real_stat)

    target = _target(tmp_path)
    repo = target.sidecar_path
    repo.mkdir()
    big_chat = b"x" * 4096
    run = _run("work.job", "01", commit=True, chat=big_chat)
    reconcile_agent_hoods(
        target,
        repo,
        identity=_identity(),
        inventory=ProjectHoodInventory(OWNER, "proj", (run,)),
    )
    # Cap snapshots below the run file size; _payload_bytes
    # for run files must NOT be blocked by the snapshot read cap.
    monkeypatch.setattr(v2_snapshot_io, "MAX_SNAPSHOT_READ_BYTES", 2048)
    monkeypatch.setattr(publication_validation, "MAX_SNAPSHOT_READ_BYTES", 2048)
    work_snap = read_hood_snapshot(repo / snapshot_path(OWNER, "work"))
    assert len(work_snap.runs) == 1
    assert any(ref.size_bytes >= 4096 for _kind, ref in work_snap.runs[0].files)
    publication_validation.verify_run_files(repo, work_snap.runs[0])

    chat_path = repo / work_snap.runs[0].files[0][1].path
    real_read_bytes = Path.read_bytes

    def timeout_during_referenced_read(self: Path) -> bytes:
        if self == chat_path:
            raise PublicationDrainTimedOut("alarm during referenced-file read")
        return real_read_bytes(self)

    monkeypatch.setattr(Path, "read_bytes", timeout_during_referenced_read)
    with pytest.raises(PublicationDrainTimedOut, match="referenced-file read"):
        publication_validation._payload_bytes(
            repo, {}, chat_path.relative_to(repo).as_posix()
        )


def test_repair_owner_manifest_propagates_timeout(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    target = _target(tmp_path)
    repo = target.sidecar_path
    repo.mkdir()
    reconcile_agent_hoods(
        target, repo, identity=_identity(), inventory=_inventory(OWNER)
    )
    (repo / owner_manifest_path(OWNER)).unlink()

    def raise_timeout(*_a: object, **_k: object) -> object:
        raise PublicationDrainTimedOut("alarm during repair")

    monkeypatch.setattr(publication_repair, "read_hood_snapshot_bytes", raise_timeout)
    with pytest.raises(PublicationDrainTimedOut, match="alarm during repair"):
        _repair_owner_manifest(target, repo, OWNER)


def test_over_16mib_rejected_on_warm_summary_and_base_cache_hits(
    tmp_path: Path,
) -> None:
    target = _target(tmp_path)
    repo = target.sidecar_path
    repo.mkdir()
    inventory = _inventory(OWNER)
    reconcile_agent_hoods(target, repo, identity=_identity(), inventory=inventory)

    cache_path = tmp_path / "summary-cache.json"
    work_rel = snapshot_path(OWNER, "work")
    work_file = repo / work_rel
    oversized = _pad_json_bytes(work_file.read_bytes(), MAX_SNAPSHOT_READ_BYTES + 1)

    with shared_targeted_planning():
        # Warm both shared base snapshot cache and persistent summary cache.
        plan_targeted_hoods(
            target,
            repo,
            inventory,
            ("foo",),
            OWNER,
            summary_cache_path=cache_path,
        )
        work_file.write_bytes(oversized)
        # Warm base cache hit still enforces 16 MiB cap on raw snapshot bytes.
        with pytest.raises(AgentsSyncFormatError) as exc_info:
            plan_targeted_hoods(
                target,
                repo,
                inventory,
                ("zap",),
                OWNER,
                summary_cache_path=cache_path,
            )
        assert work_rel in str(exc_info.value)
        assert "exceeds the byte limit" in str(exc_info.value)

        # Selecting the warmed hood itself also enforces 16 MiB in _cached_previous_snapshot.
        with pytest.raises(AgentsSyncFormatError, match="exceeds the byte limit"):
            plan_targeted_hoods(
                target,
                repo,
                inventory,
                ("work",),
                OWNER,
                summary_cache_path=cache_path,
            )

    # Outside shared_targeted_planning(), warm summary cache hit enforces 16 MiB too.
    with pytest.raises(AgentsSyncFormatError, match="exceeds the byte limit"):
        plan_targeted_hoods(
            target,
            repo,
            inventory,
            ("zap",),
            OWNER,
            summary_cache_path=cache_path,
        )


def test_changed_snapshot_and_changed_digest_never_serve_stale_cache(
    tmp_path: Path,
) -> None:
    target = _target(tmp_path)
    repo = target.sidecar_path
    repo.mkdir()
    inv_v1 = ProjectHoodInventory(
        OWNER,
        "proj",
        (
            _run("foo.one", "01", commit=True),
            _run("work.one", "02", commit=True),
            _run("zap.one", "03", commit=True),
        ),
    )
    reconcile_agent_hoods(target, repo, identity=_identity(), inventory=inv_v1)

    manifest_path = repo / owner_manifest_path(OWNER)
    manifest_v1 = json.loads(manifest_path.read_text(encoding="utf-8"))
    assert manifest_v1["hoods"]["work"]["run_count"] == 1

    # Prepare a valid noncanonical v2 snapshot for work with 2 runs and a new digest.
    inv_v2 = ProjectHoodInventory(
        OWNER,
        "proj",
        (
            _run("foo.one", "01", commit=True),
            _run("work.one", "02", commit=True),
            _run("work.two", "04", commit=True),
            _run("zap.one", "03", commit=True),
            _run("zap.two", "05", commit=True),
        ),
    )
    work_v2_snap = V2HoodSnapshot(
        OWNER,
        PROJECT,
        "work",
        "alice.athena.work",
        ("alice.athena.work",),
        (
            V2RunRecord("run-02", "work.one", "alice.athena.work.one", "completed"),
            V2RunRecord("run-04", "work.two", "alice.athena.work.two", "completed"),
        ),
    )
    work_v2_bytes = (
        json.dumps(work_v2_snap.to_json_dict(), indent=2, sort_keys=True) + "\n"
    ).encode("utf-8")

    with shared_targeted_planning():
        # Warm cache with v1 state of work and zap.
        plan_targeted_hoods(target, repo, inv_v1, ("foo",), OWNER)
        old_cache = {
            key: item.snapshot
            for key, item in targeted_cache_for(repo).items()  # type: ignore[union-attr]
        }

        # Mutate BOTH work/snapshot.json AND manifest.json to v2.
        (repo / snapshot_path(OWNER, "work")).write_bytes(work_v2_bytes)
        manifest_v2 = json.loads(manifest_path.read_text(encoding="utf-8"))
        manifest_v2["hoods"]["work"]["digest"] = content_digest(work_v2_bytes)
        manifest_v2["hoods"]["work"]["run_count"] = 2
        manifest_path.write_text(json.dumps(manifest_v2), encoding="utf-8")

        # load_validated_publication with stale base_snapshots must detect mismatch & re-decode.
        _ms, loaded_snaps, _sums, _diags = load_validated_publication(
            repo,
            base_snapshots=old_cache,
        )
        assert [
            r.local_name for r in loaded_snaps[("alice", "athena", "work")].runs
        ] == [
            "work.one",
            "work.two",
        ]

        # plan_targeted_hoods for an unrelated hood inside the same shared transaction
        # must re-decode work and reflect run_count=2 in the machine README.
        planned_zap, _ = plan_targeted_hoods(target, repo, inv_v1, ("zap",), OWNER)
        machine_readme = planned_zap["users/alice/machines/athena/README.md"].decode(
            "utf-8"
        )
        assert "| [work](hoods/work/README.md) | 2 |" in machine_readme

        # Next update zap/snapshot.json + manifest.json to v2 and select zap itself:
        # _cached_previous_snapshot must NOT return stale v1 zap snapshot.
        zap_v2_snap = V2HoodSnapshot(
            OWNER,
            PROJECT,
            "zap",
            "alice.athena.zap",
            ("alice.athena.zap",),
            (
                V2RunRecord("run-03", "zap.one", "alice.athena.zap.one", "completed"),
                V2RunRecord("run-05", "zap.two", "alice.athena.zap.two", "completed"),
            ),
        )
        zap_v2_bytes = v2_json_bytes(zap_v2_snap.to_json_dict())
        (repo / snapshot_path(OWNER, "zap")).write_bytes(zap_v2_bytes)
        manifest_v3 = json.loads(manifest_path.read_text(encoding="utf-8"))
        manifest_v3["hoods"]["zap"]["digest"] = content_digest(zap_v2_bytes)
        manifest_v3["hoods"]["zap"]["run_count"] = 2
        manifest_path.write_text(json.dumps(manifest_v3), encoding="utf-8")

        inv_only_one = ProjectHoodInventory(
            OWNER, "proj", (_run("zap.one", "03", commit=True),)
        )
        planned_zap_v2, _ = plan_targeted_hoods(
            target, repo, inv_only_one, ("zap",), OWNER
        )
        decoded_zap = json.loads(
            planned_zap_v2[snapshot_path(OWNER, "zap")].decode("utf-8")
        )
        assert [r["local_name"] for r in decoded_zap["runs"]] == ["zap.one", "zap.two"]
        assert inv_v2.runs  # keep fixture symmetry check explicit


def test_planners_digest_repair_and_state_repair_enforce_4mib_write_guard(
    tmp_path: Path,
) -> None:
    target = _target(tmp_path)
    repo = target.sidecar_path
    repo.mkdir()
    _base_len, delta = _exact_threshold_delta(target, repo, OWNER, hood="foo")
    assert -1000 < delta < 1000

    # 1. Both planners: in-limit control succeeds; +1 byte over 4 MiB fails cleanly.
    in_limit_inv = _oversize_inventory(OWNER, hood="foo", extra_subject_bytes=delta)
    over_limit_inv = _oversize_inventory(
        OWNER, hood="foo", extra_subject_bytes=delta + 1
    )

    full_ok, _ = plan_hoods(target, repo, in_limit_inv, ("foo",), OWNER)
    assert len(full_ok[snapshot_path(OWNER, "foo")]) == MAX_JSON_BYTES
    targeted_ok, _ = plan_targeted_hoods(target, repo, in_limit_inv, ("foo",), OWNER)
    assert len(targeted_ok[snapshot_path(OWNER, "foo")]) == MAX_JSON_BYTES

    with pytest.raises(AgentsSyncFormatError, match="exceeds the byte limit"):
        plan_hoods(target, repo, over_limit_inv, ("foo",), OWNER)
    with pytest.raises(AgentsSyncFormatError, match="exceeds the byte limit"):
        plan_targeted_hoods(target, repo, over_limit_inv, ("foo",), OWNER)
    assert not (repo / snapshot_path(OWNER, "foo")).exists()
    assert not (repo / owner_manifest_path(OWNER)).exists()

    # 2. Seed an in-limit near-boundary snapshot on disk for digest & state repair.
    near_inv = _oversize_inventory(OWNER, hood="foo", extra_subject_bytes=delta - 4)
    small_inv = ProjectHoodInventory(
        OWNER,
        "proj",
        (*near_inv.runs, _run("bar.job", "99", state="active", commit=True)),
    )
    reconcile_agent_hoods(target, repo, identity=_identity(), inventory=small_inv)
    foo_snap_path = repo / snapshot_path(OWNER, "foo")
    foo_snap_before = foo_snap_path.read_bytes()
    assert MAX_JSON_BYTES - 10 <= len(foo_snap_before) <= MAX_JSON_BYTES

    # Digest repair: growing chat.md size_bytes digits pushes repaired snapshot past 4 MiB.
    chat_path = repo / "agents" / "alice.athena.foo.w0" / "chat.md"
    orig_chat = chat_path.read_bytes()
    chat_path.write_bytes(b"z" * 100_000)
    with pytest.raises(AgentsSyncFormatError, match="exceeds the byte limit"):
        repair_owner_hood_digests(target, repo, OWNER)
    assert foo_snap_path.read_bytes() == foo_snap_before
    # In-limit digest repair control (same digit count) succeeds.
    chat_path.write_bytes(b"y" * len(orig_chat))
    repair_payload, resigned = repair_owner_hood_digests(target, repo, OWNER)
    assert (
        resigned and len(repair_payload[snapshot_path(OWNER, "foo")]) <= MAX_JSON_BYTES
    )
    # Restore original chat bytes for state repair test.
    chat_path.write_bytes(orig_chat)

    # 3. State repair: active -> completed adds finished_at timestamp, crossing 4 MiB.
    # Use a fresh repo so previous completed foo snapshot state isn't preserved on disk.
    state_root = tmp_path / "state"
    state_root.mkdir()
    state_target = _target(state_root)
    state_repo = state_target.sidecar_path
    state_repo.mkdir()
    active_foo_runs = list(
        _oversize_inventory(OWNER, hood="foo", extra_subject_bytes=0).runs
    )
    r0 = active_foo_runs[0]
    active_foo_runs[0] = InventoryRun(
        r0.source_run_id,
        r0.local_name,
        r0.global_name,
        "active",
        r0.started_at,
        None,
        None,
        r0.metadata,
        r0.commits,
        r0.prompt_bytes,
        r0.chat_bytes,
        None,
        None,
        (),
        r0.timestamp,
    )
    active_base_inv = ProjectHoodInventory(OWNER, "proj", tuple(active_foo_runs))
    active_base_payload, _ = plan_hoods(
        state_target, state_repo, active_base_inv, ("foo",), OWNER
    )
    active_delta = MAX_JSON_BYTES - len(
        active_base_payload[snapshot_path(OWNER, "foo")]
    )
    r4 = active_foo_runs[4]
    active_foo_runs[4] = InventoryRun(
        r4.source_run_id,
        r4.local_name,
        r4.global_name,
        r4.state,
        r4.started_at,
        r4.finished_at,
        r4.dismissed_at,
        r4.metadata,
        (
            CommitRecord(
                r4.commits[0].sha,
                "a" * (len(r4.commits[0].subject) + active_delta - 10),
                5,
            ),
        ),
        r4.prompt_bytes,
        r4.chat_bytes,
        None,
        None,
        (),
        r4.timestamp,
    )
    active_inv = ProjectHoodInventory(
        OWNER,
        "proj",
        (*active_foo_runs, _run("bar.job", "99", state="active", commit=True)),
    )
    reconcile_agent_hoods(
        state_target, state_repo, identity=_identity(), inventory=active_inv
    )
    active_snap_target = state_repo / snapshot_path(OWNER, "foo")
    assert MAX_JSON_BYTES - 16 <= len(active_snap_target.read_bytes()) <= MAX_JSON_BYTES

    snap_foo = read_hood_snapshot(active_snap_target)
    snap_bar = read_hood_snapshot(state_repo / snapshot_path(OWNER, "bar"))
    foo_r0 = snap_foo.runs[0]
    bar_r0 = snap_bar.runs[0]
    resolved = ResolvedWindow(
        changed={
            ("foo", foo_r0.source_run_id): StateRepairAffected(
                "foo", foo_r0.source_run_id, foo_r0.global_name, "completed"
            ),
            ("bar", bar_r0.source_run_id): StateRepairAffected(
                "bar", bar_r0.source_run_id, bar_r0.global_name, "completed"
            ),
        },
        pending={
            ("foo", foo_r0.source_run_id): (
                foo_r0,
                foo_r0.started_at,
                "2026-07-23T12:01:00+00:00",
            ),
            ("bar", bar_r0.source_run_id): (
                bar_r0,
                bar_r0.started_at,
                "2026-07-23T12:01:00+00:00",
            ),
        },
    )
    state_payload, updated, _wh, _wh_d, failed, diags, _budget = plan_state_payload(
        state_target,
        OWNER,
        resolved,
        deadline=1e18,
        hood_snapshots={"foo": snap_foo, "bar": snap_bar},
    )
    assert failed == 1
    assert any("foo" in d and "exceeds the byte limit" in d for d in diags)
    assert snapshot_path(OWNER, "foo") not in state_payload
    assert f"agents/{foo_r0.global_name}/state.json" not in state_payload
    assert ("foo", foo_r0.source_run_id) not in updated
    # Sibling hood bar still repairs cleanly!
    assert ("bar", bar_r0.source_run_id) in updated
    assert snapshot_path(OWNER, "bar") in state_payload
    assert f"agents/{bar_r0.global_name}/state.json" in state_payload
