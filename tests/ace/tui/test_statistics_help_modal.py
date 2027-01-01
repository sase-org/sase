"""Completeness guards for contextual Statistics help."""

from __future__ import annotations

from sase.ace.tui.keymaps import StatisticsPaneKeymaps
from sase.ace.tui.keymaps.types import _STATISTICS_BINDING_META
from sase.ace.tui.modals.statistics_help_modal import StatisticsHelpModal
from sase.ace.tui.modals.statistics_pane_data import (
    STATISTICS_VIEW_SPECS,
    StatisticsView,
    VIEW_DESCRIPTIONS,
    VIEW_LABELS,
    VIEW_ORDER,
)
from sase.ace.tui.modals.statistics_pane_legends import VIEW_LEGENDS
from sase.stats.ranges import StatsRange


def _modal(current_view: StatisticsView = "overview") -> StatisticsHelpModal:
    return StatisticsHelpModal(
        current_view=current_view,
        selected_range=StatsRange(100, 200, "exact range", "Last 7 days"),
        projects_group_by="project",
        macros_group_by="usage",
        project_label="All projects",
        generated_at=150.0,
        keymaps=StatisticsPaneKeymaps(),
    )


def test_help_documents_every_statistics_view_and_legend() -> None:
    from sase.ace.tui.modals.statistics_view_picker_model import (
        STATISTICS_VIEW_DIGIT_MAP,
    )
    from sase.stats.registry import STATISTICS_VIEW_BY_ID

    modal = _modal()
    views = modal._views_text().plain
    glossary = modal._glossary_text().plain

    for view in VIEW_ORDER:
        digit = STATISTICS_VIEW_DIGIT_MAP.get(view)
        prefix = f"{digit} " if digit else "  "
        assert (
            f"{prefix}{STATISTICS_VIEW_BY_ID[view].glyph} {VIEW_LABELS[view]}" in views
        )
        assert VIEW_LABELS[view] in views
        assert VIEW_DESCRIPTIONS[view] in views
        assert VIEW_LABELS[view] in glossary
        for legend in VIEW_LEGENDS[view]:
            assert legend.term in glossary
            assert legend.meaning in glossary
    assert "●" in views
    assert "(current)" in views


def test_help_lists_canonical_full_descriptions_not_compact_variants() -> None:
    modal = _modal("perf")
    views = modal._views_text().plain
    for spec in STATISTICS_VIEW_SPECS:
        assert f" — {spec.description}" in views
        assert spec.description == VIEW_DESCRIPTIONS[spec.id]
        if spec.compact_description != spec.description:
            assert f" — {spec.compact_description}" not in views


def test_help_documents_every_statistics_binding_and_current_scope() -> None:
    modal = _modal()
    controls = modal._controls_text().plain

    for action, description in _STATISTICS_BINDING_META:
        if action in {
            "cycle_group",
            "cycle_actor",
            "next_row",
            "prev_row",
            "open_row",
            "drill_up",
            "find_feature",
            "copy_feature_id",
            "keep_feature",
            "later_feature",
            "cut_feature",
            "undo_feature_decision",
            "finish_footprint_review",
            "focus_macro",
            "clear_macro_focus",
        }:
            assert description not in controls
        else:
            assert description in controls
    assert "Last 7 days · exact range" in controls
    assert "yesterday" in controls
    assert "Switch View — press v / 0 to open picker" in controls
    assert "digits 1-9 jump when empty" in controls
    assert "Enter selects, Esc cancels" in controls
    assert "returns to Last when available" in controls
    assert "next ranked project (seeded); current: All projects" in controls
    assert "previous ranked project (seeded); current: All projects" in controls


def test_help_group_control_is_visible_only_for_grouping_views() -> None:
    for view in VIEW_ORDER:
        controls = _modal(view)._controls_text().plain
        if view == "projects":
            assert "Group By — Projects · By Project" in controls
        elif view == "macros":
            assert "Group By — Macros · By Usage" in controls
        elif view == "perf":
            assert "Group By — Perf · By Subsystem" in controls
        elif view == "footprint":
            assert "Group By — Footprint · Map" in controls
            assert "Footprint Actor — current actor: you" in controls
            assert "Next Footprint Row" in controls
            assert "Find Feature — find any catalog feature" in controls
            assert "Copy Feature ID — copy the selected feature ID" in controls
        elif view == "usage":
            assert "Group By — Usage · Weekly Windows" in controls
            assert "Next Row — move down in the Usage provider or window list" in (
                controls
            )
            assert "Previous Row — move up in the Usage provider or window list" in (
                controls
            )
            assert "Open Provider — drill into the selected provider" in controls
            usage_methodology = _modal("usage")._usage_methodology_text().plain
            assert "~/.sase/provider_usage_history.sqlite" in usage_methodology
            assert "never summed or averaged" in usage_methodology
        else:
            assert "Group By" not in controls


