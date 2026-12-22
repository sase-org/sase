"""Snapshot readers and repair helpers enforce the 16 MiB read cap."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from sase._interruptions import PublicationDrainTimedOut
from sase.agents_sync import publication_repair, publication_validation, v2_snapshot_io
from sase.agents_sync.inventory import ProjectHoodInventory
from sase.agents_sync.io import AgentsSyncFormatError
from sase.agents_sync.publication import reconcile_agent_hoods
from sase.agents_sync.publication_repair import (
    _recovered_hood_entry,
    _repair_explicit_hood_entry,
    _repair_owner_manifest,
)
from sase.agents_sync.publication_validation import (
    load_validated_publication,
    previous_snapshot,
    snapshot_path,
)
from sase.agents_sync.v2_io import (
    MAX_JSON_BYTES,
    MAX_SNAPSHOT_READ_BYTES,
    content_digest,
    owner_manifest_path,
    read_hood_snapshot,
    read_hood_snapshot_bytes,
)
from sase.agents_sync.v2_models import V2OwnerHoodEntry, V2OwnerManifest
from sase.core.agent_publication_recovery import classify_publication_error
from sase.core.agent_session_manifest import classify_session_manifest_files
from tests.agents_sync._snapshot_size_guard_helpers import (
    OWNER,
    PROJECT,
    pad_json_bytes,
    write_manifest,
)
from tests.agents_sync.publication_fixtures import _identity, _inventory, _run, _target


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
    padded_over_4mib = pad_json_bytes(canonical, MAX_JSON_BYTES + 512)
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
    write_manifest(repo, OWNER, raw_entries)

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
    exact_16mib = pad_json_bytes(canonical, MAX_SNAPSHOT_READ_BYTES)
    snap_file.write_bytes(exact_16mib)
    raw_entries["foo"] = V2OwnerHoodEntry(
        content_digest(exact_16mib),
        None,
        raw_entries["foo"].run_count,
        raw_entries["foo"].agent_session_count,
    )
    write_manifest(repo, OWNER, raw_entries)
    assert read_hood_snapshot(snap_file).local_hood == "foo"
    assert previous_snapshot(repo, OWNER, "foo", raw_entries["foo"]) is not None
    assert (
        load_validated_publication(repo)[1][("alice", "athena", "foo")].local_hood
        == "foo"
    )

    # Over 16 MiB fails everywhere with relative path and manifest_mismatch needle.
    over_16mib = pad_json_bytes(canonical, MAX_SNAPSHOT_READ_BYTES + 1)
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
