"""Tests for phase proposal-gates-autonomy (sase-208.4).

Covers Layer-2 legend ``research:`` host checks, the legend nesting ban
and ``legend_plan`` escalation routing, shared EpicApproval gate transport
with strict ``authored_tier`` pinning, and the non-XL child-epic human
review hold.
"""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import pytest

LEGEND_PLAN = """---
tier: legend
title: T
goal: G
research:
  - docs/r.md
phases:
  - id: a
    title: A
    size: xlarge
    description: a scope
    depends_on: []
  - id: b
    title: B
    size: xlarge
    description: b scope
    depends_on: []
---
body
"""


def _legend_validation(research_entry: str = "docs/r.md"):
    from sase.sdd.plan_validate import validate_plan

    return validate_plan(LEGEND_PLAN.replace("docs/r.md", research_entry), "legend")


def _git_repo(root: Path, *, dirty: tuple[str, ...] = ()) -> Path:
    import subprocess

    (root / "docs").mkdir(parents=True, exist_ok=True)
    (root / "docs" / "r.md").write_text("real research\n", encoding="utf-8")
    subprocess.run(["git", "init", "-q", str(root)], check=True)
    subprocess.run(["git", "config", "user.email", "t@t"], cwd=root, check=True)
    subprocess.run(["git", "config", "user.name", "t"], cwd=root, check=True)
    subprocess.run(["git", "add", "-A"], cwd=root, check=True)
    subprocess.run(["git", "commit", "-qm", "init"], cwd=root, check=True)
    for name in dirty:
        (root / name).write_text("changed\n", encoding="utf-8")
    return root


# --- 4.1 Layer-2 research host checks -------------------------------------


def test_research_host_skips_non_legend_tiers() -> None:
    from sase.sdd.plan_research_host import validate_plan_research
    from sase.sdd.plan_validate import validate_plan

    validation = validate_plan(
        "---\ntier: tale\ntitle: T\ngoal: G\nsize: medium\n---\nbody\n", "tale"
    )
    assert validation.plan is not None
    assert validate_plan_research("x", validation, "/tmp/nope") == []


