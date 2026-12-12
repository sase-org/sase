"""Resolution of launched escalation incidents when a successor's turn ends."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from sase.agent.escalation_stage import maybe_resolve_escalation_incident
from sase.agent.staged_handoff import (
    STAGED_HANDOFF_FILENAME,
    build_questions_staged_record,
)
from tests._escalation_helpers import write_stage_meta


def test_maybe_resolve_skips_when_questions_staged(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    artifacts = tmp_path / "artifacts"
    artifacts.mkdir()
    write_stage_meta(artifacts)
    record = build_questions_staged_record(questions=[{"question": "Pick one"}])
    (artifacts / STAGED_HANDOFF_FILENAME).write_text(
        json.dumps(record),
        encoding="utf-8",
    )
    called: list[str] = []
    monkeypatch.setattr(
        "sase.agent._escalation_stage_lifecycle.apply_incident_event",
        lambda *a, **k: called.append("apply"),
    )
    maybe_resolve_escalation_incident(str(artifacts))
    assert called == []


def test_maybe_resolve_launched_incident(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    artifacts = tmp_path / "artifacts"
    artifacts.mkdir()
    write_stage_meta(
        artifacts,
        escalation_lineage={
            "incident_id": "inc-1",
            "trigger": "question",
            "from_rung": "@medium",
            "to_rung": "@xlarge",
            "predecessor": "sess--code",
        },
    )
    launched = {
        "incident_id": "inc-1",
        "state": "launched",
        "episode_key": {"kind": "session_boundary", "session_id": "sess"},
    }
    events: list[dict[str, object]] = []
    monkeypatch.setattr(
        "sase.agent._escalation_stage_lifecycle.incident_by_id", lambda _iid: launched
    )
    monkeypatch.setattr(
        "sase.agent._escalation_stage_lifecycle.apply_incident_event",
        lambda event, current=None: (
            events.append(dict(event)) or {"incident": launched}
        ),
    )
    maybe_resolve_escalation_incident(str(artifacts))
    assert events[0]["event"] == "resolve"
    assert events[0]["incident_id"] == "inc-1"


def test_maybe_resolve_does_not_guess_from_session(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    artifacts = tmp_path / "artifacts"
    artifacts.mkdir()
    write_stage_meta(artifacts)
    events: list[dict[str, object]] = []
    monkeypatch.setattr(
        "sase.agent._escalation_stage_lifecycle.incident_by_id",
        lambda _iid: pytest.fail("resolution must use explicit escalation lineage"),
    )
    monkeypatch.setattr(
        "sase.agent._escalation_stage_lifecycle.apply_incident_event",
        lambda event, current=None: events.append(dict(event)),
    )

    maybe_resolve_escalation_incident(str(artifacts))

    assert events == []


def test_maybe_resolve_leaves_strand_outcomes_to_reconciliation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    artifacts = tmp_path / "artifacts"
    artifacts.mkdir()
    write_stage_meta(
        artifacts,
        escalation_lineage={
            "incident_id": "strand-1",
            "trigger": "strand",
            "from_rung": "@medium",
            "to_rung": "@xlarge",
            "predecessor": "sess--code",
        },
    )
    monkeypatch.setattr(
        "sase.agent._escalation_stage_lifecycle.incident_by_id",
        lambda _iid: {
            "incident_id": "strand-1",
            "trigger": "strand",
            "state": "launched",
        },
    )
    monkeypatch.setattr(
        "sase.agent._escalation_stage_lifecycle.apply_incident_event",
        lambda *_a, **_k: pytest.fail("strand state is settled by the chop"),
    )

    maybe_resolve_escalation_incident(str(artifacts))
