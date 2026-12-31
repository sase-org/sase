"""Unit and integration tests for Legend Plan Tier modal review surfaces (Phase 6)."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from rich.text import Text
from textual.app import App, ComposeResult
from textual.containers import VerticalScroll
from textual.widgets import Button, Label, Static

from sase.ace.testing.wait import wait_for
from sase.ace.tui.actions.agents._agent_enter_labels import (
    gate_target_label,
    notification_pending_status,
)
from sase.ace.tui.actions.agents._notification_modals import (
    _plan_approval_choice_for_status,
)
from sase.ace.tui.actions.agents._notification_plan_background import (
    _plan_tier_for_action,
)
from sase.ace.tui.actions.agents._notification_plan_gate_load import (
    _default_choice_for_plan_gate,
    load_neutral_plan_modal_data,
)
from sase.ace.tui.actions.agents._notification_plan_gate_submit import (
    _plan_gate_submission_payload,
)
from sase.ace.tui.actions.agents._notification_plan_response import (
    build_plan_approval_response,
    plan_approval_protocol_fields,
)
from sase.ace.tui.actions.agents._toasts import _format_notification_toast
from sase.ace.tui.modals.approve_options_modal import (
    ApproveOptionsModal,
    ApproveOptionsResult,
)
from sase.ace.tui.modals.notification_modal_constants import (
    notification_action_badge,
    notification_icon_for_action_data,
)
from sase.ace.tui.modals.notification_modal_options import NotificationOptionMixin
from sase.ace.tui.modals.plan_approval_gate_data import default_plan_gate_data
from sase.ace.tui.modals.plan_approval_legend import (
    LegendReviewSummary,
    build_legend_review_summary,
    format_legend_subheader_text,
    resolve_research_preview_payload,
)
from sase.ace.tui.modals.plan_approval_modal import PlanApprovalModal
from sase.ace.tui.modals.plan_approval_results import (
    PlanApprovalResult,
    plan_approval_result_for_choice,
    plan_approval_result_for_selection,
)
from sase.ace.tui.modals.plan_decision_sheet import verdict_for_selection
from sase.ace.tui.modals.preview_panel_modal import PreviewPanelModal
from sase.notifications import Notification
from tests.ace.tui._legend_tui_review_helpers import legend_notification, render_plain
from tests.plan_validation_helpers import VALID_LEGEND_PLAN, VALID_TALE_PLAN


def _sample_decisions() -> list[dict[str, Any]]:
    return [
        {
            "id": "delivery",
            "kind": "choice",
            "ask": "Which delivery strategy should phases follow?",
            "default": "staged",
            "effective_default": "staged",
            "choices": [
                {"key": "staged", "label": "Staged waves"},
                {"key": "parallel", "label": "Maximum parallelism"},
            ],
        }
    ]


class _ModalHostApp(App[Any]):
    def __init__(self, modal: Any, on_result: list[Any] | None = None) -> None:
        super().__init__()
        self._modal = modal
        self._results = on_result if on_result is not None else []

    def compose(self) -> ComposeResult:
        yield Label("host")

    def on_mount(self) -> None:
        self.push_screen(self._modal, callback=self._results.append)


def test_legend_gate_detection_protocol_and_submission(tmp_path: Path) -> None:
    plan_file = tmp_path / "legend.md"
    plan_file.write_text(VALID_LEGEND_PLAN, encoding="utf-8")

    notif = legend_notification(str(plan_file))
    assert _default_choice_for_plan_gate({"kind": "epic_plan"}, notif) == "legend"
    assert (
        _default_choice_for_plan_gate(
            {"kind": "epic_plan", "payload": {"authored_tier": "legend"}},
            Notification(id="n2", timestamp="2026-12-18T12:00:00-05:00", sender="plan"),
        )
        == "legend"
    )
    assert (
        _default_choice_for_plan_gate(
            {"kind": "epic_plan"},
            Notification(id="n3", timestamp="2026-12-18T12:00:00-05:00", sender="plan"),
            plan_content=VALID_LEGEND_PLAN,
        )
        == "legend"
    )
    assert (
        _default_choice_for_plan_gate(
            {"kind": "epic_plan"},
            Notification(id="n4", timestamp="2026-12-18T12:00:00-05:00", sender="plan"),
        )
        == "epic"
    )

    result = plan_approval_result_for_choice("legend", capacity=2)
    assert result.action == "legend"
    assert result.choice == "legend"
    assert result.selected_option_ids == ("approve",)
    assert result.capacity == 2

    from_sel = plan_approval_result_for_selection(("approve",), epic=False, legend=True)
    assert from_sel.action == "legend"
    assert from_sel.choice == "legend"

    selected, input_data, _ = _plan_gate_submission_payload(notif, result, "legend")
    assert selected == ("approve",)
    assert input_data["epic_launch_mode"] == "launch"
    assert input_data["capacity"] == 2

    assert plan_approval_protocol_fields(result) == ("legend", True, True)
    assert _plan_approval_choice_for_status(result) == "legend"
    assert _plan_tier_for_action("legend") == "legend"
    assert (
        verdict_for_selection(commit_plan=True, run_coder=True, epic=False, legend=True)
        == "legend launch"
    )

    response = build_plan_approval_response(result, epic_launch_owner="host")
    assert response["action"] == "legend"
    assert response["epic_launch_owner"] == "host"
    assert response["capacity"] == 2


def test_load_neutral_plan_modal_data_populates_legend_summary(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    bundle_dir = tmp_path / "gate_bundle"
    bundle_dir.mkdir()
    plan_file = tmp_path / "legend.md"
    plan_file.write_text(VALID_LEGEND_PLAN, encoding="utf-8")

    envelope = {
        "kind": "epic_plan",
        "review_revision": 2,
        "payload": {"authored_tier": "legend", "decisions": []},
        "options": [{"id": "approve", "label": "Approve", "icon": "✅"}],
        "query": "approve",
    }

    from sase.notification_gates.branches import GateBranchData
    from sase.ace.tui.modals.gate_action_controls import GateActionsData

    monkeypatch.setattr(
        "sase.notification_gates.paths.resolve_notification_bundle",
        lambda _n: type("B", (), {"root": bundle_dir, "legacy": False})(),
    )
    monkeypatch.setattr(
        "sase.notification_gates.hashing.load_and_verify_bundle",
        lambda _root: (envelope, object()),
    )
    monkeypatch.setattr(
        GateBranchData,
        "from_envelope",
        classmethod(lambda cls, _env: default_plan_gate_data("legend")),
    )
    monkeypatch.setattr(
        "sase.ace.tui.actions.agents._notification_gate_actions.load_gate_actions",
        lambda _root, _env: GateActionsData(),
    )
    monkeypatch.setattr(
        "sase.ace.tui.modals.plan_approval_legend._epic_phase_child_policy",
        lambda: ("ask", "manual"),
    )

    loaded = load_neutral_plan_modal_data(legend_notification(str(plan_file)))
    assert loaded.default_choice == "legend"
    assert loaded.legend_summary is not None
    assert loaded.legend_summary.epic_phase_count == 2
    assert loaded.legend_summary.support_phase_count == 1
    assert loaded.legend_summary.wave_count == 3
    assert loaded.legend_summary.child_epic_policy == "ask"
    assert loaded.legend_summary.child_epic_profile == "manual"


def test_legend_subheader_autonomy_policies(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        "sase.ace.tui.modals.plan_approval_legend._epic_phase_child_policy",
        lambda: ("auto", "standard"),
    )
    auto_summary = build_legend_review_summary(
        plan_content=VALID_LEGEND_PLAN, include_autonomy=True
    )
    auto_text = format_legend_subheader_text(auto_summary).plain
    assert "2 epics (XL) · 1 support phase · 3 waves" in auto_text
    assert "Child epics: auto (standard)" in auto_text

    ask_summary = LegendReviewSummary(
        epic_phase_count=1,
        support_phase_count=2,
        wave_count=2,
        child_epic_policy="ask",
        child_epic_profile="tale",
    )
    ask_text = format_legend_subheader_text(ask_summary).plain
    assert "1 epic (XL) · 2 support phases · 2 waves" in ask_text
    assert "Child epics: ask (tale)" in ask_text


async def test_legend_modal_renders_header_subheader_buttons_and_submits(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        "sase.ace.tui.modals.plan_approval_legend._epic_phase_child_policy",
        lambda: ("auto", "standard"),
    )
    plan_file = tmp_path / "legend.md"
    plan_file.write_text(VALID_LEGEND_PLAN, encoding="utf-8")

    modal = PlanApprovalModal(
        str(plan_file),
        llm_provider="claude",
        model="opus",
        default_choice="legend",
        plan_content=VALID_LEGEND_PLAN,
    )
    results: list[Any] = []
    async with _ModalHostApp(modal, results).run_test(size=(120, 40)) as pilot:
        await pilot.pause()

        title_widget = modal.query_one("#plan-approval-title", Static)
        assert "✵ Legend Review" in str(title_widget.render())
        assert (
            "[bold #FF8700]✵ Legend Review[/bold #FF8700]"
            in modal._build_title_markup()
        )

        subheader_widget = modal.query_one("#plan-legend-subheader", Static)
        subheader_plain = render_plain(subheader_widget.render(), width=200)
        research_widget = modal.query_one("#plan-research-rows", Static)
        research_plain = render_plain(research_widget.content, width=200)
        assert "∴ research:202612/program_research.md" in research_plain
        assert "2 epics (XL) · 1 support phase · 3 waves" in subheader_plain
        assert "Child epics: auto (standard)" in subheader_plain

        verdict_widget = modal.query_one("#plan-verdict-summary", Static)
        verdict_plain = render_plain(verdict_widget.render(), width=200)
        assert "→ Launch legend · 2 epics (XL) + 1 support phase" in verdict_plain

        button_label = str(modal.query_one("#gate-singleton-0", Button).label)
        assert button_label == "1 ✵ Legend"

        footer_plain = render_plain(
            modal.query_one("#plan-approval-footer", Static).render(), width=200
        )
        assert "Enter=✵ Legend" in footer_plain
        assert "R=Research" in footer_plain

        await pilot.press("enter")
        await pilot.pause()

    assert len(results) == 1
    assert isinstance(results[0], PlanApprovalResult)
    assert results[0].action == "legend"
    assert results[0].choice == "legend"
    assert results[0].selected_option_ids == ("approve",)


async def test_legend_research_preview_preserves_scroll_and_decision_draft(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        "sase.ace.tui.modals.plan_approval_legend._epic_phase_child_policy",
        lambda: ("auto", "standard"),
    )
    repo_root = tmp_path / "repo"
    (repo_root / ".git").mkdir(parents=True)
    research_dir = repo_root / "docs" / "research"
    research_dir.mkdir(parents=True)
    research_file = research_dir / "architecture.md"
    research_file.write_text(
        "# Research Findings\n\nKey evidence here.\n", encoding="utf-8"
    )

    # Test relative path resolution (research_locators = refs_and_paths)
    long_body = "\n".join(f"Paragraph line {idx} with details." for idx in range(80))
    plan_content = (
        VALID_LEGEND_PLAN.replace(
            "research: research:202612/program_research.md",
            "research: docs/research/architecture.md",
        )
        + f"\n{long_body}\n"
    )
    plan_file = repo_root / ".sase" / "plans" / "legend.md"
    plan_file.parent.mkdir(parents=True)
    plan_file.write_text(plan_content, encoding="utf-8")

    modal = PlanApprovalModal(
        str(plan_file),
        default_choice="legend",
        plan_content=plan_content,
        decision_definitions=_sample_decisions(),
    )
    async with _ModalHostApp(modal).run_test(size=(120, 32)) as pilot:
        await pilot.pause()

        # Change the decision draft away from default
        await pilot.press("l")
        await pilot.pause()
        assert modal._decision_draft.values()["delivery"] == "parallel"

        # Scroll down in the plan pane
        scroll = modal.query_one("#plan-approval-scroll", VerticalScroll)
        scroll.scroll_to(y=18, animate=False)
        await pilot.pause()
        saved_scroll_y = scroll.scroll_y
        assert saved_scroll_y > 0

        # Press R to open research preview modal
        await pilot.press("R")
        await wait_for(pilot, lambda: isinstance(modal.app.screen, PreviewPanelModal))

        assert isinstance(modal.app.screen, PreviewPanelModal)
        preview_modal = modal.app.screen
        assert preview_modal._payload.kind_label == "research"
        assert "Key evidence here." in preview_modal._payload.content

        # Esc returns to PlanApprovalModal at exact scroll offset & draft
        await pilot.press("escape")
        await pilot.pause()
        assert modal.app.screen is modal
        assert modal._decision_draft.values()["delivery"] == "parallel"
        assert (
            modal.query_one("#plan-approval-scroll", VerticalScroll).scroll_y
            == saved_scroll_y
        )


async def test_tale_without_research_keeps_r_reset_all(
    tmp_path: Path,
) -> None:
    plan_file = tmp_path / "tale.md"
    plan_file.write_text(VALID_TALE_PLAN, encoding="utf-8")

    modal = PlanApprovalModal(
        str(plan_file),
        default_choice="tale",
        plan_content=VALID_TALE_PLAN,
        decision_definitions=_sample_decisions(),
    )
    async with _ModalHostApp(modal).run_test(size=(120, 34)) as pilot:
        await pilot.pause()
        footer_plain = render_plain(
            modal.query_one("#plan-approval-footer", Static).render(), width=200
        )
        assert "R=Research" not in footer_plain

        await pilot.press("l")
        await pilot.pause()
        assert modal._decision_draft.values()["delivery"] == "parallel"

        await pilot.press("R")
        await pilot.pause()
        assert modal.app.screen is modal
        assert modal._decision_draft.values()["delivery"] == "staged"


def test_resolve_research_preview_payload_supports_artifact_ref(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    target = tmp_path / "program_research.md"
    target.write_text("# Program Research\n\nRef resolved content.", encoding="utf-8")

    fake_resolved = type(
        "FakeResolved",
        (),
        {
            "canonical_reference": "research:202612/program_research.md",
            "resolution": type("Res", (), {"resolved_path": target})(),
        },
    )()
    monkeypatch.setattr(
        "sase.artifact_cli.references.resolve_cli_query",
        lambda _ref, _project: fake_resolved,
    )

    payload = resolve_research_preview_payload(
        "research:202612/program_research.md",
        plan_file=str(tmp_path / "plan.md"),
        total_refs=2,
    )
    assert payload is not None
    assert payload.kind_label == "research"
    assert payload.icon == "∴"
    assert payload.lexer == "markdown"
    assert payload.default_view == "rendered"
    assert payload.reference == "research:202612/program_research.md"
    assert payload.title == "program_research.md (1/2)"
    assert "Ref resolved content." in payload.content


async def test_research_preview_asks_the_plans_own_project(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    report = tmp_path / "rollout.md"
    report.write_text("# Rollout options\n", encoding="utf-8")
    ref = "research:202612/rollout.md"
    asked: list[tuple[str, str | None]] = []

    def resolve(value: str, project: str | None) -> Any:
        asked.append((value, project))
        return SimpleNamespace(
            canonical_reference=ref, resolution=SimpleNamespace(resolved_path=report)
        )

    monkeypatch.setattr("sase.artifact_cli.references.resolve_cli_query", resolve)
    plan = VALID_TALE_PLAN.replace(
        "goal:", f"research:\n  - ref: {ref}\n    why: Sets the order\ngoal:", 1
    )
    plan_file = tmp_path / "plan.md"
    plan_file.write_text(plan, encoding="utf-8")
    modal = PlanApprovalModal(
        str(plan_file),
        default_choice="tale",
        plan_content=plan,
        planner_action_data={
            "agent_project_file": "/projects/gh_example__atlas/gh_example__atlas.sase"
        },
    )
    async with _ModalHostApp(modal).run_test(size=(120, 34)) as pilot:
        await pilot.pause()
        await pilot.press("R")
        await wait_for(pilot, lambda: isinstance(modal.app.screen, PreviewPanelModal))

    assert asked == [(ref, "gh_example__atlas")]


async def test_approve_options_modal_supports_legend_and_capacity(
    tmp_path: Path,
) -> None:
    plan_file = tmp_path / "legend.md"
    plan_file.write_text(VALID_LEGEND_PLAN, encoding="utf-8")
    modal = ApproveOptionsModal(
        choice="epic",
        capacity=3,
        plan_file=str(plan_file),
    )
    results: list[Any] = []
    async with _ModalHostApp(modal, results).run_test(size=(90, 30)) as pilot:
        await pilot.pause()
        await pilot.press("l")
        await pilot.pause()
        assert modal._choice == "legend"
        assert "Configured by legend plan frontmatter" in str(
            modal.query_one("#coder-model-display", Static).render()
        )
        cap_display = str(
            modal.query_one("#approval-capacity-display", Static).render()
        )
        assert "n/a" not in cap_display
        await pilot.press("enter")
        await pilot.pause()

    assert len(results) == 1
    assert isinstance(results[0], ApproveOptionsResult)
    assert results[0].choice == "legend"
    assert results[0].capacity == 3


def test_notification_inbox_toast_and_enter_labels_for_legend(tmp_path: Path) -> None:
    plan_file = tmp_path / "program_legend.md"
    notif = legend_notification(str(plan_file))

    assert (
        notification_icon_for_action_data(notif.action, "🗺️", notif.action_data) == "📜"
    )
    assert notification_action_badge(notif.action, notif.action_data) == "[legend]"

    mixin = NotificationOptionMixin()
    option_text = mixin._create_styled_label(notif)  # type: ignore[attr-defined]
    assert "📜" in option_text.plain
    assert "[legend]" in option_text.plain
    assert any(
        span.style == "bold #FF8700"
        and "[legend]" in option_text.plain[span.start : span.end]
        for span in option_text.spans
    )

    # Muted row dims the badge cleanly
    muted = Notification(
        id=notif.id,
        timestamp=notif.timestamp,
        sender=notif.sender,
        notes=notif.notes,
        files=notif.files,
        action=notif.action,
        action_data=notif.action_data,
        muted=True,
    )
    muted_text = mixin._create_styled_label(muted)  # type: ignore[attr-defined]
    assert any(
        span.style == "dim" and "[legend]" in muted_text.plain[span.start : span.end]
        for span in muted_text.spans
    )

    toast_markup, severity = _format_notification_toast(notif)
    toast_plain = Text.from_markup(toast_markup).plain
    assert severity == "warning"
    assert "Legend ready for @planner: program_legend.md" in toast_plain
    assert "2 epics (XL) · 1 support · 3 waves" in toast_plain

    pending = notification_pending_status(notif)
    assert pending == "LEGEND"
    assert (
        gate_target_label(kind="epic_plan", pending_status=pending)
        == "Review legend plan"
    )
