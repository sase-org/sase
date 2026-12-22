"""Relationship retention through scoped refresh and replay merges."""

from __future__ import annotations

import pytest

from sase.agents_sync._publication_replay_recovery_merge import (
    _merge_optional_identity,
    _merge_relationship_rows,
)
from sase.agents_sync._publication_snapshot_containers import build_relationships
from sase.agents_sync.inventory import InventoryRun, ProjectHoodInventory
from sase.agents_sync.inventory_models import InventoryRelationship
from sase.agents_sync.io import AgentsSyncFormatError
from sase.agents_sync.v2_models import (
    V2HoodSnapshot,
    V2ProjectIdentity,
    V2RelationshipRecord,
    V2RelationshipTarget,
    V2RunRecord,
)
from sase.agents_sync.v2_snapshot_io import validate_snapshot
from sase.core.agent_identity_facade import AgentOwnerIdentity

OWNER = AgentOwnerIdentity("alice", "athena")
PROJECT = V2ProjectIdentity("proj", "Project")


def _inv_run(
    source_id: str,
    local: str,
    rels: tuple[InventoryRelationship, ...] = (),
    timestamp: str | None = None,
) -> InventoryRun:
    return InventoryRun(
        source_id,
        local,
        f"alice.athena.{local}",
        "completed",
        "2026-07-23T12:00:00+00:00",
        "2026-07-23T12:01:00+00:00",
        None,
        (("model", "gpt"),),
        (),
        f"prompt for {local}\n".encode(),
        b"chat\n",
        None,
        None,
        rels,
        timestamp or source_id,
    )


def _v2_run(source_id: str, local: str) -> V2RunRecord:
    return V2RunRecord(source_id, local, f"alice.athena.{local}", "completed")


def _snapshot(
    runs: tuple[V2RunRecord, ...],
    relationships: tuple[V2RelationshipRecord, ...],
    hood: str = "research.alpha",
) -> V2HoodSnapshot:
    return V2HoodSnapshot(
        OWNER, PROJECT, hood, f"alice.athena.{hood}", (), runs, (), relationships
    )


def _refresh(
    current: tuple[InventoryRun, ...],
    previous: V2HoodSnapshot | None,
    hood: str = "research.alpha",
    retained: tuple[V2RunRecord, ...] = (),
) -> tuple[V2RelationshipRecord, ...]:
    inventory = ProjectHoodInventory(OWNER, "proj", current)
    combined = tuple(
        sorted(
            (
                *(_v2_run(run.source_run_id, run.local_name) for run in current),
                *retained,
            ),
            key=lambda item: item.source_run_id,
        )
    )
    current_ids = {run.source_run_id for run in current}
    return build_relationships(
        current, combined, inventory, OWNER, previous, current_ids
    )


def _by_kind_target(
    relationships: tuple[V2RelationshipRecord, ...],
) -> set[tuple[str, str | None]]:
    return {
        (
            item.kind,
            item.target.source_run_id or item.target.global_name,
        )
        for item in relationships
    }


def test_timestamp_only_refresh_retains_required_source_id_parent() -> None:
    previous = _snapshot(
        (
            _v2_run("run-alpha-1", "research.alpha--code"),
            _v2_run("run-beta-1", "research.alpha.beta"),
        ),
        (
            V2RelationshipRecord(
                "parent",
                "run-alpha-1",
                V2RelationshipTarget("source_run_id", source_run_id="run-beta-1"),
                True,
            ),
        ),
    )
    current = (
        _inv_run(
            "run-alpha-1",
            "research.alpha--code",
            (InventoryRelationship("parent", "20260723120000", "timestamp"),),
        ),
    )

    first = _refresh(
        current, previous, retained=(_v2_run("run-beta-1", "research.alpha.beta"),)
    )

    assert ("parent", "run-beta-1") in _by_kind_target(first)
    retained = next(item for item in first if item.kind == "parent")
    assert retained.required is True


