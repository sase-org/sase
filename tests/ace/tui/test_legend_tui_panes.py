"""Unit and integration tests for Legend Plan Tier pane and tab surfaces (Phase 6)."""

from __future__ import annotations

from datetime import datetime
from pathlib import Path

from rich.text import Text

from sase.ace.tui._artifact_tab_model import PaneGroupingModeDecl
from sase.ace.tui.modals.bead_preview_render import (
    bead_card_palette,
    build_bead_meta,
    build_bead_title,
)
from sase.ace.tui.modals.gate_debug_modal import _context_kind
from sase.ace.tui.modals.help_modal.agents_mode_sections import mode_sections
from sase.ace.tui.modals.help_modal.agents_reference_sections import reference_sections
from sase.ace.tui.modals.help_modal.binding_common import BOX_WIDTH
from sase.ace.tui.modals.help_modal.patches_artifact_bindings import (
    artifact_sections,
)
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
from sase.notification_gates.debug import debug_context_from_notification
from sase.plan_search.facade import SOURCE_REPO, search
from sase.plan_search.model import Plan, PlanSearchMatch
from sase.sdd.plan_display import PlanDisplay
from sase.sdd.plan_research import PlanResearchEntry
from tests.ace.tui._legend_tui_review_helpers import legend_notification, render_plain
from tests.plan_validation_helpers import VALID_LEGEND_PLAN, VALID_TALE_PLAN


def test_plans_pane_legend_styling_narrow_width_grouping_and_search(
    tmp_path: Path,
) -> None:
    plan_file = tmp_path / "legend_program.md"
    plan_file.write_text(VALID_LEGEND_PLAN, encoding="utf-8")
    notif = legend_notification(str(plan_file))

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
    tale_notif = legend_notification(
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
        plan_research={
            ("alpha", "alpha-1"): (
                PlanResearchEntry("research:202612/program_research.md", "Sets it"),
            )
        },
        triage_gates={},
        source_key=("k",),
        errors={},
    )
    detail_plain = render_plain(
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
            PlanResearchEntry("research:202612/program_research.md", "Sets it"),
            PlanResearchEntry("docs/research/extra.md", None),
        ),
    )
    palette = bead_card_palette(None)
    title_plain = render_plain(
        build_bead_title(
            epic_issue,
            project_label="Alpha",
            palette=palette,
            plan_tier=preview.plan_tier,
        )
    )
    meta_plain = render_plain(build_bead_meta(preview))
    assert "✵ LEGEND" in title_plain
    assert "Research" in meta_plain
    for text in ("research:202612/program_research.md", "Sets it", "extra.md"):
        assert text in meta_plain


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

    notif = legend_notification("/tmp/legend.md")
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
