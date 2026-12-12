"""Replay-safe durable launcher tests for strand escalation."""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from sase.agent.strand_escalation_launch import (
    ESCALATION_LINEAGE_ENV,
    _build_strand_escalation_prompt,
    already_escalated_reason,
    launch_strand_escalation,
)


def test_already_escalated_reason_is_stable() -> None:
    assert already_escalated_reason("@xlarge") == "already escalated to @xlarge"


def test_prompt_pins_the_concrete_floor_model() -> None:
    prompt = _build_strand_escalation_prompt(
        leaf_id="sase-1x4.6",
        last_turn="agent-a",
        cause="kept",
        concrete_model="claude/opus@xhigh",
    )

    assert prompt.startswith("%model:claude/opus@xhigh ")
    assert "%id(bead=sase-1x4.6)" in prompt
    assert "#fork:agent-a" in prompt


def test_launcher_submits_stable_custodied_proc_with_lineage(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import sase.dev_update.code_swap_lock as code_swap_lock
    import sase.workspace_provider.lease as lease_module

    lease = SimpleNamespace(checkout_dir=Path("/workspace/project"))
    captured: dict[str, object] = {}
    monkeypatch.setattr(
        code_swap_lock,
        "guarded_exec_argv",
        lambda argv: ["guarded", *argv],
    )
    monkeypatch.setattr(
        lease_module,
        "acquire_operational_lease",
        lambda project, **kwargs: (
            captured.update({"project": project, "lease_kwargs": kwargs}) or lease
        ),
    )
    monkeypatch.setattr(
        lease_module,
        "submit_via_lease",
        lambda request, actual_lease: (
            captured.update({"request": request, "submitted_lease": actual_lease})
            or SimpleNamespace(proc_id="escalation-strand-inc-42")
        ),
    )

    proc = launch_strand_escalation(
        "sase",
        "sase-1x4.6",
        incident={
            "incident_id": "inc-42",
            "trigger": "strand",
            "from_rung": "@medium",
            "to_rung": "@xlarge",
            "concrete": "claude/opus@xhigh",
            "predecessor": "agent-a",
        },
        last_turn="agent-a",
        cause="kept",
    )

    request = captured["request"]
    assert proc.proc_id == "escalation-strand-inc-42"
    assert captured["project"] == "sase"
    assert captured["lease_kwargs"] == {
        "workflow": "escalation-strand",
        "holder": "escalation-strand:inc-42",
    }
    assert captured["submitted_lease"] is lease
    assert request.proc_id == "escalation-strand-inc-42"
    assert request.request_fingerprint == "escalation-strand:inc-42"
    assert request.cwd == "/workspace/project"
    assert request.argv[0] == "guarded"
    assert request.env["SASE_AGENT_PLANNED_NAME"] == "escalation-inc-42"
    assert json.loads(request.env[ESCALATION_LINEAGE_ENV]) == {
        "incident_id": "inc-42",
        "trigger": "strand",
        "from_rung": "@medium",
        "to_rung": "@xlarge",
        "predecessor": "agent-a",
    }