def test_next_scoped_refresh_keeps_timestamp_retained_parent() -> None:
    beta_v2 = _v2_run("run-beta-1", "research.alpha.beta")
    previous = _snapshot(
        (_v2_run("run-alpha-1", "research.alpha--code"), beta_v2),
        (
            V2RelationshipRecord(
                "parent",
                "run-alpha-1",
                V2RelationshipTarget("source_run_id", source_run_id="run-beta-1"),
                True,
            ),
        ),
    )
    current = (
        _inv_run(
            "run-alpha-1",
            "research.alpha--code",
            (InventoryRelationship("parent", "20260723120000", "timestamp"),),
        ),
    )
    first = _refresh(current, previous, retained=(beta_v2,))
    second_previous = _snapshot(
        (_v2_run("run-alpha-1", "research.alpha--code"), beta_v2), first
    )

    second = _refresh(current, second_previous, retained=(beta_v2,))

    assert ("parent", "run-beta-1") in _by_kind_target(second)


def test_name_refresh_retains_migrated_global_parent() -> None:
    previous = _snapshot(
        (_v2_run("run-alpha-1", "research.alpha--code"),),
        (
            V2RelationshipRecord(
                "parent",
                "run-alpha-1",
                V2RelationshipTarget(
                    "global_name",
                    global_name="alice.athena.research.beta.agent",
                    owner=OWNER,
                ),
                False,
            ),
        ),
    )
    current = (
        _inv_run(
            "run-alpha-1",
            "research.alpha--code",
            (InventoryRelationship("parent", "research.beta.agent", "name"),),
        ),
    )

    first = _refresh(current, previous)
    assert ("parent", "alice.athena.research.beta.agent") in _by_kind_target(first)

    second_previous = _snapshot(
        (_v2_run("run-alpha-1", "research.alpha--code"),), first
    )
    second = _refresh(current, second_previous)
    assert ("parent", "alice.athena.research.beta.agent") in _by_kind_target(second)


def test_authoritative_replacement_suppresses_stale_fallback() -> None:
    previous = _snapshot(
        (
            _v2_run("run-alpha-1", "research.alpha--code"),
            _v2_run("run-old", "research.alpha.old"),
        ),
        (
            V2RelationshipRecord(
                "parent",
                "run-alpha-1",
                V2RelationshipTarget(
                    "global_name",
                    global_name="alice.athena.research.alpha.old",
                    owner=OWNER,
                ),
                False,
            ),
        ),
    )
    current = (
        _inv_run(
            "run-alpha-1",
            "research.alpha--code",
            (
                InventoryRelationship("parent", "research.alpha.old", "name"),
                InventoryRelationship("parent", "run-new", "source_run_id"),
            ),
        ),
        _inv_run("run-new", "research.alpha.new"),
    )

    result = _refresh(current, previous)

    parents = [item for item in result if item.kind == "parent"]
    assert len(parents) == 1
    assert parents[0].target.source_run_id == "run-new"
    assert parents[0].required is True


def test_several_timestamp_waits_retain_several_previous_waits() -> None:
    previous = _snapshot(
        (_v2_run("run-alpha-1", "research.alpha--code"),),
        (
            V2RelationshipRecord(
                "wait",
                "run-alpha-1",
                V2RelationshipTarget(
                    "global_name",
                    global_name="alice.athena.zzz.one",
                    owner=OWNER,
                ),
                False,
            ),
            V2RelationshipRecord(
                "wait",
                "run-alpha-1",
                V2RelationshipTarget(
                    "global_name",
                    global_name="alice.athena.zzz.two",
                    owner=OWNER,
                ),
                False,
            ),
        ),
    )
    current = (
        _inv_run(
            "run-alpha-1",
            "research.alpha--code",
            (
                InventoryRelationship("wait", "20260723120001", "timestamp"),
                InventoryRelationship("wait", "20260723120002", "timestamp"),
            ),
        ),
    )

    result = _refresh(current, previous)

    assert ("wait", "alice.athena.zzz.one") in _by_kind_target(result)
    assert ("wait", "alice.athena.zzz.two") in _by_kind_target(result)


