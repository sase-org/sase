"""Tests that PublicationDrainTimedOut propagates through inventory layers."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest

from sase._interruptions import PublicationDrainTimedOut
from sase.agents_sync import (
    inventory,
    inventory_models,
    inventory_scope,
    inventory_sources,
)
from sase.agents_sync.inventory_history import (
    HistoricalAssociations,
    InventoryLaneCommitHistory,
)
from sase.agents_sync.inventory_models import ProjectHoodInventory
from sase.agents_sync.models import CommitRecord
from sase.core.agent_identity_facade import AgentIdentitySnapshot, AgentOwnerIdentity
from tests.agents_sync.inventory_fixtures import make_target

_OWNER = AgentOwnerIdentity("alice", "athena")
_IDENTITY = AgentIdentitySnapshot(_OWNER)


def test_inventory_scope_and_models_propagate_drain_timeout(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    target = make_target(tmp_path)
    inventory_scope._cached_publication_hood.cache_clear()

    def raise_timeout(*_args: object, **_kwargs: object) -> str:
        raise PublicationDrainTimedOut("drain alarm fired")

    with monkeypatch.context() as patch:
        patch.setattr(inventory_scope, "publication_hood", raise_timeout)
        with pytest.raises(PublicationDrainTimedOut):
            inventory_scope.filter_historical_associations(
                HistoricalAssociations(
                    {"research.9o.timeout_case": (CommitRecord("a" * 40, "s", 1),)},
                    (),
                ),
                {"research.9o"},
                _IDENTITY,
            )

    with monkeypatch.context() as patch:
        patch.setattr(inventory_scope, "canonical_local_name", raise_timeout)
        with pytest.raises(PublicationDrainTimedOut):
            inventory_scope.dismissed_payload_in_requested_hoods(
                {"agent_name": "research.9o.a"}, {"research.9o"}, _IDENTITY
            )
        with pytest.raises(PublicationDrainTimedOut):
            inventory_scope.dismissed_summary_in_requested_hoods(
                SimpleNamespace(
                    agent_name="research.9o.a", cl_name=None, agent_session=None
                ),
                {"research.9o"},
                _IDENTITY,
            )

    index_path = tmp_path / "agent-artifacts.sqlite"
    index_path.touch()
    monkeypatch.setattr(inventory_sources, "sase_projects_dir", lambda: tmp_path)
    monkeypatch.setattr(
        inventory_sources,
        "default_agent_artifact_index_path",
        lambda: index_path,
    )
    monkeypatch.setattr(inventory_sources, "query_agent_artifact_index", raise_timeout)
    with pytest.raises(PublicationDrainTimedOut):
        inventory_sources.indexed_records(
            target, identity=_IDENTITY, requested_hoods=frozenset({"research.9o"})
        )

    monkeypatch.setattr(
        inventory_sources, "load_dismissed_bundle_summaries", raise_timeout
    )
    with pytest.raises(PublicationDrainTimedOut):
        inventory_sources.dismissed_records(
            target, identity=_IDENTITY, requested_hoods=frozenset({"research.9o"})
        )

    run = inventory.InventoryRun(
        "r1",
        "research.9o.sess--code",
        "alice.athena.research.9o.sess--code",
        "completed",
        None,
        None,
        None,
        (),
        (CommitRecord("a" * 40, "s", 1),),
        None,
        None,
        "research.9o.sess",
        None,
        (),
        "20261218000000",
    )
    lane = InventoryLaneCommitHistory(
        "research.9o.sess", True, (CommitRecord("b" * 40, "lane", 2),)
    )
    model = ProjectHoodInventory(_OWNER, "proj", (run,), lane_commits=(lane,))
    with monkeypatch.context() as patch:
        patch.setattr(inventory_models, "publication_hood", raise_timeout)
        with pytest.raises(PublicationDrainTimedOut):
            model.hood_runs("research.9o")
        with pytest.raises(PublicationDrainTimedOut):
            model.eligible_hoods()
        with pytest.raises(PublicationDrainTimedOut):
            model.agent_session_lane_commits("research.9o")
    with monkeypatch.context() as patch:
        patch.setattr(inventory_models, "parse_agent_session_name", raise_timeout)
        with pytest.raises(PublicationDrainTimedOut):
            model.eligible_hoods()
