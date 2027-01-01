"""Shared incident fixtures for the escalation chop chain tests."""

from __future__ import annotations

from typing import Any

import pytest

from sase.agent.escalation_ledger import incident_by_id
from sase.scripts._escalation_chop_common import Counts
from sase.scripts._escalation_chop_reconcile import _reconcile_one
from tests._escalation_helpers import (
    ORIGIN_NAME,
    SUCCESSOR_NAME,
    launch_reserved,
    lineage_meta,
    make_member,
    rebuild_index,
    reserve_incident,
    withheld_questions,
)
from tests.monitor._fixtures import write_project_file

PROJECT = "esc-chain"
INCIDENT = "inc-chain"
LAUNCHED_AT = 1_765_500_000.0
NOW = LAUNCHED_AT + 3_600.0


def prepare_creator_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    """Drop inherited agent identity and register the test project."""
    for name in ("SASE_FINALIZER_OWNED_TURN", "SASE_ARTIFACTS_DIR", "SASE_AGENT_NAME"):
        monkeypatch.delenv(name, raising=False)
    write_project_file(PROJECT)


def launched_question(*, successor_done: dict[str, Any] | None) -> str:
    """Write an origin, its launched incident, and the first successor."""
    origin = make_member(
        PROJECT,
        "20251212000000",
        ORIGIN_NAME,
        done={"outcome": "completed"},
        role_suffix="--0",
        agent_session_role="root",
    )
    reserve_incident(
        INCIDENT,
        {
            "questions_json": withheld_questions(),
            "predecessor_artifacts_dir": origin,
        },
        at=LAUNCHED_AT,
    )
    launch_reserved(INCIDENT, at=LAUNCHED_AT)
    successor = make_member(
        PROJECT,
        "20251212000100",
        SUCCESSOR_NAME,
        done=successor_done,
        role_suffix="--esc",
        escalation_lineage=lineage_meta(INCIDENT),
        run_started_at="2025-12-12T00:01:00+00:00",
    )
    rebuild_index()
    return successor


def reconcile_incident(*, now: float = NOW) -> Counts:
    incident = incident_by_id(INCIDENT)
    assert incident is not None
    counts = Counts()
    _reconcile_one(incident, now=now, counts=counts)
    return counts


def incident_state() -> tuple[str, str | None]:
    incident = incident_by_id(INCIDENT)
    assert incident is not None
    reason = incident.get("reason")
    return str(incident["state"]), reason if isinstance(reason, str) else None
