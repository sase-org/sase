"""Agents-tab projection of escalation lineage and live incidents."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from sase.ace.tui.models.agent import Agent, AgentType
from sase.ace.tui.models._loaders._compact_meta_enrichment import (
    enrich_agent_from_compact_meta,
)
from sase.ace.tui.models._loaders._meta_enrichment_wire import (
    enrich_agent_from_meta_wire,
)
from sase.ace.tui.models.agent_escalation_presentation import (
    _plan_from_payload,
    _questions_from_payload,
    apply_escalation_ledger_presentation,
    apply_lineage_from_meta,
    escalation_chip_text,
    live_boundary_incident,
    withheld_boundary_header,
    withheld_enter_label,
)
from sase.core.agent_scan_list_wire import AgentArtifactListMetaWire
from sase.core.agent_scan_wire import AgentMetaWire


def _agent(*, name: str = "demo", session: str | None = None) -> Agent:
    return Agent(
        agent_type=AgentType.RUNNING,
        cl_name=name,
        project_file="/tmp/p.sase",
        status="RUNNING",
        start_time=datetime(2026, 12, 12, 10, 0, 0),
        agent_name=name,
        raw_suffix="20261212100000",
        agent_session=session,
    )


def _incident(
    *,
    incident_id: str = "inc-1",
    state: str = "launched",
    trigger: str = "question",
    to_rung: str = "@xlarge",
    successor: str | None = "esc-agent",
    predecessor: str = "demo",
    payload: dict[str, Any] | None = None,
    session_id: str | None = "sess-1",
) -> dict[str, Any]:
    return {
        "incident_id": incident_id,
        "state": state,
        "trigger": trigger,
        "to_rung": to_rung,
        "successor": successor,
        "predecessor": predecessor,
        "payload": (
            payload
            if payload is not None
            else {
                "questions_json": [
                    {"question": "Ship it?", "options": [{"label": "Yes"}]}
                ]
            }
        ),
        "episode_key": {"kind": "session_boundary", "session_id": session_id},
    }


def test_chip_text_from_lineage() -> None:
    assert escalation_chip_text({"to_rung": "@xlarge"}) == "⇧ ESCALATED → @xlarge"


def test_chip_text_from_launched_incident_without_lineage() -> None:
    assert (
        escalation_chip_text(incident=_incident(state="launched"))
        == "⇧ ESCALATED → @xlarge"
    )


def test_chip_text_omits_reserved_predecessor_without_lineage() -> None:
    assert (
        escalation_chip_text(incident=_incident(state="reserved", successor=None))
        is None
    )


def test_chip_text_ignores_terminal_incidents() -> None:
    assert escalation_chip_text(incident=_incident(state="cancelled")) is None


def test_questions_payload_accepts_either_shape() -> None:
    wire = _questions_from_payload(
        {"questions_json": [{"question": "A"}, "skip", {"question": "B"}]}
    )
    legacy = _questions_from_payload({"questions": [{"question": "A"}]})
    assert [item["question"] for item in wire] == ["A", "B"]
    assert [item["question"] for item in legacy] == ["A"]


def test_plan_payload_accepts_wire_and_draft_shapes() -> None:
    wire = _plan_from_payload({"plan_path": "/tmp/plan.md", "plan_tier": "tale"})
    draft = _plan_from_payload(
        {"plan_draft": {"draft_path": "/tmp/draft.md", "tier": "epic"}}
    )
    assert wire == {"path": "/tmp/plan.md", "tier": "tale"}
    assert draft == {"path": "/tmp/draft.md", "tier": "epic"}


def test_live_boundary_incident_filters_state_and_trigger() -> None:
    assert live_boundary_incident(_incident(state="launched")) is not None
    assert live_boundary_incident(_incident(state="reserved")) is not None
    assert live_boundary_incident(_incident(state="failed")) is None
    assert live_boundary_incident(_incident(trigger="stranded")) is None
    assert live_boundary_incident(_incident(trigger="voluntary")) is not None


def test_withheld_header_lists_questions_and_plan() -> None:
    questions = withheld_boundary_header(_incident()).plain
    assert "launched · question → @xlarge" in questions
    assert "1. Ship it?" in questions
    plan = withheld_boundary_header(
        _incident(
            trigger="tale_plan",
            payload={"plan_path": "/tmp/plan.md", "plan_tier": "tale"},
        )
    ).plain
    assert "Plan (tale): /tmp/plan.md" in plan
    empty_voluntary = withheld_boundary_header(
        _incident(trigger="voluntary", payload={})
    ).plain
    assert "No withheld payload" in empty_voluntary
    reasoned = withheld_boundary_header(
        _incident(trigger="voluntary", payload={"reason": "operator asked"})
    ).plain
    assert "operator asked" in reasoned


def test_withheld_enter_label_follows_voluntary_payload() -> None:
    assert (
        withheld_enter_label(_incident(trigger="question")) == "View withheld questions"
    )
    assert (
        withheld_enter_label(
            _incident(
                trigger="tale_plan",
                payload={"plan_path": "/tmp/plan.md", "plan_tier": "tale"},
            )
        )
        == "View withheld plan"
    )
    assert (
        withheld_enter_label(
            _incident(
                trigger="voluntary",
                payload={"questions_json": [{"question": "Ship it?"}]},
            )
        )
        == "View withheld questions"
    )
    assert (
        withheld_enter_label(
            _incident(
                trigger="voluntary",
                payload={"plan_path": "/tmp/plan.md", "plan_tier": "tale"},
            )
        )
        == "View withheld plan"
    )
    assert withheld_enter_label(_incident(trigger="voluntary", payload={})) == (
        "View escalation"
    )


_LINEAGE = {
    "incident_id": "inc-1",
    "trigger": "question",
    "from_rung": "@medium",
    "to_rung": "@xlarge",
    "predecessor": "demo",
}


def test_compact_and_full_wire_enrichment_copy_lineage() -> None:
    compact = _agent()
    enrich_agent_from_compact_meta(
        compact,
        AgentArtifactListMetaWire(name="esc-agent", escalation_lineage=_LINEAGE),
        None,
    )
    assert compact.escalation_lineage == _LINEAGE

    full = _agent()
    enrich_agent_from_meta_wire(
        full,
        AgentMetaWire(name="esc-agent", escalation_lineage=_LINEAGE),
        None,
    )
    assert full.escalation_lineage == _LINEAGE


def test_apply_lineage_from_already_parsed_meta() -> None:
    agent = _agent()
    apply_lineage_from_meta(
        agent,
        {
            "escalation_lineage": {
                "incident_id": "inc-1",
                "trigger": "question",
                "from_rung": "@medium",
                "to_rung": "@xlarge",
                "predecessor": "demo",
            }
        },
    )
    assert agent.escalation_lineage is not None
    assert agent.escalation_lineage["to_rung"] == "@xlarge"
    apply_lineage_from_meta(agent, {"escalation_lineage": {"to_rung": "@xlarge"}})
    assert agent.escalation_lineage["incident_id"] == "inc-1"


def test_ledger_presentation_matches_successor_predecessor_and_lineage(
    monkeypatch: Any,
) -> None:
    successor = _agent(name="esc-agent")
    predecessor = _agent(name="demo")
    reserved = _agent(name="waiting")
    lineage_row = _agent(name="other")
    lineage_row.escalation_lineage = {
        "incident_id": "inc-lineage",
        "trigger": "question",
        "from_rung": "@medium",
        "to_rung": "@xlarge",
        "predecessor": "demo",
    }
    launched = _incident()
    reserved_incident = _incident(
        incident_id="inc-reserved",
        state="reserved",
        successor=None,
        predecessor="waiting",
    )
    lineage_incident = _incident(incident_id="inc-lineage", successor="gone")
    monkeypatch.setattr(
        "sase.agent.escalation_ledger.list_active_boundary_incidents",
        lambda: [launched, reserved_incident, lineage_incident],
    )

    apply_escalation_ledger_presentation(
        [successor, predecessor, reserved, lineage_row]
    )

    assert successor.escalation_incident is not None
    assert successor.escalation_incident["incident_id"] == "inc-1"
    assert predecessor.escalation_incident is None
    assert reserved.escalation_incident is not None
    assert reserved.escalation_incident["state"] == "reserved"
    assert lineage_row.escalation_incident is not None
    assert lineage_row.escalation_incident["incident_id"] == "inc-lineage"


def test_ledger_presentation_fail_open_on_unreadable_ledger(monkeypatch: Any) -> None:
    agent = _agent()
    agent.escalation_incident = {"incident_id": "stale"}
    monkeypatch.setattr(
        "sase.agent.escalation_ledger.list_active_boundary_incidents",
        lambda: (_ for _ in ()).throw(RuntimeError("ledger missing")),
    )
    apply_escalation_ledger_presentation([agent])
    assert agent.escalation_incident is None
