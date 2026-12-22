"""Tests for splitting a legacy research snapshot into per-swarm shards."""

from __future__ import annotations

from pathlib import Path

import pytest

from sase.agents_sync._publication_legacy_split import split_legacy_research_snapshot
from sase.agents_sync.v2_models import (
    V2ContainerRecord,
    V2HoodSnapshot,
    V2RelationshipRecord,
    V2RelationshipTarget,
)
from tests.agents_sync._publication_hoods_helpers import (
    OWNER,
    PROJECT,
    run_record,
    write_snapshot_and_manifest,
)


def test_legacy_research_snapshot_splits_and_merges_existing_shards(
    tmp_path: Path,
) -> None:
    repo = tmp_path / "sidecar"
    repo.mkdir()
    alpha_current = run_record("alpha-current", "research.alpha--code")
    alpha_prior = run_record("alpha-prior", "research.alpha.old")
    beta = run_record("beta", "research.beta.agent")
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
    entries = write_snapshot_and_manifest(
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
        (run_record("alpha", "research.alpha--code"),),
    )
    wrong_shard = V2HoodSnapshot(
        OWNER,
        PROJECT,
        "research.alpha",
        "alice.athena.research.alpha",
        ("alice.athena.research.alpha",),
        (run_record("stray", "research.beta.stray"),),
    )
    entries = write_snapshot_and_manifest(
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
