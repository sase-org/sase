"""Targeted-planning cache eviction tests for research-root migrations."""

from __future__ import annotations

from pathlib import Path

import pytest

from sase.agents_sync.inventory import ProjectHoodInventory
from sase.agents_sync.io import AgentsSyncRepositoryFormatError
from sase.agents_sync.publication import publish_agent_hood
from sase.agents_sync.publication_planning import (
    plan_targeted_hoods,
    shared_targeted_planning,
)
from sase.agents_sync.v2_models import V2HoodSnapshot
from sase.core.agent_identity_facade import AgentIdentitySnapshot
from tests.agents_sync._publication_hoods_helpers import (
    OWNER,
    PROJECT,
    run_record,
    snapshot_path,
    write_snapshot_and_manifest,
)
from tests.agents_sync.publication_fixtures import _run as _inventory_run, _target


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
            run_record("alpha", "research.alpha--code"),
            run_record("beta", "research.beta.agent"),
        ),
    )
    unrelated = V2HoodSnapshot(
        OWNER,
        PROJECT,
        "foo",
        "alice.athena.foo",
        ("alice.athena.foo",),
        (run_record("foo-old", "foo.worker"),),
    )
    write_snapshot_and_manifest(repo, {"research": legacy, "foo": unrelated})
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
            run_record("alpha-prior", "research.alpha.old"),
            run_record("beta-prior", "research.beta.agent"),
        ),
    )
    foo = V2HoodSnapshot(
        OWNER,
        PROJECT,
        "foo",
        "alice.athena.foo",
        ("alice.athena.foo",),
        (run_record("foo-prior", "foo.worker"),),
    )
    write_snapshot_and_manifest(repo, {"research": legacy, "foo": foo})
    original_root = snapshot_path(repo, "research").read_bytes()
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

        assert snapshot_path(repo, "research").read_bytes() == original_root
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
        assert not snapshot_path(repo, "research").exists()
        assert snapshot_path(repo, "research.alpha").is_file()
        assert snapshot_path(repo, "research.beta").is_file()