def test_research_host_accepts_committed_path(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import sase.sdd._plan_research_legend as legend_checks
    import sase.sdd.plan_research_host as host

    _git_repo(tmp_path)
    monkeypatch.setattr(legend_checks, "research_workspace_root", lambda: tmp_path)
    validation = _legend_validation()
    assert validation.plan is not None
    assert host.validate_plan_research(LEGEND_PLAN, validation, "") == []


def test_research_host_missing_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import sase.sdd._plan_research_legend as legend_checks
    import sase.sdd.plan_research_host as host

    _git_repo(tmp_path)
    monkeypatch.setattr(legend_checks, "research_workspace_root", lambda: tmp_path)
    validation = _legend_validation("docs/gone.md")
    assert validation.plan is not None
    diagnostics = host.validate_plan_research(
        LEGEND_PLAN.replace("docs/r.md", "docs/gone.md"), validation, ""
    )
    assert [d.code for d in diagnostics] == ["legend-research-missing-file"]
    assert diagnostics[0].field_path == "research[0]"
    assert diagnostics[0].line == 6


def test_research_host_unknown_kind(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import sase.sdd._plan_research_legend as legend_checks
    import sase.sdd.plan_research_host as host

    _git_repo(tmp_path)
    monkeypatch.setattr(legend_checks, "research_workspace_root", lambda: tmp_path)
    text = LEGEND_PLAN.replace("docs/r.md", "bogus:foo.md")
    validation = _legend_validation("bogus:foo.md")
    assert validation.plan is not None
    diagnostics = host.validate_plan_research(text, validation, "")
    assert [d.code for d in diagnostics] == ["legend-research-unknown-kind"]


def test_research_host_self_created_dirty_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import sase.sdd._plan_research_legend as legend_checks
    import sase.sdd.plan_research_host as host

    _git_repo(tmp_path, dirty=("docs/r.md",))
    monkeypatch.setattr(legend_checks, "research_workspace_root", lambda: tmp_path)
    validation = _legend_validation()
    assert validation.plan is not None
    diagnostics = host.validate_plan_research(LEGEND_PLAN, validation, "")
    assert [d.code for d in diagnostics] == ["legend-research-self-created"]
    assert "pre-existing" in diagnostics[0].message


@pytest.mark.parametrize("foreign_read", [False, True])
def test_research_host_unread_ref_in_agent_turn(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, foreign_read: bool
) -> None:
    import sase.artifact_cli.references as references
    import sase.sdd._plan_research_legend as legend_checks
    import sase.sdd.plan_research_host as host

    target = tmp_path / "docs" / "r.md"
    _git_repo(tmp_path)
    monkeypatch.setattr(legend_checks, "research_workspace_root", lambda: tmp_path)
    monkeypatch.setattr(legend_checks, "_is_registered_kind", lambda _k, _r: True)
    monkeypatch.setattr(
        legend_checks, "agent_turn_context", lambda _a: (True, "tester")
    )
    other = SimpleNamespace(
        ref="research:202612/r/r.md", agent_name="tester", target_project="atlas"
    )
    monkeypatch.setattr(
        legend_checks, "chain_read_events", lambda _a: (other,) if foreign_read else ()
    )
    monkeypatch.setattr(
        references,
        "resolve_cli_reference",
        lambda _v, **_k: SimpleNamespace(
            canonical_reference="research:202612/r/r.md",
            resolution=SimpleNamespace(status="exact", resolved_path=str(target)),
        ),
    )
    text = LEGEND_PLAN.replace("docs/r.md", "research:202612/r/r.md")
    validation = _legend_validation("research:202612/r/r.md")
    assert validation.plan is not None
    diagnostics = host.validate_plan_research(text, validation, "/tmp/artifacts")
    assert [d.code for d in diagnostics] == ["legend-research-unread"]
    assert "sase artifact read" in diagnostics[0].message


def test_research_host_read_ref_passes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import sase.artifact_cli.references as references
    import sase.sdd._plan_research_legend as legend_checks
    import sase.sdd.plan_research_host as host

    target = tmp_path / "docs" / "r.md"
    _git_repo(tmp_path)
    monkeypatch.setattr(legend_checks, "research_workspace_root", lambda: tmp_path)
    monkeypatch.setattr(legend_checks, "_is_registered_kind", lambda _k, _r: True)
    monkeypatch.setattr(
        legend_checks, "agent_turn_context", lambda _a: (True, "tester")
    )
    event = SimpleNamespace(
        ref="research:202612/r/r.md",
        artifacts_dir="/tmp/artifacts",
        agent_name="tester",
    )
    monkeypatch.setattr(legend_checks, "chain_read_events", lambda _a: (event,))
    monkeypatch.setattr(
        references,
        "resolve_cli_reference",
        lambda _v, **_k: SimpleNamespace(
            canonical_reference="research:202612/r/r.md",
            resolution=SimpleNamespace(status="exact", resolved_path=str(target)),
        ),
    )
    text = LEGEND_PLAN.replace("docs/r.md", "research:202612/r/r.md")
    validation = _legend_validation("research:202612/r/r.md")
    assert validation.plan is not None
    assert host.validate_plan_research(text, validation, "/tmp/artifacts") == []


# --- 4.2 nesting ban + escalation routing ---------------------------------


def test_nesting_ban_allows_top_level_and_tasks(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from sase.main import _plan_propose_nesting as nesting

    monkeypatch.setattr(nesting, "_bead_issue_type", lambda _b, _c: "task")
    assert (
        nesting.nested_legend_proposal_error(
            target_tier="legend", active_bead="sase-1.2", parent_bead=None
        )
        is None
    )
    monkeypatch.setattr(nesting, "_bead_issue_type", lambda _b, _c: None)
    assert (
        nesting.nested_legend_proposal_error(
            target_tier="legend", active_bead="", parent_bead=None
        )
        is None
    )
    assert (
        nesting.nested_legend_proposal_error(
            target_tier="epic", active_bead="sase-1.2", parent_bead=None
        )
        is None
    )


def test_nesting_ban_rejects_phase_and_plan_beads(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from sase.main import _plan_propose_nesting as nesting

    monkeypatch.setattr(nesting, "_bead_issue_type", lambda _b, _c: "phase")
    error = nesting.nested_legend_proposal_error(
        target_tier="legend", active_bead="sase-208.4", parent_bead=None
    )
    assert error is not None and "phase bead" in error
    monkeypatch.setattr(nesting, "_bead_issue_type", lambda _b, _c: "task")
    monkeypatch.setattr(
        nesting, "_bead_issue_type", lambda bead, _c: "plan" if bead == "p" else "task"
    )
    other = nesting.nested_legend_proposal_error(
        target_tier="legend", active_bead="sase-1.2", parent_bead="p"
    )
    assert other is not None and "parent_bead" in other


def test_legend_plan_in_escalation_trigger_lists() -> None:
    from sase.agent import _escalation_publish_orchestrator as orchestrator
    from sase.agent import _escalation_stage_plans as stage_plans
    from sase.agent import escalation_adopt, escalation_ledger
    from sase.agents import cli_escalation
    from sase.ace.tui.models import agent_escalation_presentation as presentation

    assert "legend_plan" in stage_plans.PLAN_TRIGGERS
    assert stage_plans._PLAN_TRIGGER_FLOOR_LABEL["legend_plan"] == "legend plan"
    assert "legend_plan" in escalation_adopt.PLAN_ESCALATION_TRIGGERS
    assert "legend_plan" in orchestrator._PLAN_TRIGGERS
    assert "legend_plan" in escalation_ledger._BOUNDARY_TRIGGERS
    assert "legend_plan" in presentation._BOUNDARY_TRIGGERS
    assert "legend_plan" in cli_escalation._TRIGGERS


def test_escalation_trigger_literal_accepts_legend_plan() -> None:
    from sase.core.escalation_facade import EscalationTrigger

    assert "legend_plan" in EscalationTrigger.__args__


def test_plan_draft_from_incident_keeps_legend_tier() -> None:
    from sase.agent._escalation_publish_incident import plan_draft_from_incident

    draft = plan_draft_from_incident(
        {"payload": {"plan_draft": {"draft_path": "d.md", "tier": "legend"}}}
    )
    assert draft is not None and draft["tier"] == "legend"
    legacy = plan_draft_from_incident(
        {"payload": {"plan_path": "d.md", "plan_tier": "legend_plan"}}
    )
    assert legacy is not None and legacy["tier"] == "legend"


# --- 4.3 gate transport + authored_tier pinning ----------------------------


def test_authored_tier_from_payload() -> None:
    from sase._plan_gate_shared import authored_tier_from_payload

    assert (
        authored_tier_from_payload({"authored_tier": "legend"}, "epic_plan") == "legend"
    )
    assert authored_tier_from_payload({"authored_tier": "epic"}, "epic_plan") == "epic"
    assert authored_tier_from_payload({"authored_tier": "tale"}, "plan") == "tale"
    assert authored_tier_from_payload({}, "epic_plan") == "epic"
    assert authored_tier_from_payload({}, "plan") == "tale"
    assert authored_tier_from_payload({"authored_tier": "bogus"}, "epic_plan") == "epic"
    assert authored_tier_from_payload(None, "epic_plan") == "epic"


def test_legend_gate_metadata(tmp_path: Path) -> None:
    from sase._plan_gate_metadata import (
        plan_auto_covers_tier,
        plan_gate_edit_operation,
        plan_gate_option_icon,
        plan_gate_option_ids,
        plan_gate_option_label,
        plan_gate_query,
        recorded_auto_covers_plan,
    )

    assert plan_gate_option_ids("legend") == ("approve", "reject", "feedback")
    assert plan_gate_query("legend") == "approve OR reject OR feedback"
    assert plan_gate_edit_operation("legend")["label"] == "Edit legend plan"
    assert plan_gate_option_label("approve", tier="legend") == "Legend"
    assert plan_gate_option_icon("approve", tier="legend") == "✵"
    assert plan_auto_covers_tier("legend", None) is False
    assert plan_auto_covers_tier("legend", "legend") is False
    assert plan_auto_covers_tier("legend", "epic") is False
    legend_plan = tmp_path / "legend.md"
    legend_plan.write_text(LEGEND_PLAN, encoding="utf-8")
    assert recorded_auto_covers_plan("epic", "epic", str(legend_plan)) is False
    assert recorded_auto_covers_plan("epic", "epic", "/nonexistent-plan.md") is True


def test_legend_gate_spec_shape(tmp_path: Path) -> None:
    from sase.notification_gates.adapter_registry import adapter_for_kind
    from sase.notification_gates.kind_validation.plan import validate_plan_spec
    from sase.plan_gate import PLAN_APPROVE_OPTION_ID, build_plan_approval_gate_spec

    plan_file = tmp_path / "legend.md"
    plan_file.write_text(LEGEND_PLAN, encoding="utf-8")
    spec = build_plan_approval_gate_spec(
        plan_file, "session-1", auto_enabled=False, agent_name="tester"
    )
    assert spec["kind"] == "epic_plan"
    assert spec["payload"]["authored_tier"] == "legend"
    assert spec["query"] == "approve OR reject OR feedback"
    assert spec["primary_branch"] == [PLAN_APPROVE_OPTION_ID]
    assert spec["groups"] == []
    assert any(tag == "legend" for tag in spec["presentation"]["tags"])
    assert spec["presentation"]["notes"][0].startswith("Legend ready for review: ")
    action_data = spec["presentation"]["action_data"]
    assert action_data["plan_tier"] == "legend"
    approve = next(o for o in spec["options"] if o["id"] == PLAN_APPROVE_OPTION_ID)
    assert approve["label"] == "Legend"
    assert approve["icon"] == "✵"
    assert "epic_launch_mode" in approve["input_schema"]["properties"]
    assert approve["result_schema"]["properties"]["action"] == {"const": "legend"}
    assert "capacity" in approve["result_schema"]["properties"]
    assert spec["operations"][0]["label"] == "Edit legend plan"
    from sase.notification_gates.model_request import GateSpec

    validate_plan_spec(GateSpec.from_mapping(spec), adapter_for_kind("epic_plan"))


def test_legend_translate_uses_authored_tier(tmp_path: Path) -> None:
    import json as _json

    from sase._plan_gate_envelope import translate_plan_gate_response

    bundle = tmp_path / "bundle"
    bundle.mkdir()
    (bundle / "request.json").write_text(
        _json.dumps({"kind": "epic_plan", "payload": {"authored_tier": "legend"}}),
        encoding="utf-8",
    )
    response = {
        "selected_option_ids": ["approve"],
        "option_results": [{"id": "approve", "result": {}}],
    }
    translated = translate_plan_gate_response(bundle, response)
    assert translated["action"] == "legend"
    assert translated["commit_plan"] is True and translated["run_coder"] is True


def test_legend_projection_labels() -> None:
    from sase.notification_gates.approval_projection import (
        _decision_projection,
        _failure_projection,
    )

    assert _decision_projection("epic_plan", ("approve",), authored_tier="legend") == (
        "epic",
        "LEGEND APPROVED",
    )
    assert _decision_projection("epic_plan", ("reject",), authored_tier="legend") == (
        None,
        "LEGEND REJECTED",
    )
    assert _failure_projection("epic_plan", authored_tier="legend") == (
        "legend_failed",
        "LEGEND FAILED",
    )
    assert _decision_projection("epic_plan", ("approve",)) == (
        "epic",
        "EPIC APPROVED",
    )


def test_legend_gate_turn_block() -> None:
    from sase.plan_gate_turn.create import plan_gate_turn_block

    block = plan_gate_turn_block("legend")
    assert block["pending_status"] == "LEGEND"
    assert block["settled_status"] == "LEGEND APPROVED"
    assert block["accent"] == "#FF8700"
    assert block["branches"]["approve"]["status"] == "LEGEND APPROVED"
    assert block["branches"]["reject"]["status"] == "LEGEND REJECTED"
    assert block["branches"]["failed"]["status"] == "LEGEND FAILED"


def test_service_evaluation_effective_gate_kind() -> None:
    from sase.notification_gates.service_evaluation import _effective_gate_kind

    epic = SimpleNamespace(kind="epic_plan")
    legend_spec = SimpleNamespace(payload={"authored_tier": "legend"})
    epic_spec = SimpleNamespace(payload={"authored_tier": "epic"})
    bare_spec = SimpleNamespace(payload={})
    tale = SimpleNamespace(kind="plan")
    assert _effective_gate_kind(legend_spec, epic) == "legend_plan"
    assert _effective_gate_kind(epic_spec, epic) == "epic_plan"
    assert _effective_gate_kind(bare_spec, epic) == "epic_plan"
    assert _effective_gate_kind(legend_spec, tale) == "plan"


def test_legend_plan_in_log_kind_choices() -> None:
    from sase.autonomy.cli_log import LOG_KIND_CHOICES

    assert "legend_plan" in LOG_KIND_CHOICES


def test_persisted_plan_action_maps_legend_to_epic() -> None:
    from sase._plan_approval_protocol import persisted_plan_action

    assert persisted_plan_action({"action": "legend"}) == "epic"
    assert persisted_plan_action({"action": "epic"}) == "epic"


# --- 4.4 non-XL child-epic hold -------------------------------------------


def _expansion_spec(
    *,
    kind: str = "epic_plan",
    authored_tier: str = "epic",
    original_plan_file: str = "/tmp/epic.md",
    artifacts_dir: str = "/tmp/artifacts",
) -> SimpleNamespace:
    return SimpleNamespace(
        kind=kind,
        payload={
            "authored_tier": authored_tier,
            "original_plan_file": original_plan_file,
        },
        producer={"artifacts_dir": artifacts_dir},
    )


def test_expansion_hold_fires_for_supporting_phase(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import sase.notification_gates.adapter_plan as adapter_plan

    monkeypatch.setattr(
        "sase.sdd.plan_tiers.cached_plan_tier",
        lambda p: "epic" if str(p).endswith("epic.md") else "legend",
    )
    monkeypatch.setattr(
        adapter_plan,
        "_read_producer_agent_meta",
        lambda _a: {"phase_bead_id": "sase-1.4", "epic_plan_ref": "plan:202612/l.md"},
    )
    phase = SimpleNamespace(
        issue_type=SimpleNamespace(value="phase"),
        size=SimpleNamespace(value="medium"),
    )
    monkeypatch.setattr(adapter_plan, "_read_bead_issue", lambda _b: phase)
    monkeypatch.setattr(
        adapter_plan, "_resolve_parent_plan_path", lambda _r: Path("/tmp/l.md")
    )
    note = adapter_plan.legend_child_epic_expansion_hold(_expansion_spec())
    assert note is not None and "epic_phase: standard" in note


def test_expansion_hold_passes_for_xlarge_or_epic_parent(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import sase.notification_gates.adapter_plan as adapter_plan

    monkeypatch.setattr(
        "sase.sdd.plan_tiers.cached_plan_tier",
        lambda p: "epic" if str(p).endswith("epic.md") else "legend",
    )
    monkeypatch.setattr(
        adapter_plan,
        "_read_producer_agent_meta",
        lambda _a: {"phase_bead_id": "sase-1.4", "epic_plan_ref": "plan:202612/l.md"},
    )
    monkeypatch.setattr(
        adapter_plan, "_resolve_parent_plan_path", lambda _r: Path("/tmp/l.md")
    )

    xl_phase = SimpleNamespace(
        issue_type=SimpleNamespace(value="phase"),
        size=SimpleNamespace(value="xlarge"),
    )
    monkeypatch.setattr(adapter_plan, "_read_bead_issue", lambda _b: xl_phase)
    assert adapter_plan.legend_child_epic_expansion_hold(_expansion_spec()) is None

    task = SimpleNamespace(
        issue_type=SimpleNamespace(value="task"),
        size=SimpleNamespace(value="medium"),
    )
    monkeypatch.setattr(adapter_plan, "_read_bead_issue", lambda _b: task)
    assert adapter_plan.legend_child_epic_expansion_hold(_expansion_spec()) is None

    medium = SimpleNamespace(
        issue_type=SimpleNamespace(value="phase"),
        size=SimpleNamespace(value="medium"),
    )
    monkeypatch.setattr(adapter_plan, "_read_bead_issue", lambda _b: medium)
    assert (
        adapter_plan.legend_child_epic_expansion_hold(
            _expansion_spec(authored_tier="legend")
        )
        is None
    )
    assert (
        adapter_plan.legend_child_epic_expansion_hold(
            _expansion_spec(kind="plan", artifacts_dir="")
        )
        is None
    )


def test_decline_auto_execution_holds_expansion(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from sase.notification_gates.adapter import GateAdapter
    from sase.notification_gates.adapter_registry import adapter_for_kind

    monkeypatch.setattr(
        "sase.notification_gates.adapter.legend_child_epic_expansion_hold",
        lambda _s: "hold note",
    )
    adapter = adapter_for_kind("epic_plan")
    assert adapter.decline_auto_execution(_expansion_spec(), {}) is True
    assert isinstance(adapter, GateAdapter)
