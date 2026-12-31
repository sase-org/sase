"""Legend validation, proposal guardrails, and gate review (sase-208.8)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from rich.console import Console
from textual.app import App, ComposeResult
from textual.widgets import Button, Label, Static

from sase.sdd.plan_summary import plan_counts_summary
from sase.sdd.plan_validate import PlanValidationResult, validate_plan
from sase.sdd.plan_waves import plan_phase_waves
from tests.plan_validation_helpers import (
    SASE_1YX_LEGEND_PLAN,
    SASE_1YX_LEGEND_RESEARCH,
)


def _error_codes(result: PlanValidationResult) -> list[str]:
    return [diagnostic.code for diagnostic in result.diagnostics if diagnostic.is_error]


def _legend_with_research(locator: str) -> str:
    return SASE_1YX_LEGEND_PLAN.replace(
        f"research: {SASE_1YX_LEGEND_RESEARCH}",
        f"research: {locator}",
    )


def _git_repo(root: Path) -> Path:
    import subprocess

    subprocess.run(["git", "init", "-q", str(root)], check=True)
    subprocess.run(["git", "config", "user.email", "t@t"], cwd=root, check=True)
    subprocess.run(["git", "config", "user.name", "t"], cwd=root, check=True)
    subprocess.run(["git", "add", "-A"], cwd=root, check=True)
    subprocess.run(["git", "commit", "-qm", "init"], cwd=root, check=True)
    return root


class _ModalHostApp(App[Any]):
    def __init__(self, modal: Any, on_result: list[Any] | None = None) -> None:
        super().__init__()
        self._modal = modal
        self._results = on_result if on_result is not None else []

    def compose(self) -> ComposeResult:
        yield Label("host")

    def on_mount(self) -> None:
        self.push_screen(self._modal, callback=self._results.append)


def _render_plain(renderable: object, *, width: int = 120) -> str:
    console = Console(file=__import__("io").StringIO(), width=width, record=True)
    console.print(renderable)
    return console.export_text()


def test_1yx_fixture_validates_in_authoring_and_archived_modes(tmp_path: Path) -> None:
    from sase.scripts.validate_committed_plans import _sweep_committed_plans

    authoring = validate_plan(SASE_1YX_LEGEND_PLAN, "legend")
    archived = validate_plan(SASE_1YX_LEGEND_PLAN, "legend", mode="archived")
    launch = validate_plan(SASE_1YX_LEGEND_PLAN, "legend", mode="launch")

    assert authoring.ok and archived.ok and launch.ok
    assert authoring.plan is not None
    assert authoring.plan.tier == "legend"
    assert tuple(authoring.plan.research) == (SASE_1YX_LEGEND_RESEARCH,)
    counts = plan_counts_summary(authoring, tier="legend")
    assert counts is not None
    assert counts.epic_phase_count == 4
    assert counts.support_phase_count == 7
    assert counts.wave_count == 6
    waves = plan_phase_waves(authoring.plan.phases)
    assert waves is not None
    assert len(waves) == 6
    assert waves[0] == ("prep",)
    assert "rails" in waves[2]
    assert {"core-a", "core-b"} <= set(waves[2])
    assert {"core-c", "core-d"} <= set(waves[3])

    plan_dir = tmp_path / "202612"
    plan_dir.mkdir()
    (plan_dir / "sase_1yx.md").write_text(SASE_1YX_LEGEND_PLAN, encoding="utf-8")
    sweep = _sweep_committed_plans(tmp_path)
    assert sweep.ok is True
    assert sweep.strict_files == 1


def test_propose_guardrails_reject_invalid_legend_and_park_human_review(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from sase.agent.escalation_stage import stage_plan_handoff
    from sase.main import _plan_propose_nesting as nesting
    from sase.main._plan_propose_validation import validate_plan_text
    from sase.plan_gate import plan_auto_covers_tier, recorded_auto_covers_plan
    from sase.sdd import _plan_research_legend as legend_checks
    from tests._escalation_helpers import write_stage_meta
    from tests._plan_escalation_helpers import ESCALATE_DECISION, patch_plan_stage_core
    from tests.plan_command_handler_helpers import clear_bead_work_association_env

    too_few = SASE_1YX_LEGEND_PLAN.replace("    size: xlarge\n", "    size: large\n")
    missing = SASE_1YX_LEGEND_PLAN.replace(
        f"research: {SASE_1YX_LEGEND_RESEARCH}\n",
        "",
    )
    url = _legend_with_research("https://example.com/report")
    assert "legend-too-few-xlarge-phases" in _error_codes(
        validate_plan(too_few, "legend")
    )
    assert "required-missing" in _error_codes(validate_plan(missing, "legend"))
    assert "research-url-not-allowed" in _error_codes(validate_plan(url, "legend"))

    research_dir = tmp_path / "docs" / "research"
    research_dir.mkdir(parents=True)
    research_file = research_dir / "sase_1yx.md"
    research_file.write_text("pre-existing research\n", encoding="utf-8")
    _git_repo(tmp_path)
    monkeypatch.setattr(legend_checks, "research_workspace_root", lambda: tmp_path)
    path_plan = _legend_with_research("docs/research/sase_1yx.md")
    (tmp_path / "legend.md").write_text(path_plan, encoding="utf-8")
    research_file.write_text("modified in this turn\n", encoding="utf-8")
    dirty = validate_plan_text(path_plan, "legend", "")
    assert "legend-research-self-created" in _error_codes(dirty)

    monkeypatch.setattr(nesting, "_bead_issue_type", lambda _b, _c: "phase")
    nested = nesting.nested_legend_proposal_error(
        target_tier="legend", active_bead="sase-1yx.3", parent_bead=None
    )
    assert nested is not None and "phase bead" in nested

    legend_path = tmp_path / "legend.md"
    assert plan_auto_covers_tier("legend", None) is False
    assert plan_auto_covers_tier("legend", "epic") is False
    assert recorded_auto_covers_plan("epic", None, legend_path) is False
    assert recorded_auto_covers_plan("legend", "legend", legend_path) is False

    clear_bead_work_association_env(monkeypatch)
    artifacts = tmp_path / "artifacts"
    artifacts.mkdir()
    write_stage_meta(artifacts)
    events = patch_plan_stage_core(monkeypatch, decision=dict(ESCALATE_DECISION))
    decision = stage_plan_handoff(
        artifacts_dir=str(artifacts),
        trigger="legend_plan",
        draft_path=str(legend_path),
        tier="legend",
        bead_association={},
    )
    assert decision.record is not None
    assert events[0]["trigger"] == "legend_plan"
    assert decision.record["payload"]["reason"] == "legend plan floor escalation"


def test_legend_gate_spec_parks_human_review_with_1yx_counts(tmp_path: Path) -> None:
    from sase.notification_gates.kind_validation.plan import validate_plan_spec
    from sase.notification_gates.adapter_registry import adapter_for_kind
    from sase.notification_gates.model_request import GateSpec
    from sase.plan_gate import PLAN_APPROVE_OPTION_ID, build_plan_approval_gate_spec
    from sase.sdd.plan_summary import decode_plan_counts

    plan_file = tmp_path / "sase_1yx.md"
    plan_file.write_text(SASE_1YX_LEGEND_PLAN, encoding="utf-8")
    spec = build_plan_approval_gate_spec(
        plan_file, "legend-1yx", auto_enabled=True, auto_argument=""
    )
    assert spec["kind"] == "epic_plan"
    assert spec["payload"]["authored_tier"] == "legend"
    assert spec["groups"] == []
    action_data = spec["presentation"]["action_data"]
    assert action_data["plan_tier"] == "legend"
    counts = decode_plan_counts(action_data)
    assert counts is not None
    assert counts.epic_phase_count == 4
    assert counts.support_phase_count == 7
    assert counts.wave_count == 6
    assert counts.primary_research == SASE_1YX_LEGEND_RESEARCH
    approve = next(
        option for option in spec["options"] if option["id"] == PLAN_APPROVE_OPTION_ID
    )
    assert approve["label"] == "Legend"
    assert approve["icon"] == "✵"
    validate_plan_spec(GateSpec.from_mapping(spec), adapter_for_kind("epic_plan"))


async def test_legend_modal_renders_1yx_review_subheader_and_research_binding(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from sase.ace.tui.modals.plan_approval_legend import (
        build_legend_review_summary,
        format_legend_subheader_text,
    )
    from sase.ace.tui.modals.plan_approval_modal import PlanApprovalModal
    from sase.ace.tui.modals.plan_approval_results import PlanApprovalResult

    monkeypatch.setattr(
        "sase.ace.tui.modals.plan_approval_legend._epic_phase_child_policy",
        lambda: ("auto", "standard"),
    )
    plan_file = tmp_path / "sase_1yx.md"
    plan_file.write_text(SASE_1YX_LEGEND_PLAN, encoding="utf-8")
    summary = build_legend_review_summary(
        plan_content=SASE_1YX_LEGEND_PLAN, include_autonomy=True
    )
    subheader = format_legend_subheader_text(summary).plain
    assert "4 epics (XL) · 7 support phases · 6 waves" in subheader
    assert "Child epics: auto (standard)" in subheader

    modal = PlanApprovalModal(
        str(plan_file),
        default_choice="legend",
        plan_content=SASE_1YX_LEGEND_PLAN,
    )
    results: list[Any] = []
    async with _ModalHostApp(modal, results).run_test(size=(120, 40)) as pilot:
        await pilot.pause()
        title = str(modal.query_one("#plan-approval-title", Static).render())
        assert "✵ Legend Review" in title
        research = _render_plain(
            modal.query_one("#plan-research-rows", Static).content, width=200
        )
        assert f"∴ {SASE_1YX_LEGEND_RESEARCH}" in research
        verdict = _render_plain(
            modal.query_one("#plan-verdict-summary", Static).render(), width=200
        )
        assert "→ Launch legend · 4 epics (XL) + 7 support phases" in verdict
        assert str(modal.query_one("#gate-singleton-0", Button).label) == "1 ✵ Legend"
        footer = _render_plain(
            modal.query_one("#plan-approval-footer", Static).render(), width=200
        )
        assert "Enter=✵ Legend" in footer
        assert "R=Research" in footer
        await pilot.press("enter")
        await pilot.pause()
    assert len(results) == 1
    assert isinstance(results[0], PlanApprovalResult)
    assert results[0].action == "legend"


def test_legend_edit_cannot_drop_research_or_xlarge_phases(
    gate_home: Path,
) -> None:
    from sase.notification_gates.adapter_plan import validate_plan_edited_resource
    from sase.notification_gates.service import create_gate
    from sase.plan_approval_actions import PlanApprovalValidationError
    from sase.plan_gate import PLAN_RESOURCE_PATH, build_plan_approval_gate_spec
    from tests._plan_gate_fixtures import write_plan

    plan = write_plan(gate_home, "sase_1yx.md", SASE_1YX_LEGEND_PLAN)
    gate = create_gate(build_plan_approval_gate_spec(plan, "legend-edit"))
    reviewed = gate.bundle_path / PLAN_RESOURCE_PATH

    reviewed.write_text(
        SASE_1YX_LEGEND_PLAN.replace(f"research: {SASE_1YX_LEGEND_RESEARCH}\n", ""),
        encoding="utf-8",
    )
    with pytest.raises(PlanApprovalValidationError) as missing:
        validate_plan_edited_resource(kind="epic_plan", path=reviewed)
    assert any(
        diagnostic.code == "required-missing"
        for diagnostic in missing.value.validation.diagnostics
        if diagnostic.is_error
    )

    too_few = SASE_1YX_LEGEND_PLAN.replace("    size: xlarge\n", "    size: large\n")
    reviewed.write_text(too_few, encoding="utf-8")
    with pytest.raises(PlanApprovalValidationError) as few:
        validate_plan_edited_resource(kind="epic_plan", path=reviewed)
    assert any(
        diagnostic.code == "legend-too-few-xlarge-phases"
        for diagnostic in few.value.validation.diagnostics
        if diagnostic.is_error
    )
