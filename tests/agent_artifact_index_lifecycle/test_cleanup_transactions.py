"""The four kill and dismiss transactions against real stores."""

from __future__ import annotations

from typing import Any

import pytest

import sase.core.agent_artifact_index_lifecycle as lifecycle
from sase.ace.dismissed_agents import add_dismissed_agents, load_dismissed_agents
from sase.ace.tui.actions.agents import _kill_transactions
from sase.ace.tui.actions.agents._kill_termination import Survivor
from sase.ace.tui.actions.cleanup_payload import json_identities, serialize_agent
from sase.ace.tui.models.agent import Agent
from sase.agent._user_kill_tree import gate_protected_result
from sase.agent.launch_timing import LaunchTimingRecorder
from sase.ops.commands._agent_cleanup import apply_cleanup_payload_for_result
from tests._dismissed_agents_helpers import make_agent

from .helpers import DismissalStores, forbid, identity

ROOT, TURN = "20261201090000", "20261201090100"
OLD_ROOT, OLD_TURN = "20261201080000", "20261201080100"
BUNDLED, GATED = "20261201090200", "20261201090300"

# Work that follows the archive's size instead of the cleanup's.
_WHOLE_ARCHIVE_WORK = (
    "_sync_projection",
    "verify_dismissed_bundle_source",
    "read_dismissed_projection_inputs",
    "terminalize_stale_active_agent_artifact_index_rows",
)
_KILLS = ("single_kill", "bulk_kill")
_TRANSACTIONS = (*_KILLS, "single_dismiss", "bulk_dismiss")


@pytest.fixture
def stores(stores: DismissalStores, monkeypatch: pytest.MonkeyPatch) -> DismissalStores:
    """A verified index with a bundle-only row and an earlier backfilled turn."""
    monkeypatch.setenv("SASE_HOME", str(stores.root))
    stores.add_artifact("root", ROOT, agent_session="root")
    stores.add_artifact("turn", TURN, agent_session="root", parent_timestamp=ROOT)
    stores.add_artifact("old", OLD_ROOT, agent_session="old")
    stores.add_artifact(
        "old-turn", OLD_TURN, agent_session="old", parent_timestamp=OLD_ROOT
    )
    stores.add_artifact("bundled", BUNDLED)
    stores.add_artifact("gated", GATED)
    stores.add_bundle("bundled", BUNDLED)
    stores.build_index()
    add_dismissed_agents({identity("old", OLD_ROOT)})
    assert stores.full_sync().synced
    assert stores.visible() == {ROOT, TURN, GATED}
    return stores


def _agent(stores: DismissalStores, name: str, suffix: str) -> Agent:
    agent = make_agent(cl_name=name, raw_suffix=suffix)
    agent.artifacts_dir = str(
        stores.projects / "proj" / "artifacts" / "ace-run" / suffix
    )
    return agent


def _payload(stores: DismissalStores, transaction: str) -> dict[str, Any]:
    """One cleanup of *root*; a kill also names a gate-protected agent."""
    root = serialize_agent(_agent(stores, "root", ROOT))
    gated = serialize_agent(_agent(stores, "gated", GATED))
    kill = transaction in _KILLS
    added = [identity("root", ROOT), *([identity("gated", GATED)] if kill else [])]
    return {
        "transaction": transaction,
        "added_identities": json_identities(added),
        "agent": root,
        "agents": [root],
        "agents_with_children": [root, gated],
        "related_agents": [root, gated],
        "kill_items": [
            {"agent": row, "kind": "running", "identities": []} for row in (root, gated)
        ],
    }


@pytest.fixture
def protected_gate(stores: DismissalStores, monkeypatch: pytest.MonkeyPatch) -> None:
    survivor = Survivor(
        _agent(stores, "gated", GATED), gate_protected_result(4242, marker_path=None)
    )
    monkeypatch.setattr(_kill_transactions, "terminate_agents", lambda _a: [survivor])