def test_resolved_wait_does_not_duplicate_retained_waits() -> None:
    previous = _snapshot(
        (
            _v2_run("run-alpha-1", "research.alpha--code"),
            _v2_run("run-one", "zzz.one"),
        ),
        (
            V2RelationshipRecord(
                "wait",
                "run-alpha-1",
                V2RelationshipTarget(
                    "global_name",
                    global_name="alice.athena.zzz.one",
                    owner=OWNER,
                ),
                False,
            ),
            V2RelationshipRecord(
                "wait",
                "run-alpha-1",
                V2RelationshipTarget(
                    "global_name",
                    global_name="alice.athena.zzz.two",
                    owner=OWNER,
                ),
                False,
            ),
        ),
    )
    current = (
        _inv_run(
            "run-alpha-1",
            "research.alpha--code",
            (
                InventoryRelationship("wait", "zzz.one", "name"),
                InventoryRelationship("wait", "20260723120002", "timestamp"),
            ),
        ),
        _inv_run("run-one", "zzz.one"),
    )

    result = _refresh(current, previous, hood="research")

    waits = [item for item in result if item.kind == "wait"]
    targets = {item.target.source_run_id or item.target.global_name for item in waits}
    assert targets == {"run-one", "alice.athena.zzz.two"}


def test_workflow_and_retry_timestamp_links_are_retained() -> None:
    previous = _snapshot(
        (_v2_run("run-alpha-1", "research.alpha--code"),),
        (
            V2RelationshipRecord(
                "workflow_parent",
                "run-alpha-1",
                V2RelationshipTarget(
                    "global_name",
                    global_name="alice.athena.research.beta.agent",
                    owner=OWNER,
                ),
                False,
            ),
            V2RelationshipRecord(
                "retry",
                "run-alpha-1",
                V2RelationshipTarget(
                    "global_name",
                    global_name="alice.athena.research.gamma.agent",
                    owner=OWNER,
                ),
                False,
            ),
        ),
    )
    current = (
        _inv_run(
            "run-alpha-1",
            "research.alpha--code",
            (
                InventoryRelationship("workflow_parent", "20260723120001", "timestamp"),
                InventoryRelationship("retry", "20260723120002", "timestamp"),
            ),
        ),
    )

    result = _refresh(current, previous)

    assert ("workflow_parent", "alice.athena.research.beta.agent") in _by_kind_target(
        result
    )
    assert ("retry", "alice.athena.research.gamma.agent") in _by_kind_target(result)


def test_unresolved_optional_global_id_is_preserved_without_previous() -> None:
    current = (
        _inv_run(
            "run-alpha-1",
            "research.alpha--code",
            (
                InventoryRelationship(
                    "wait", "alice.athena.zzz.external.agent", "global_name"
                ),
            ),
        ),
    )

    result = _refresh(current, None)

    assert ("wait", "alice.athena.zzz.external.agent") in _by_kind_target(result)
    retained = next(item for item in result if item.kind == "wait")
    assert retained.target.kind == "global_name"
    assert retained.required is False


def test_unresolved_required_global_id_without_previous_is_dropped() -> None:
    current = (
        _inv_run(
            "run-alpha-1",
            "research.alpha--code",
            (
                InventoryRelationship(
                    "wait",
                    "alice.athena.zzz.external.agent",
                    "global_name",
                    True,
                ),
            ),
        ),
    )

    result = _refresh(current, None)

    assert ("wait", "alice.athena.zzz.external.agent") not in _by_kind_target(result)


