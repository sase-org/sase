"""Escalation chop reconciliation of reserved, never-adopted incidents."""

from __future__ import annotations

import pytest

import sase.scripts._escalation_chop_reconcile as reconcile_mod
import sase.scripts._escalation_chop_reserved as reserved_mod
import sase.scripts._escalation_chop_transitions as transitions_mod
from sase.scripts._escalation_chop_common import Counts


def _reserved_incident() -> dict[str, object]:
    return {
        "incident_id": "inc-reserved",
        "trigger": "question",
        "state": "reserved",
        "successor": "",
        "predecessor": "demo",
        "staged_identity": "staged-1",
        "updated_at": "2026-01-01T00:00:00+00:00",
        "payload": {
            "questions_json": [{"question": "Ship it?"}],
            "predecessor_artifacts_dir": "/tmp/predecessor",
        },
    }


def test_reconcile_reserved_never_adopted_fail_variant(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    incident = _reserved_incident()
    monkeypatch.setattr(
        reserved_mod, "find_named_agent", lambda *_args, **_kwargs: None
    )
    monkeypatch.setattr(reserved_mod, "_predecessor_turn_ended", lambda _dir: True)
    monkeypatch.setattr(reserved_mod, "_staged_still_carries", lambda _dir, _inc: False)
    monkeypatch.setattr(
        reserved_mod,
        "_reserved_settle_reason",
        lambda _dir: ("escalation never adopted", False),
    )
    transitions: list[tuple[str, str]] = []
    monkeypatch.setattr(
        transitions_mod,
        "fail_incident",
        lambda incident_id, reason: (
            transitions.append((incident_id, reason))
            or {"incident": {**incident, "state": "failed"}}
        ),
    )
    monkeypatch.setattr(
        reconcile_mod, "boundary_was_published", lambda _incident_id: False
    )
    monkeypatch.setattr(
        transitions_mod, "publish_boundary", lambda _incident, *, now: True
    )

    counts = Counts()
    assert (
        reconcile_mod._reconcile_one(incident, now=1_800_000_000.0, counts=counts)
        is False
    )
    assert transitions == [("inc-reserved", "escalation never adopted")]
    assert counts.failed == 1
    assert counts.cancelled == 0
    assert counts.errors == 0
    assert counts.boundaries == 1


def test_reconcile_reserved_never_adopted_cancel_variant(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    incident = _reserved_incident()
    monkeypatch.setattr(
        reserved_mod, "find_named_agent", lambda *_args, **_kwargs: None
    )
    monkeypatch.setattr(reserved_mod, "_predecessor_turn_ended", lambda _dir: True)
    monkeypatch.setattr(reserved_mod, "_staged_still_carries", lambda _dir, _inc: False)
    monkeypatch.setattr(
        reserved_mod,
        "_reserved_settle_reason",
        lambda _dir: ("escalation stopped", True),
    )
    cancelled: list[tuple[str, str]] = []
    monkeypatch.setattr(
        transitions_mod,
        "cancel_incident",
        lambda incident_id, reason: (
            cancelled.append((incident_id, reason))
            or {"incident": {**incident, "state": "cancelled"}}
        ),
    )
    monkeypatch.setattr(
        reconcile_mod, "boundary_was_published", lambda _incident_id: False
    )
    monkeypatch.setattr(
        transitions_mod, "publish_boundary", lambda _incident, *, now: True
    )

    counts = Counts()
    assert (
        reconcile_mod._reconcile_one(incident, now=1_800_000_000.0, counts=counts)
        is False
    )
    assert cancelled == [("inc-reserved", "escalation stopped")]
    assert counts.cancelled == 1
    assert counts.failed == 0
    assert counts.errors == 0


def test_reconcile_reserved_defers_while_staged_carries_incident(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    incident = _reserved_incident()
    monkeypatch.setattr(
        reserved_mod, "find_named_agent", lambda *_args, **_kwargs: None
    )
    monkeypatch.setattr(reserved_mod, "_predecessor_turn_ended", lambda _dir: True)
    monkeypatch.setattr(reserved_mod, "_staged_still_carries", lambda _dir, _inc: True)

    counts = Counts()
    assert (
        reconcile_mod._reconcile_one(incident, now=1_800_000_000.0, counts=counts)
        is False
    )
    assert counts.deferred == 1
    assert counts.failed == 0
    assert counts.cancelled == 0
