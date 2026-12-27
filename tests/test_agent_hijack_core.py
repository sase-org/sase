"""Tests for the thin Rust-backed Agent Hijack wrappers and wire parsing."""

from __future__ import annotations

from typing import Any

import pytest

from sase.agent.hijack.core import (
    assemble_hijack_recovery_preview,
    advance_agent_hijack_record,
    agent_hijack_decide,
    agent_hijack_eligibility,
    agent_hijack_eligibility_wire_schema_version,
    agent_hijack_select_occupant,
    agent_hijack_status_for_done_marker,
    agent_hijack_wire_schema_version,
    hijack_recovery_preview_wire_schema_version,
    hijack_recovery_reconcile,
    hijack_recovery_reconcile_wire_schema_version,
    hijack_recovery_execution_wire_schema_version,
    hijack_recovery_effective_target,
    hijack_recovery_validate_execution,
)
from sase.core.agent_auto_restart_wire import AgentRecoveryWire
from sase.core.agent_scan_wire_conversion import _done_marker_from_dict
from tests._rust_extension_module_helpers import install_fake_rust_extension


def test_hijack_wrappers_call_the_registered_bindings(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[tuple[str, tuple[object, ...]]] = []

    def version() -> int:
        calls.append(("version", ()))
        return 1

    def eligibility(facts: dict[str, Any]) -> dict[str, Any]:
        calls.append(("eligibility", (facts,)))
        return {"schema_version": 1, "eligible": True, "code": None, "message": None}

    def advance(record: dict[str, Any], event: dict[str, Any]) -> dict[str, Any]:
        calls.append(("advance", (record, event)))
        return {**record, "state": "stopping", "revision": 1}

    def status(outcome: str | None, recovery: dict[str, Any] | None) -> str | None:
        calls.append(("status", (outcome, recovery)))
        return "ESCALATED"

    install_fake_rust_extension(
        monkeypatch,
        agent_hijack_wire_schema_version=version,
        agent_hijack_eligibility=eligibility,
        advance_agent_hijack_record=advance,
        agent_hijack_status_for_done_marker=status,
    )

    assert agent_hijack_wire_schema_version() == 1
    facts = {"schema_version": 1, "status": "RUNNING"}
    assert agent_hijack_eligibility(facts)["eligible"] is True
    record = {"schema_version": 1, "state": "requested"}
    event = {"event": "begin_stop"}
    assert advance_agent_hijack_record(record, event)["state"] == "stopping"
    recovery = AgentRecoveryWire(state="resolved", kind="hijack", model_changed=True)
    assert agent_hijack_status_for_done_marker("hijacked", recovery) == "ESCALATED"
    assert calls[-1] == (
        "status",
        (
            "hijacked",
            {
                "state": "resolved",
                "reason": None,
                "reason_text": None,
                "requested_at": None,
                "updated_at": None,
                "episode_id": None,
                "ledger_key": None,
                "kind": "hijack",
                "hijack_id": None,
                "action": None,
                "successor": None,
                "model_changed": True,
                "origin": None,
                "restart_id": None,
            },
        ),
    )


def test_decide_and_occupant_wrappers_call_the_registered_bindings(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[tuple[str, tuple[object, ...]]] = []

    def eligibility_version() -> int:
        calls.append(("eligibility_version", ()))
        return 2

    def decide(facts: dict[str, Any]) -> dict[str, Any]:
        calls.append(("decide", (facts,)))
        return {
            "schema_version": 2,
            "mode": "immediate",
            "eligible": True,
            "code": None,
            "message": None,
            "next_action": None,
            "redirect_op": None,
            "adapter": "llm",
        }

    def select_occupant(request: dict[str, Any]) -> dict[str, Any]:
        calls.append(("select_occupant", (request,)))
        return {
            "schema_version": 2,
            "selected_index": 1,
            "reason": "s.t.2 holds the workspace claim",
        }

    install_fake_rust_extension(
        monkeypatch,
        agent_hijack_eligibility_wire_schema_version=eligibility_version,
        agent_hijack_decide=decide,
        agent_hijack_select_occupant=select_occupant,
    )

    assert agent_hijack_eligibility_wire_schema_version() == 2
    facts = {"schema_version": 2, "occupying_kind": "llm", "status": "RUNNING"}
    decision = agent_hijack_decide(facts)
    assert decision["mode"] == "immediate"
    assert decision["adapter"] == "llm"
    request = {
        "schema_version": 2,
        "members": [{"name": "s.t.1", "order": 1}, {"name": "s.t.2", "order": 2}],
    }
    selection = agent_hijack_select_occupant(request)
    assert selection["selected_index"] == 1
    assert "s.t.2" in str(selection["reason"])
    assert calls == [
        ("eligibility_version", ()),
        ("decide", (facts,)),
        ("select_occupant", (request,)),
    ]


def test_recovery_preview_and_reconcile_wrappers_call_bindings(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[tuple[str, object]] = []

    def preview_version() -> int:
        calls.append(("preview_version", ()))
        return 1

    def preview(request: dict[str, Any]) -> dict[str, Any]:
        calls.append(("preview", request))
        return {
            "schema_version": 1,
            "hijack_id": request["hijack_id"],
            "revision": 4,
            "default_action": "escalate",
            "actions": [],
        }

    def reconcile_version() -> int:
        calls.append(("reconcile_version", ()))
        return 1

    def reconcile(record: dict[str, Any], facts: dict[str, Any]) -> dict[str, Any]:
        calls.append(("reconcile", (record, facts)))
        return {
            "schema_version": 1,
            "outcome": "keep_resolving",
            "code": "live_resolver",
            "message": "live",
            "successor_name": "agent.2",
            "launch_identity": None,
        }

    install_fake_rust_extension(
        monkeypatch,
        hijack_recovery_preview_wire_schema_version=preview_version,
        hijack_recovery_preview=preview,
        hijack_recovery_reconcile_wire_schema_version=reconcile_version,
        hijack_recovery_reconcile=reconcile,
    )

    request = {"schema_version": 1, "hijack_id": "h-1", "state": "held"}
    facts = {"schema_version": 1, "successor": {"kind": "absent"}}
    record = {"schema_version": 1, "state": "resolving"}
    assert hijack_recovery_preview_wire_schema_version() == 1
    assert assemble_hijack_recovery_preview(request)["default_action"] == "escalate"
    assert hijack_recovery_reconcile_wire_schema_version() == 1
    assert hijack_recovery_reconcile(record, facts)["outcome"] == "keep_resolving"
    assert ("preview", request) in calls
    assert ("reconcile", (record, facts)) in calls


def test_recovery_execution_wrappers_call_registered_bindings(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[tuple[str, tuple[object, ...]]] = []

    def version() -> int:
        calls.append(("execution_version", ()))
        return 1

    def effective_target(request: dict[str, Any]) -> dict[str, Any]:
        calls.append(("effective_target", (request,)))
        return {
            "schema_version": 1,
            "action": request["action"],
            "concrete_target": "claude/sonnet@xhigh",
            "model_changed": True,
        }

    def validate_execution(
        record: dict[str, Any], target: str, facts: dict[str, Any]
    ) -> dict[str, Any]:
        calls.append(("validate_execution", (record, target, facts)))
        return {
            "schema_version": 1,
            "outcome": "proceed",
            "mode": "dispatch",
            "code": "dispatch_ready",
            "message": "ready",
        }

    install_fake_rust_extension(
        monkeypatch,
        hijack_recovery_execution_wire_schema_version=version,
        hijack_recovery_effective_target=effective_target,
        hijack_recovery_validate_execution=validate_execution,
    )

    request = {"schema_version": 1, "action": "instruct"}
    record = {"schema_version": 1, "state": "resolving"}
    facts = {"schema_version": 1, "resolver_identity_matches": True}
    assert hijack_recovery_execution_wire_schema_version() == 1
    assert hijack_recovery_effective_target(request)["concrete_target"] == (
        "claude/sonnet@xhigh"
    )
    assert (
        hijack_recovery_validate_execution(record, "claude/sonnet@xhigh", facts)[
            "outcome"
        ]
        == "proceed"
    )
    assert calls == [
        ("execution_version", ()),
        ("effective_target", (request,)),
        (
            "validate_execution",
            (record, "claude/sonnet@xhigh", facts),
        ),
    ]


def test_scan_wire_preserves_hijack_recovery_fields() -> None:
    done = _done_marker_from_dict(
        {
            "outcome": "hijacked",
            "recovery": {
                "state": "resolved",
                "kind": "hijack",
                "hijack_id": "h-1",
                "action": "escalate",
                "successor": "agent.2",
                "model_changed": True,
            },
        }
    )
    assert done.recovery is not None
    assert done.recovery.kind == "hijack"
    assert done.recovery.hijack_id == "h-1"
    assert done.recovery.model_changed is True