def test_withheld_source_edges_are_not_retained() -> None:
    previous = _snapshot(
        (_v2_run("run-old", "research.alpha.old"),),
        (
            V2RelationshipRecord(
                "parent",
                "run-old",
                V2RelationshipTarget(
                    "global_name",
                    global_name="alice.athena.research.beta.agent",
                    owner=OWNER,
                ),
                False,
            ),
        ),
    )

    result = _refresh((), previous)

    assert result == ()


def test_duplicate_previous_and_authoritative_edges_collapse() -> None:
    target = V2RelationshipTarget(
        "global_name",
        global_name="alice.athena.research.beta.agent",
        owner=OWNER,
    )
    previous = _snapshot(
        (
            _v2_run("run-alpha-1", "research.alpha--code"),
            _v2_run("run-beta-1", "research.beta.agent"),
        ),
        (V2RelationshipRecord("parent", "run-alpha-1", target, False),),
    )
    current = (
        _inv_run(
            "run-alpha-1",
            "research.alpha--code",
            (InventoryRelationship("parent", "research.beta.agent", "name"),),
        ),
        _inv_run("run-beta-1", "research.beta.agent"),
    )

    result = _refresh(current, previous, hood="research")

    parents = [item for item in result if item.kind == "parent"]
    assert len(parents) == 1


def test_merge_relationship_rows_unions_waits_and_refuses_parent_conflicts() -> None:
    live = (
        InventoryRelationship("wait", "alice.athena.zzz.one", "global_name"),
        InventoryRelationship("parent", "run-beta-1", "source_run_id", True),
    )
    preserved = (
        InventoryRelationship("wait", "alice.athena.zzz.two", "global_name"),
        InventoryRelationship("parent", "run-beta-1", "source_run_id", True),
    )

    merged = _merge_relationship_rows(live, preserved, "alice.athena.x")

    assert (("parent", "source_run_id", "run-beta-1")) in {
        (item.kind, item.target_kind, item.target) for item in merged
    }
    assert {item.target for item in merged if item.kind == "wait"} == {
        "alice.athena.zzz.one",
        "alice.athena.zzz.two",
    }

    with pytest.raises(AgentsSyncFormatError):
        _merge_relationship_rows(
            (InventoryRelationship("parent", "run-beta-1", "source_run_id", True),),
            (InventoryRelationship("parent", "run-beta-2", "source_run_id", True),),
            "alice.athena.x",
        )


def test_merge_optional_identity_fills_and_refuses_conflicts() -> None:
    assert _merge_optional_identity(None, "sess", "run", "agent_session_name") == "sess"
    assert _merge_optional_identity("sess", None, "run", "agent_session_name") == "sess"
    assert _merge_optional_identity("sess", "sess", "run", "agent_session_name") == (
        "sess"
    )
    with pytest.raises(AgentsSyncFormatError):
        _merge_optional_identity("one", "two", "run", "agent_session_name")


def test_retained_prior_record_edges_survive_while_withheld_drop() -> None:
    previous = _snapshot(
        (
            _v2_run("run-hood", "research.alpha--code"),
            _v2_run("run-prior", "research.alpha.prior"),
            _v2_run("run-old", "research.alpha.old"),
        ),
        (
            V2RelationshipRecord(
                "parent",
                "run-prior",
                V2RelationshipTarget(
                    "global_name",
                    global_name="alice.athena.research.beta.agent",
                    owner=OWNER,
                ),
                False,
            ),
            V2RelationshipRecord(
                "parent",
                "run-old",
                V2RelationshipTarget(
                    "global_name",
                    global_name="alice.athena.research.beta.agent",
                    owner=OWNER,
                ),
                False,
            ),
        ),
    )
    current = (
        _inv_run(
            "run-hood",
            "research.alpha--code",
            (InventoryRelationship("parent", "20260723120001", "timestamp"),),
        ),
    )

    result = _refresh(
        current, previous, retained=(_v2_run("run-prior", "research.alpha.prior"),)
    )

    kinds = _by_kind_target(result)
    assert ("parent", "alice.athena.research.beta.agent") in kinds
    assert sum(1 for item in result if item.kind == "parent") == 1
    assert {item.source_run_id for item in result} == {"run-prior"}


