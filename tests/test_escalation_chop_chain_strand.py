"""Chop verdicts for strand escalations, including recoveries that stood down."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

import pytest

from sase.agent.escalation_ledger import episode_key_for, incident_by_id
from sase.bead.model import Status
from tests._escalation_chop_chain_helpers import (
    INCIDENT,
    LAUNCHED_AT,
    NOW,
    PROJECT,
    incident_state,
    prepare_creator_environment,
    reconcile_incident,
)
from tests._escalation_helpers import (
    LANE,
    ORIGIN_NAME,
    launch_reserved,
    lineage_meta,
    make_member,
    rebuild_index,
    reserve_incident,
    update_json,
)
from tests._stranded_collector_helpers import epic, phase, wire_collector
from tests.monitor._fixtures import record_from_disk

BEAD = "sase-demo.1"


@pytest.fixture(autouse=True)
def _creator_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    prepare_creator_environment(monkeypatch)


def _launched_strand(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *, ended_at: float
) -> str:
    reserve_incident(
        INCIDENT,
        {
            "project": PROJECT,
            "bead_id": BEAD,
            "last_turn": ORIGIN_NAME,
            "cause": "kept",
        },
        at=LAUNCHED_AT,
        trigger="strand",
        episode_key=episode_key_for(
            trigger="strand",
            project=PROJECT,
            bead_id=BEAD,
            stranded_since=LAUNCHED_AT - 600,
        ),
    )
    name = f"escalation-{INCIDENT}"
    launch_reserved(INCIDENT, at=LAUNCHED_AT, successor=name)
    artifacts_dir = make_member(
        PROJECT,
        "20251212000100",
        name,
        done={"outcome": "completed", "finished_at": ended_at},
        escalation_lineage=lineage_meta(INCIDENT, trigger="strand"),
    )
    rebuild_index()
    monkeypatch.setattr(
        "sase.bead.store_locator.canonical_beads_dir_for_project",
        lambda _project: tmp_path / "beads",
    )
    return artifacts_dir


def _wire_leaf(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    artifacts_dir: str,
    *,
    status: Status = Status.IN_PROGRESS,
    children: tuple[Any, ...] = (),
    records: bool = True,
) -> None:
    wire_collector(
        monkeypatch,
        tmp_path,
        [phase(BEAD, assignee=f"escalation-{INCIDENT}", status=status), *children],
        [record_from_disk(artifacts_dir)] if records else [],
    )


def test_settling_strand_defers_then_forwards_as_stranded(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    artifacts_dir = _launched_strand(tmp_path, monkeypatch, ended_at=NOW - 5)
    _wire_leaf(tmp_path, monkeypatch, artifacts_dir)

    counts = reconcile_incident()
    assert incident_state()[0] == "launched"
    assert (counts.deferred, counts.reconciled, counts.forwarded) == (1, 0, 0)

    counts = reconcile_incident(now=NOW + 7_200)
    incident = incident_by_id(INCIDENT)
    assert incident is not None
    assert (incident["state"], incident["category"]) == ("forwarded", "stranded")
    assert counts.forwarded == 1


def test_strand_resolves_once_the_leaf_is_closed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    artifacts_dir = _launched_strand(tmp_path, monkeypatch, ended_at=NOW - 5)
    _wire_leaf(tmp_path, monkeypatch, artifacts_dir, status=Status.CLOSED)

    counts = reconcile_incident()

    assert incident_state()[0] == "resolved"
    assert counts.reconciled == 1


def test_delegated_and_unrecorded_strands_defer(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    artifacts_dir = _launched_strand(tmp_path, monkeypatch, ended_at=NOW - 3_000)
    _wire_leaf(
        tmp_path,
        monkeypatch,
        artifacts_dir,
        children=(epic("sase-demo.1.1", parent_id=BEAD),),
    )
    assert reconcile_incident().deferred == 1

    _wire_leaf(tmp_path, monkeypatch, artifacts_dir, records=False)
    assert reconcile_incident().deferred == 1
    assert incident_state()[0] == "launched"


# --- recoveries that stood down ---------------------------------------------


def _stand_down(artifacts_dir: str) -> None:
    update_json(Path(artifacts_dir) / "done.json", strand_stood_down=True)
    rebuild_index()


@pytest.mark.parametrize("status", [Status.CLOSED, Status.IN_PROGRESS])
def test_a_recovery_that_stood_down_resolves_its_incident_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, status: Status
) -> None:
    """The bead can still be owned, so its state must not hold the incident."""
    recovery = _launched_strand(tmp_path, monkeypatch, ended_at=NOW - 5)
    _stand_down(recovery)
    owner = make_member(PROJECT, "20251212000050", ORIGIN_NAME, pid=os.getpid())
    update_json(Path(owner) / "waiting.json", slot_requested_at="2025-12-12T00:00:50Z")
    _wire_leaf(tmp_path, monkeypatch, owner, status=status)

    assert reconcile_incident().reconciled == 1
    assert incident_state()[0] == "resolved"

    again = reconcile_incident(now=NOW + 7_200)
    assert incident_state()[0] == "resolved"
    assert (again.reconciled, again.forwarded, again.failed) == (0, 0, 0)


def test_a_failed_incident_stays_failed_after_a_stand_down(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from sase.agent.escalation_ledger import fail_incident

    recovery = _launched_strand(tmp_path, monkeypatch, ended_at=NOW - 5)
    _stand_down(recovery)
    fail_incident(INCIDENT, "successor disappeared")

    reconcile_incident()

    assert incident_state() == ("failed", "successor disappeared")


def test_another_incidents_stand_down_does_not_resolve_this_one(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    recovery = _launched_strand(tmp_path, monkeypatch, ended_at=NOW - 5)
    lineage = {**lineage_meta(INCIDENT, trigger="strand"), "incident_id": "other"}
    update_json(Path(recovery) / "agent_meta.json", escalation_lineage=lineage)
    _stand_down(recovery)
    _wire_leaf(tmp_path, monkeypatch, recovery, records=False)

    assert reconcile_incident().deferred == 1
    assert incident_state()[0] == "launched"


def test_a_later_strand_is_judged_by_the_turn_that_ran(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from sase.bead.stranded_facts import collect_stranded_work_input
    from sase.core.stranded_work_facade import reduce_stranded_work

    recovery = _launched_strand(tmp_path, monkeypatch, ended_at=NOW - 3_000)
    _stand_down(recovery)
    worker = make_member(
        PROJECT,
        "20251212000050",
        ORIGIN_NAME,
        done={"outcome": "completed", "finished_at": NOW - 3_500},
    )
    records = [record_from_disk(worker), record_from_disk(recovery)]
    wire_collector(monkeypatch, tmp_path, [phase(BEAD, assignee=LANE)], records)

    facts = collect_stranded_work_input(PROJECT, now=NOW)
    [verdict] = reduce_stranded_work(facts).verdicts

    assert verdict.state == "stranded"
    assert (verdict.last_turn, verdict.last_turn_artifact_dir) == (ORIGIN_NAME, worker)
