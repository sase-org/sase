"""Unit and integration tests for Legend Plan Tier UI surfaces (Phase 6)."""

from __future__ import annotations

from datetime import datetime
import io
from pathlib import Path
from typing import Any

import pytest
from rich.console import Console
from rich.text import Text
from textual.app import App, ComposeResult
from textual.containers import VerticalScroll
from textual.widgets import Button, Label, Static

from sase.ace.testing.wait import wait_for
from sase.ace.tui._artifact_tab_model import PaneGroupingModeDecl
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
from sase.ace.tui.modals.bead_preview_render import (
    bead_card_palette,
    build_bead_meta,
    build_bead_title,
)
from sase.ace.tui.modals.gate_debug_modal import _context_kind
from sase.notification_gates.debug import debug_context_from_notification
from sase.ace.tui.modals.help_modal.agents_mode_sections import mode_sections
from sase.ace.tui.modals.help_modal.agents_reference_sections import reference_sections
from sase.ace.tui.modals.help_modal.binding_common import BOX_WIDTH
from sase.ace.tui.modals.help_modal.patches_artifact_bindings import (
    artifact_sections,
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
from sase.ace.tui.models._agent_associated_plan_summary import _effective_tier
from sase.ace.tui.models._agent_status_agent_session_policy import (
    active_approved_plan_handoff_status,
)
from sase.ace.tui.models._loaders._meta_enrichment_status import plan_enrichment_status
from sase.ace.tui.models.agent import Agent, AgentChildLinkage, AgentType
from sase.ace.tui.models.agent_escalation_presentation import withheld_enter_label
from sase.ace.tui.models.agent_status import (
    DISMISSABLE_STATUSES,
    RESUMABLE_DONE_STATUSES,
)
from sase.ace.tui.models.bead_preview import BeadPreview, BeadStoreRef
from sase.ace.tui.widgets._agent_list_render_agent_prefix import append_agent_row_prefix
from sase.ace.tui.widgets._agent_list_render_agent_status import append_agent_row_status
from sase.ace.tui.widgets.artifacts.bead_plan_links import (
    BeadPlanLink,
    build_bead_plan_links,
)
from sase.ace.tui.widgets.artifacts.beads_data_models import BeadsSnapshot, ProjectBead
from sase.ace.tui.widgets.artifacts.beads_detail import bead_properties_header
from sase.ace.tui.widgets.artifacts.beads_rendering import epic_text
from sase.ace.tui.widgets.artifacts.plan_filter_bar import PlanFilterBar
from sase.ace.tui.widgets.artifacts.plans_data import (
    ActivePlanDocument,
    LinkedPlanDocument,
    PlanProposal,
    PlansSnapshot,
    ProjectArchive,
)
from sase.ace.tui.widgets.artifacts.plans_filtering import build_plan_filter_index
from sase.ace.tui.widgets.artifacts.plans_list import build_plan_options
from sase.ace.tui.widgets.artifacts.plans_rendering import (
    active_plan_text,
    archive_text,
    proposal_text,
)
from sase.ace.tui.widgets.prompt_panel._identity_header_compact import (
    _auto_approve_chip,
)
from sase.ace.tui.widgets.prompt_panel._workflow_render import WORKFLOW_STATUS_STYLES
from sase.agent_session_plan_preview import (
    agent_session_plan_preview_accent,
    agent_session_plan_preview_from_plan,
    agent_session_plan_preview_label,
)
from sase.bead.model import BeadTier, Issue, IssueType, Status
from sase.core.dismissed_agent_completion import _STATUS_OUTCOMES
from sase.notifications import Notification
from sase.plan_search.facade import SOURCE_REPO, search
from sase.plan_search.model import Plan, PlanSearchMatch
from sase.sdd.plan_display import PlanDisplay
from tests.plan_validation_helpers import VALID_LEGEND_PLAN, VALID_TALE_PLAN


def _render_plain(renderable: object, *, width: int = 100) -> str:
    console = Console(file=io.StringIO(), width=width, record=True)
    console.print(renderable)
    return console.export_text()


def _legend_notification(
    plan_file: str,
    *,
    request_id: str = "legend-req-1",
    action_data: dict[str, str] | None = None,
) -> Notification:
    data: dict[str, str] = {
        "request_id": request_id,
        "plan_tier": "legend",
        "plan_phase_count": "3",
        "plan_epic_phase_count": "2",
        "plan_wave_count": "3",
        "plan_research": "research:202612/program_research.md",
        "agent_name": "planner",
        "original_plan_file": plan_file,
    }
    if action_data:
        data.update(action_data)
    return Notification(
        id="notif-legend-1",
        timestamp="2026-12-18T12:00:00-05:00",
        sender="plan",
        notes=["Legend plan ready"],
        files=[plan_file],
        action="EpicApproval",
        action_data=data,
    )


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

    notif = _legend_notification(str(plan_file))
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

    loaded = load_neutral_plan_modal_data(_legend_notification(str(plan_file)))
    assert loaded.default_choice == "legend"
    assert loaded.legend_summary is not None
    assert loaded.legend_summary.epic_phase_count == 2
    assert loaded.legend_summary.support_phase_count == 1
    assert loaded.legend_summary.wave_count == 3
    assert (
        loaded.legend_summary.primary_research == "research:202612/program_research.md"
    )
    assert loaded.legend_summary.child_epic_policy == "ask"
    assert loaded.legend_summary.child_epic_profile == "manual"


def test_legend_subheader_autonomy_policies_and_multiple_research(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    content = VALID_LEGEND_PLAN.replace(
        "research: research:202612/program_research.md",
        "research:\n  - research:202612/first.md\n  - docs/research/second.md\n  - research:202612/third.md",
    )
    monkeypatch.setattr(
        "sase.ace.tui.modals.plan_approval_legend._epic_phase_child_policy",
        lambda: ("auto", "standard"),
    )
    auto_summary = build_legend_review_summary(
        plan_content=content, include_autonomy=True
    )
    auto_text = format_legend_subheader_text(auto_summary).plain
    assert "∴ Research: research:202612/first.md +2 more" in auto_text
    assert "2 epics (XL) · 1 support phase · 3 waves" in auto_text
    assert "Child epics: auto (standard)" in auto_text

    ask_summary = LegendReviewSummary(
        research_refs=("docs/research/notes.md",),
        research_count=1,
        epic_phase_count=1,
        support_phase_count=2,
        wave_count=2,
        child_epic_policy="ask",
        child_epic_profile="tale",
    )
    ask_text = format_legend_subheader_text(ask_summary).plain
    assert "∴ Research: docs/research/notes.md" in ask_text
    assert "+0 more" not in ask_text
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
        subheader_plain = _render_plain(subheader_widget.render(), width=200)
        assert "∴ Research: research:202612/program_research.md" in subheader_plain
        assert "2 epics (XL) · 1 support phase · 3 waves" in subheader_plain
        assert "Child epics: auto (standard)" in subheader_plain

        verdict_widget = modal.query_one("#plan-verdict-summary", Static)
        verdict_plain = _render_plain(verdict_widget.render(), width=200)
        assert "→ Launch legend · 2 epics (XL) + 1 support phase" in verdict_plain

        button_label = str(modal.query_one("#gate-singleton-0", Button).label)
        assert button_label == "1 ✵ Legend"

        footer_plain = _render_plain(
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
        footer_plain = _render_plain(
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
        "sase.artifact_cli.references.resolve_cli_reference",
        lambda _ref: fake_resolved,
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
    notif = _legend_notification(str(plan_file))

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


def test_plans_pane_legend_styling_narrow_width_grouping_and_search(
    tmp_path: Path,
) -> None:
    plan_file = tmp_path / "legend_program.md"
    plan_file.write_text(VALID_LEGEND_PLAN, encoding="utf-8")
    notif = _legend_notification(str(plan_file))

    proposal = PlanProposal(
        project="alpha",
        notification=notif,
        title="Platform Redesign Program With Long Descriptive Title",
        tier="legend",
        age="2h ago",
        timestamp=notif.timestamp,
        plan_path=str(plan_file),
        content=VALID_LEGEND_PLAN,
        frontmatter={
            "title": "Platform Redesign Program With Long Descriptive Title",
            "tier": "legend",
        },
        body="",
        agent="alpha.plan",
        provider_model="claude/opus",
    )
    wide = proposal_text(proposal, max_width=120)
    assert wide.plain.startswith("✵ Platform Redesign Program")
    assert "3 waves" in wide.plain
    assert "2h" in wide.plain
    assert any(span.style == "bold #FF8700" for span in wide.spans)

    # Narrow pane (< 80 cells) sheds waves and age before eliding title
    narrow = proposal_text(proposal, max_width=72)
    assert "3 waves" not in narrow.plain
    assert "2h" not in narrow.plain
    assert "Platform Redesign Program With Long Descriptive Title" in narrow.plain

    link = BeadPlanLink(
        project="alpha",
        bead_id="alpha-1",
        bead_type=IssueType.PLAN,
        bead_status=Status.IN_PROGRESS,
        bead_tier=BeadTier.EPIC,
        bead_title="Program",
        bead_created_at="2026-12-18T12:00:00Z",
        reference="plan:202612/legend.md",
        path=str(plan_file),
        plan_tier="legend",
    )
    active_doc = ActivePlanDocument(
        project="alpha",
        document=LinkedPlanDocument(
            reference="plan:202612/legend.md",
            path=str(plan_file),
            content=VALID_LEGEND_PLAN,
            frontmatter={
                "title": "Active Legend Plan",
                "tier": "legend",
                "waves": "3",
                "create_time": "2026-12-18 12:00:00",
            },
            body="",
            error=None,
            signature=None,
        ),
        owner=link,
    )
    active_narrow = active_plan_text(active_doc, max_width=65)
    assert active_narrow.plain.startswith("✵ Active Legend Plan")
    assert "3 waves" not in active_narrow.plain

    archive_match = PlanSearchMatch(
        plan=Plan(
            source="repo",
            kind="legend",
            path=str(plan_file),
            relpath="202612/legend.md",
            name="legend",
            title="Archived Legend",
            status="done",
            created_at="2026-12-18T12:00:00Z",
            prompt_link="",
            summary="",
            body="",
            frontmatter={"tier": "legend", "status": "done", "waves": "3"},
        ),
        matched_fields=[],
        score=1.0,
    )
    arch_wide = archive_text(archive_match, max_width=120)
    assert arch_wide.plain.startswith("✵ Archived Legend")
    assert "3 waves" in arch_wide.plain
    arch_narrow = archive_text(archive_match, max_width=60)
    assert "3 waves" not in arch_narrow.plain
    assert "12-18" not in arch_narrow.plain
    assert "Archived Legend" in arch_narrow.plain

    # Non-Plan provider custom accent still overrides epic rows (no purple leakage)
    non_plan_epic = PlanSearchMatch(
        plan=Plan(
            source="repo",
            kind="epic",
            path=str(tmp_path / "epic.md"),
            relpath="202612/epic.md",
            name="epic",
            title="Provider Doc",
            status="done",
            created_at="2026-12-18T12:00:00Z",
            prompt_link="",
            summary="",
            body="",
            frontmatter={"tier": "epic"},
        ),
        matched_fields=[],
        score=1.0,
    )
    custom_arch = archive_text(non_plan_epic, accent="#058D1D")
    assert "#AF87FF" not in {str(span.style) for span in custom_arch.spans}

    # Filter bar, grouping, and filter index support legend
    assert "legend" in PlanFilterBar.STATIC_VALUE_COMPLETIONS["tier"]
    # Multi-tier snapshot exercises both the flat list and ("kind", "tier") banners
    tale_plan_file = tmp_path / "tale.md"
    tale_plan_file.write_text(VALID_TALE_PLAN, encoding="utf-8")
    tale_notif = _legend_notification(
        str(tale_plan_file),
        request_id="tale-req-1",
        action_data={"plan_tier": "tale"},
    )
    tale_proposal = PlanProposal(
        project="alpha",
        notification=tale_notif,
        title="Tale Item",
        tier="tale",
        age="1h ago",
        timestamp=tale_notif.timestamp,
        plan_path=str(tale_plan_file),
        content=VALID_TALE_PLAN,
        frontmatter={"title": "Tale Item", "tier": "tale"},
        body="",
        agent="alpha.plan",
        provider_model="claude/opus",
    )
    tale_link = BeadPlanLink(
        project="alpha",
        bead_id="alpha-2",
        bead_type=IssueType.PLAN,
        bead_status=Status.IN_PROGRESS,
        bead_tier=BeadTier.PLAN,
        bead_title="Tale",
        bead_created_at="2026-12-18T12:00:00Z",
        reference="plan:202612/tale.md",
        path=str(tale_plan_file),
        plan_tier="tale",
    )
    tale_active = ActivePlanDocument(
        project="alpha",
        document=LinkedPlanDocument(
            reference="plan:202612/tale.md",
            path=str(tale_plan_file),
            content=VALID_TALE_PLAN,
            frontmatter={"title": "Tale Active", "tier": "tale"},
            body="",
            error=None,
            signature=None,
        ),
        owner=tale_link,
    )
    tale_archive_match = PlanSearchMatch(
        plan=Plan(
            source="repo",
            kind="tale",
            path=str(tale_plan_file),
            relpath="202612/tale.md",
            name="tale",
            title="Archived Tale",
            status="done",
            created_at="2026-12-18T12:00:00Z",
            prompt_link="",
            summary="",
            body="",
            frontmatter={"tier": "tale"},
        ),
        matched_fields=[],
        score=1.0,
    )
    snapshot = PlansSnapshot(
        project="alpha",
        projects=("alpha",),
        display_names={"alpha": "Alpha"},
        beads_dirs={"alpha": None},
        plans_roots={"alpha": {"plans": str(tmp_path)}},
        workspace_dirs={"alpha": str(tmp_path)},
        proposals=(proposal, tale_proposal),
        active=(active_doc, tale_active),
        archive=(
            ProjectArchive("alpha", archive_match, "plans"),
            ProjectArchive("alpha", tale_archive_match, "plans"),
        ),
        bead_plan_links={("alpha", "alpha-1"): link, ("alpha", "alpha-2"): tale_link},
        linked_plan_documents={
            ("alpha", str(plan_file)): active_doc.document,
            ("alpha", str(tale_plan_file)): tale_active.document,
        },
        source_key=("alpha",),
        errors={},
    )
    index = build_plan_filter_index(snapshot)
    assert any("legend" in record.tier_labels for record in index.records)
    assert len([r for r in index.records if "legend" in r.tier_labels]) == 3

    by_kind = PaneGroupingModeDecl(
        id="by_kind",
        label="Kind",
        keys=("kind", "tier"),
    )
    options, _rows, known_keys = build_plan_options(
        snapshot,
        project_scope="alpha",
        loading=False,
        mode=by_kind,
    )
    assert ("proposal", "legend") in known_keys
    assert ("active", "legend") in known_keys
    assert ("archive", "legend") in known_keys
    banner_texts = [
        opt.prompt.plain if hasattr(opt.prompt, "plain") else str(opt.prompt)
        for opt in options
        if opt.id and opt.id.startswith("group:")
    ]
    assert any("Legend" in text for text in banner_texts)

    # Search with ("tale", "epic", "legend") discovers repo legend plans
    sdd_plans = tmp_path / "repo" / ".sase" / "plans" / "202612"
    sdd_plans.mkdir(parents=True)
    (sdd_plans / "legend.md").write_text(VALID_LEGEND_PLAN, encoding="utf-8")
    matches = search(
        None,
        kinds=("tale", "epic", "legend"),
        source=SOURCE_REPO,
        sort="recent",
        limit=10,
        repo_root=tmp_path / "repo",
        document_corpora=((sdd_plans.parent, "plans"),),
    )
    assert [m.plan.kind for m in matches] == ["legend"]


def test_beads_and_bead_preview_legend_and_research_display(tmp_path: Path) -> None:
    plans_root = tmp_path / "plans"
    plan_sub = plans_root / "202612"
    plan_sub.mkdir(parents=True)
    plan_file = plan_sub / "legend.md"
    plan_file.write_text(VALID_LEGEND_PLAN, encoding="utf-8")

    epic_issue = Issue(
        id="alpha-1",
        title="Legend Epic Bead",
        status=Status.IN_PROGRESS,
        issue_type=IssueType.PLAN,
        tier=BeadTier.EPIC,
        design="plan:202612/legend.md",
        created_at="2026-12-18T12:00:00Z",
    )
    links = build_bead_plan_links(
        "alpha",
        [epic_issue],
        workspace_dir=str(tmp_path),
        plans_root=plans_root,
    )
    link = links[("alpha", "alpha-1")]
    assert link.plan_tier == "legend"

    row_text = epic_text(
        epic_issue,
        (),
        expanded=False,
        project="alpha",
        ready_ids=frozenset(),
        blocked_ids=frozenset(),
        plan_link=True,
        plan_tier="legend",
    )
    assert "✵ legend" in row_text.plain

    snap = BeadsSnapshot(
        project="alpha",
        projects=("alpha",),
        display_names={"alpha": "Alpha"},
        beads_dirs={"alpha": None},
        workspace_dirs={"alpha": str(tmp_path)},
        tasks=(),
        epics=(ProjectBead("alpha", epic_issue),),
        phases_by_epic={("alpha", "alpha-1"): ()},
        ready_ids=frozenset(),
        blocked_ids=frozenset(),
        plan_links={("alpha", "alpha-1"): str(plan_file)},
        plan_tiers={("alpha", "alpha-1"): "legend"},
        plan_research={("alpha", "alpha-1"): ("research:202612/program_research.md",)},
        triage_gates={},
        source_key=("k",),
        errors={},
    )
    detail_plain = _render_plain(
        bead_properties_header(epic_issue, snap, project="alpha", project_name="Alpha")
    )
    assert "✵ LEGEND" in detail_plain
    assert "Research" in detail_plain
    assert "research:202612/program_research.md" in detail_plain

    preview = BeadPreview(
        issue=epic_issue,
        ancestors=(),
        children=(),
        depends_on=(),
        blocks=(),
        store=BeadStoreRef(
            project_key="alpha",
            project_label="Alpha",
            beads_dir=tmp_path / ".sase_beads",
            primary_workspace=tmp_path,
        ),
        plan_reference="plan:202612/legend.md",
        plan_source="self",
        plan_path=str(plan_file),
        plan_tier="legend",
        plan_research=(
            "research:202612/program_research.md",
            "docs/research/extra.md",
        ),
    )
    palette = bead_card_palette(None)
    title_plain = _render_plain(
        build_bead_title(
            epic_issue,
            project_label="Alpha",
            palette=palette,
            plan_tier=preview.plan_tier,
        )
    )
    meta_plain = _render_plain(build_bead_meta(preview))
    assert "✵ LEGEND" in title_plain
    assert "Research" in meta_plain
    assert "research:202612/program_research.md +1 more" in meta_plain


def test_agents_tab_legend_statuses_preview_and_help_modal() -> None:
    assert "LEGEND CREATED" in DISMISSABLE_STATUSES
    assert "LEGEND CREATED" in RESUMABLE_DONE_STATUSES
    assert _STATUS_OUTCOMES["LEGEND APPROVED"] == "epic_approved"
    assert _STATUS_OUTCOMES["LEGEND CREATED"] == "epic_approved"

    assert (
        plan_enrichment_status(
            plan_approved=True,
            plan_action="legend",
            plan_submitted=True,
            auto_approved=False,
        )
        == "LEGEND APPROVED"
    )
    assert (
        plan_enrichment_status(
            plan_approved=False,
            plan_action="legend_failed",
            plan_submitted=True,
            auto_approved=False,
        )
        == "LEGEND FAILED"
    )

    parent = Agent(
        agent_type=AgentType.RUNNING,
        cl_name="p",
        project_file="/tmp/p.gp",
        status="LEGEND APPROVED",
        start_time=datetime(2026, 12, 18, 12, 0, 0),
        plan_action="legend",
    )
    child = Agent(
        agent_type=AgentType.RUNNING,
        cl_name="p",
        project_file="/tmp/p.gp",
        status="RUNNING",
        start_time=datetime(2026, 12, 18, 12, 1, 0),
        parent_timestamp="20261218120000",
        role_suffix="--epic",
        agent_session_role="epic",
    )
    assert child.child_linkage is AgentChildLinkage.AGENT_SESSION_MEMBER
    assert active_approved_plan_handoff_status(parent, child) == "LEGEND APPROVED"
    assert _effective_tier(parent, None) == "legend"
    assert withheld_enter_label({"trigger": "legend_plan"}) == "View withheld plan"

    assert WORKFLOW_STATUS_STYLES["LEGEND"] == "#FF8700"
    assert WORKFLOW_STATUS_STYLES["LEGEND APPROVED"] == "#5FD7AF"
    assert WORKFLOW_STATUS_STYLES["LEGEND CREATED"] == "#5FD7AF"
    assert WORKFLOW_STATUS_STYLES["LEGEND FAILED"] == "#FF5F5F"

    for status, expected_style in (
        ("LEGEND", "bold #FF8700"),
        ("LEGEND APPROVED", "bold #5FD7AF"),
        ("LEGEND CREATED", "bold #5FD7AF"),
        ("LEGEND FAILED", "bold #FF5F5F"),
    ):
        row_text = Text()
        agent = Agent(
            agent_type=AgentType.RUNNING,
            cl_name="p",
            project_file="/tmp/p.gp",
            status=status,
            start_time=datetime(2026, 12, 18, 12, 0, 0),
        )
        append_agent_row_status(row_text, agent)
        assert any(
            span.style == expected_style
            and row_text.plain[span.start : span.end] == status
            for span in row_text.spans
        )

    auto_agent = Agent(
        agent_type=AgentType.RUNNING,
        cl_name="p",
        project_file="/tmp/p.gp",
        status="RUNNING",
        start_time=datetime(2026, 12, 18, 12, 0, 0),
        approve=True,
        auto_approve_plan_action="legend",
    )
    chip = _auto_approve_chip(auto_agent)
    assert chip is not None and chip.plain == "⚡ LEGEND"
    prefix_text = append_agent_row_prefix(auto_agent, is_selected=False)
    assert "⚡L" in prefix_text.plain

    notif = _legend_notification("/tmp/legend.md")
    debug_ctx = debug_context_from_notification(notif)
    assert _context_kind(debug_ctx) == "legend_plan"

    preview = agent_session_plan_preview_from_plan(
        PlanDisplay(
            authored_tier="legend",
            effective_tier="legend",
            title="Legend",
            goal="Ship program",
            actual_path="/tmp/legend.md",
            display_path="/tmp/legend.md",
            committed=True,
            exists=True,
            readable=True,
            frontmatter_readable=True,
            phase_availability="unavailable",
            phases=(),
        )
    )
    assert preview.kind == "legend"
    assert agent_session_plan_preview_label("legend") == "Legend"
    assert agent_session_plan_preview_accent("legend") == "#FF8700"

    # Help modal includes tier:legend, ⚡L, and R research preview within BOX_WIDTH
    from sase.ace.tui.keymaps import load_keymap_registry
    from sase.ace.tui.modals.help_modal.sections_render import add_section
    from sase.ace.tui.modals.help_modal.filter_model import FilteredRow

    km = load_keymap_registry({})
    artifact_secs = artifact_sections(km)
    mode_secs = mode_sections(km)
    ref_secs = reference_sections(km)
    all_rows = [
        (sec, r) for sec, rows in (*artifact_secs, *mode_secs, *ref_secs) for r in rows
    ]
    assert any(k == "tier:legend" for _sec, (k, _d) in all_rows)
    assert any(k == "⚡L" for _sec, (k, _d) in all_rows)
    assert any(k == "R" and "research" in d.lower() for _sec, (k, d) in all_rows)

    for title, rows in (*artifact_secs, *mode_secs, *ref_secs):
        legend_rows = [
            FilteredRow(key=k, description=d, key_runs=(), description_runs=())
            for k, d in rows
            if k in {"tier:legend", "⚡L", "R", "c / i / z"}
        ]
        if not legend_rows:
            continue
        out = Text()
        add_section(out, title, legend_rows)
        for line in out.plain.splitlines():
            if line:
                assert len(line) <= BOX_WIDTH + 2