def test_covered_targets_do_not_suppress_other_kinds_or_runs() -> None:
    target_v2 = _v2_run("run-target", "research.alpha.target")
    previous = _snapshot(
        (
            _v2_run("run-alpha-1", "research.alpha--code"),
            _v2_run("run-other", "research.alpha.other"),
            target_v2,
        ),
        (
            V2RelationshipRecord(
                "wait",
                "run-alpha-1",
                V2RelationshipTarget("source_run_id", source_run_id="run-target"),
                True,
            ),
            V2RelationshipRecord(
                "wait",
                "run-other",
                V2RelationshipTarget("source_run_id", source_run_id="run-target"),
                True,
            ),
        ),
    )
    current = (
        _inv_run(
            "run-alpha-1",
            "research.alpha--code",
            (
                InventoryRelationship("parent", "research.alpha.target", "name"),
                InventoryRelationship("wait", "20260723120001", "timestamp"),
            ),
        ),
        _inv_run(
            "run-other",
            "research.alpha.other",
            (InventoryRelationship("wait", "20260723120001", "timestamp"),),
        ),
        _inv_run("run-target", "research.alpha.target", timestamp="20260723129999"),
    )

    result = _refresh(current, previous)

    edges = {
        (item.source_run_id, item.kind, item.target.source_run_id) for item in result
    }
    assert ("run-alpha-1", "parent", "run-target") in edges
    assert ("run-alpha-1", "wait", "run-target") in edges
    assert ("run-other", "wait", "run-target") in edges


def test_timestamp_miss_withheld_source_id_target_is_dropped_and_validates() -> None:
    previous = _snapshot(
        (
            _v2_run("run-alpha-1", "research.alpha--code"),
            _v2_run("run-beta-1", "research.alpha.beta"),
        ),
        (
            V2RelationshipRecord(
                "parent",
                "run-alpha-1",
                V2RelationshipTarget("source_run_id", source_run_id="run-beta-1"),
                True,
            ),
        ),
    )
    current = (
        _inv_run(
            "run-alpha-1",
            "research.alpha--code",
            (InventoryRelationship("parent", "20260723120000", "timestamp"),),
        ),
    )

    result = _refresh(current, previous)

    assert result == ()
    validate_snapshot(
        _snapshot((_v2_run("run-alpha-1", "research.alpha--code"),), result)
    )


def test_cross_owner_external_global_name_preserves_target_owner_and_validates() -> (
    None
):
    bob = AgentOwnerIdentity("bob", "apollo")
    current = (
        _inv_run(
            "run-alpha-1",
            "research.alpha--code",
            (
                InventoryRelationship(
                    "wait",
                    "bob.apollo.research.gamma",
                    "global_name",
                    target_owner=bob,
                ),
            ),
        ),
    )

    first = _refresh(current, None)

    assert len(first) == 1
    assert first[0].target.kind == "global_name"
    assert first[0].target.global_name == "bob.apollo.research.gamma"
    assert first[0].target.owner == bob
    rebuilt = _snapshot((_v2_run("run-alpha-1", "research.alpha--code"),), first)
    validate_snapshot(rebuilt)

    # Mismatched owner in previous does not override explicit target_owner.
    stale_previous = _snapshot(
        (_v2_run("run-alpha-1", "research.alpha--code"),),
        (
            V2RelationshipRecord(
                "wait",
                "run-alpha-1",
                V2RelationshipTarget(
                    "global_name",
                    global_name="bob.apollo.research.gamma",
                    owner=OWNER,
                ),
                False,
            ),
        ),
    )
    second = _refresh(current, stale_previous)
    assert len(second) == 1
    assert second[0].target.owner == bob
    validate_snapshot(
        _snapshot((_v2_run("run-alpha-1", "research.alpha--code"),), second)
    )
