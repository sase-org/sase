"""Commit-publication transaction tests for research-root migrations."""

from __future__ import annotations

from pathlib import Path

import pytest

from sase.agents_sync._commit_publication_transaction_steps import prepare_publications
from sase.agents_sync._commit_publication_transaction_types import (
    PublicationTransactionHooks,
)
from sase.agents_sync.git import run_git
from sase.agents_sync.inventory import ProjectHoodInventory
from sase.agents_sync.io import AgentsSyncRepositoryFormatError
from sase.agents_sync.publication_outbox import AgentPublicationOutboxItem
from sase.agents_sync.publication import publish_agent_hood
from sase.agents_sync.v2_io import owner_manifest_path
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
        (run_record("legacy", "research.alpha--code"),),
    )
    write_snapshot_and_manifest(repo, {"research": legacy})
    original_snapshot = snapshot_path(repo, "research").read_bytes()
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
    assert snapshot_path(repo, "research").read_bytes() == original_snapshot
    assert (repo / owner_manifest_path(OWNER)).read_bytes() == original_manifest
    assert not snapshot_path(repo, "research.alpha").exists()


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
            run_record("alpha-prior", "research.alpha.old"),
            run_record("gamma-prior", "research.gamma.old"),
        ),
    )
    write_snapshot_and_manifest(repo, {"research": legacy})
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
    assert not snapshot_path(repo, "research").exists()
    assert snapshot_path(repo, "research.alpha").is_file()
    assert snapshot_path(repo, "research.beta").is_file()
    assert snapshot_path(repo, "research.gamma").is_file()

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
        for run in v2_io.read_hood_snapshot(snapshot_path(repo, "research.alpha")).runs
    }
    assert alpha_runs == {"research.alpha.old", "research.alpha--code"}
    beta_runs = {
        run.local_name
        for run in v2_io.read_hood_snapshot(snapshot_path(repo, "research.beta")).runs
    }
    assert beta_runs == {"research.beta.worker"}
