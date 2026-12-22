"""Warm planning caches enforce the read cap and never serve stale snapshots."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from sase.agents_sync._publication_planning_cache import targeted_cache_for
from sase.agents_sync.inventory import ProjectHoodInventory
from sase.agents_sync.io import AgentsSyncFormatError
from sase.agents_sync.publication import reconcile_agent_hoods
from sase.agents_sync.publication_planning import (
    plan_targeted_hoods,
    shared_targeted_planning,
)
from sase.agents_sync.publication_validation import (
    load_validated_publication,
    snapshot_path,
)
from sase.agents_sync.v2_io import (
    MAX_SNAPSHOT_READ_BYTES,
    content_digest,
    owner_manifest_path,
    v2_json_bytes,
)
from sase.agents_sync.v2_models import V2HoodSnapshot, V2RunRecord
from tests.agents_sync._snapshot_size_guard_helpers import (
    OWNER,
    PROJECT,
    pad_json_bytes,
)
from tests.agents_sync.publication_fixtures import _identity, _inventory, _run, _target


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
    oversized = pad_json_bytes(work_file.read_bytes(), MAX_SNAPSHOT_READ_BYTES + 1)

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
