"""Publication-hood routing, membership, and requested-hood selection tests."""

from __future__ import annotations

from pathlib import Path

from sase.agents_sync.inventory import InventoryRun, ProjectHoodInventory
from sase.agents_sync.models import ProjectTarget
from sase.agents_sync.publication import reconcile_agent_hoods
from sase.agents_sync.publication_hoods import in_publication_hood, publication_hood
from sase.core.agent_identity_facade import AgentIdentitySnapshot
from tests.agents_sync._publication_hoods_helpers import OWNER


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