def test_help_macro_controls_are_visible_only_on_macros() -> None:
    for view in VIEW_ORDER:
        controls = _modal(view)._controls_text().plain
        if view == "macros":
            assert "Focus Macro — choose from loaded macros" in controls
            assert "Clear Macro Focus — return to All macros" in controls
        else:
            assert "Focus Macro" not in controls
            assert "Clear Macro Focus" not in controls


def test_help_explains_runner_eligibility_windows_and_capacity_caveats() -> None:
    methodology = _modal()._runner_methodology_text().plain

    for phrase in (
        "a live parallel session member",
        "post-handoff follow-up",
        "Carry-in agents and live agents",
        "Question waits that release a runner slot",
        "plan-review waits remain occupied",
        "Zero occupancy",
        "time-weighted",
        "earliest valid recorded runner segment",
        "filter is applied before concurrency",
        "Malformed rows, invalid bounds",
        "lanes without trustworthy ends",
        "user-hidden rows",
        "today's effective global reference",
        "including a live temporary override",
        "not a historical limit or project-specific capacity",
    ):
        assert phrase in methodology


def test_help_explains_macro_counting_methodology() -> None:
    methodology = _modal()._macro_methodology_text().plain

    for phrase in (
        "launch-boundary macros.json",
        "before prompt expansion",
        "Workflow step-template references are excluded",
        "A run counts once per macro name",
        "Refs counts argument variants separately",
        "other macros referenced in the same run",
        "attributed to every agent the swarm launched",
        "attribution is forward-only",
        "project filter is applied before aggregation",
        "artifact index has been rebuilt at its current schema",
    ):
        assert phrase in methodology


def test_help_explains_perf_methodology() -> None:
    methodology = _modal()._perf_methodology_text().plain

    for phrase in (
        "Nearest-rank on the sorted sample",
        "round(q * (n - 1))",
        "JKPerfTimer.summary()",
        "linear interpolation between cumulative histogram bucket bounds",
        "not a nearest-rank sample",
        "telemetry.health_thresholds",
        "p95_latency_*",
        "error_rate_*",
        "sase telemetry health",
        "ok below 2s",
        "warn below 5s",
        "warn on any hitch",
        "critical on any stall",
        "not project-scoped",
        "never by project",
        "TUI perf logs carry no project",
        "not comparable with the run counts on Overview, Projects, or Macros",
        "rolls raw samples up after 48 hours",
        "byte-bounded",
        "All time means as far back as the retained data goes",
        "SASE_TUI_PERF",
        "SASE_TUI_TRACE",
        "SASE_TUI_HEAP",
        "does not parse the probe files",
        "Launch p95",
        "Startup and stall medians",
    ):
        assert phrase in methodology
    assert "Launch, and stall medians" not in methodology


def test_help_handles_unbound_and_letter_remapped_picker_keys() -> None:
    unbound_modal = StatisticsHelpModal(
        current_view="overview",
        selected_range=StatsRange(100, 200, "exact range", "Last 7 days"),
        projects_group_by="project",
        macros_group_by="usage",
        project_label="All projects",
        generated_at=150.0,
        keymaps=StatisticsPaneKeymaps(select_view="unbound", help="unbound"),
    )
    controls = unbound_modal._controls_text().plain
    assert "Switch View" not in controls
    assert "Help — this contextual guide" not in controls
    assert "like ;" not in controls
    assert "press ' to open picker; empty ' returns to Last when available" in controls
    assert not any(line.startswith("   ") for line in controls.splitlines())

    letter_modal = StatisticsHelpModal(
        current_view="overview",
        selected_range=StatsRange(100, 200, "exact range", "Last 7 days"),
        projects_group_by="project",
        macros_group_by="usage",
        project_label="All projects",
        generated_at=150.0,
        keymaps=StatisticsPaneKeymaps(jump_to_entry="z"),
    )
    letter_controls = letter_modal._controls_text().plain
    assert "empty z returns to Last" not in letter_controls
    assert (
        "press z to open picker like v / 0; "
        "type to filter or press Enter for Last when available; Esc cancels"
        in letter_controls
    )