@pytest.mark.usefixtures("protected_gate")
@pytest.mark.parametrize("transaction", _TRANSACTIONS)
def test_cleanup_costs_only_its_own_batch(
    stores: DismissalStores, monkeypatch: pytest.MonkeyPatch, transaction: str
) -> None:
    rows = stores.row_count()
    # Recorded rather than raised: a bulk kill swallows errors from the sync.
    whole_archive_work: list[str] = []
    with monkeypatch.context() as patched:
        for name in _WHOLE_ARCHIVE_WORK:
            original = getattr(lifecycle, name)

            def counted(
                *args: Any, _name: str = name, _original: Any = original, **kwargs: Any
            ) -> Any:
                whole_archive_work.append(_name)
                return _original(*args, **kwargs)

            patched.setattr(lifecycle, name, counted)
        success, message, _result = apply_cleanup_payload_for_result(
            _payload(stores, transaction)
        )

    assert success, message
    assert whole_archive_work == []
    # The new root and its older dead turn are hidden, the bundle-only and
    # earlier backfilled rows stay hidden, and the protected agent is visible.
    assert stores.visible() == {GATED}
    assert stores.row_count() == rows + 2
    assert load_dismissed_agents() == {
        identity("old", OLD_ROOT),
        identity("root", ROOT),
    }

    assert stores.full_sync().synced
    assert stores.visible() == {GATED}


@pytest.mark.usefixtures("protected_gate")
@pytest.mark.parametrize("transaction", _TRANSACTIONS)
@pytest.mark.parametrize("raises", [False, True])
def test_a_failed_index_update_fails_only_the_cleanups_that_report_it(
    stores: DismissalStores,
    monkeypatch: pytest.MonkeyPatch,
    transaction: str,
    raises: bool,
) -> None:
    def fail(**_kwargs: object) -> lifecycle.DismissedProjectionSyncReport:
        if raises:
            raise RuntimeError("index exploded")
        return lifecycle.DismissedProjectionSyncReport(synced=False)

    for module in ("_killing", "_dismissing"):
        monkeypatch.setattr(
            f"sase.ace.tui.actions.agents.{module}"
            ".update_dismissed_agent_artifact_index",
            fail,
        )

    success, _message, _result = apply_cleanup_payload_for_result(
        _payload(stores, transaction)
    )

    # Kills ignore a false result, and a bulk kill also ignores an exception.
    assert success is (
        transaction == "bulk_kill" or (transaction == "single_kill" and not raises)
    )
    assert identity("root", ROOT) in load_dismissed_agents()


@pytest.mark.usefixtures("protected_gate")
@pytest.mark.parametrize("transaction", _TRANSACTIONS)
def test_cleanup_records_its_stages(
    stores: DismissalStores, monkeypatch: pytest.MonkeyPatch, transaction: str
) -> None:
    records: list[dict[str, Any]] = []
    monkeypatch.setattr("sase.logs.log_tui_launch_timing", records.append)

    with LaunchTimingRecorder("agent_cleanup", durable=True):
        assert apply_cleanup_payload_for_result(_payload(stores, transaction))[0]

    stages = [row["stage"] for row in records[-1]["stages"]]
    assert {
        "load",
        "dismissed_index",
        "artifact_index",
        "notifications",
        "side_effects",
    } <= set(stages)
    # Kills publish before they delete artifacts, dismissals after.
    kill = transaction in _KILLS
    assert (stages.index("artifact_index") < stages.index("side_effects")) is kill


def test_maintenance_alone_leaves_the_projection_untouched(
    stores: DismissalStores, monkeypatch: pytest.MonkeyPatch
) -> None:
    proof = stores.proof()
    runs: list[object] = []
    original = lifecycle.terminalize_stale_active_agent_artifact_index_rows

    def counted(*args: Any, **kwargs: Any) -> Any:
        runs.append(args)
        return original(*args, **kwargs)

    with monkeypatch.context() as patched:
        patched.setattr(
            lifecycle, "terminalize_stale_active_agent_artifact_index_rows", counted
        )
        forbid(patched, "update_agent_artifact_index_dismissals")
        forbid(patched, "verify_dismissed_bundle_source")
        report = lifecycle.maintain_agent_artifact_index_active_tier()

    assert report.synced and len(runs) == 1
    assert stores.proof() == proof


def test_maintenance_of_a_missing_index_does_nothing(stores: DismissalStores) -> None:
    missing = stores.root / "elsewhere.sqlite"

    report = lifecycle.maintain_agent_artifact_index_active_tier(index_path=missing)

    assert not report.synced
    assert not missing.exists()
