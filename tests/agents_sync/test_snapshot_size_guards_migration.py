"""Padded legacy snapshots past the write cap still migrate to split hoods."""

from __future__ import annotations

from pathlib import Path

import pytest

from sase.agents_sync.inventory import ProjectHoodInventory
from sase.agents_sync.publication import publish_agent_hood, reconcile_agent_hoods
from sase.agents_sync.publication_validation import (
    load_validated_publication,
    previous_snapshot,
    snapshot_path,
)
from sase.agents_sync.v2_io import (
    MAX_JSON_BYTES,
    content_digest,
    file_reference,
    read_hood_snapshot,
    v2_json_bytes,
)
from sase.agents_sync.v2_models import (
    V2FileReference,
    V2HoodSnapshot,
    V2OwnerHoodEntry,
    V2RunRecord,
)
from sase.core.agent_identity_facade import AgentIdentitySnapshot, AgentOwnerIdentity
from tests.agents_sync._snapshot_size_guard_helpers import (
    OWNER,
    PROJECT,
    pad_json_bytes,
    write_manifest,
)
from tests.agents_sync.publication_fixtures import _run, _target

OTHER_OWNER = AgentOwnerIdentity("bob", "zeus")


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
    raw = pad_json_bytes(v2_json_bytes(snapshot.to_json_dict()), MAX_JSON_BYTES + 512)
    path = repo / snapshot_path(owner, "research")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(raw)
    write_manifest(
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
