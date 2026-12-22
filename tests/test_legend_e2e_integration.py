"""End-to-end integration tests for ``tier: legend`` (sase-208.8).

A sase-1yx-shaped fixture (4 ``xlarge`` child-epic phases, 1 ``large`` Rails
support phase, 6 remaining prep/pilot/go-live support phases, 6 waves)
exercises proposal, gate review, archive/launch, clan summary, and CLI
across the landed Wave 3 slices.

Pytest collects the focused ``test_legend_e2e_integration_*`` modules directly;
this facade preserves the original module path for callers that import the
public test functions.
"""

from __future__ import annotations

from tests.test_legend_e2e_integration_beads import (
    test_archive_launch_research_lineage_and_bead_read,
    test_canceled_child_epic_leaves_parent_phase_open,
    test_clan_summary_1yx_progress_excludes_incidental_child_epic,
    test_legend_decisions_load_in_bead_read_and_handoff,
)
from tests.test_legend_e2e_integration_cli import (
    test_cli_list_show_search_and_stats_count_legend,
)
from tests.test_legend_e2e_integration_review import (
    test_1yx_fixture_validates_in_authoring_and_archived_modes,
    test_legend_edit_cannot_drop_research_or_xlarge_phases,
    test_legend_gate_spec_parks_human_review_with_1yx_counts,
    test_legend_modal_renders_1yx_review_subheader_and_research_binding,
    test_propose_guardrails_reject_invalid_legend_and_park_human_review,
)
from tests.test_legend_e2e_integration_tier_parity import (
    test_legend_associations_artifact_ref_and_completions,
    test_legend_display_model_row_task_parent_and_status_parity,
    test_legend_escalation_adopt_and_cli_escalate_preserve_tier,
)

__test__ = False

__all__ = [
    "test_1yx_fixture_validates_in_authoring_and_archived_modes",
    "test_archive_launch_research_lineage_and_bead_read",
    "test_canceled_child_epic_leaves_parent_phase_open",
    "test_clan_summary_1yx_progress_excludes_incidental_child_epic",
    "test_cli_list_show_search_and_stats_count_legend",
    "test_legend_associations_artifact_ref_and_completions",
    "test_legend_decisions_load_in_bead_read_and_handoff",
    "test_legend_display_model_row_task_parent_and_status_parity",
    "test_legend_edit_cannot_drop_research_or_xlarge_phases",
    "test_legend_escalation_adopt_and_cli_escalate_preserve_tier",
    "test_legend_gate_spec_parks_human_review_with_1yx_counts",
    "test_legend_modal_renders_1yx_review_subheader_and_research_binding",
    "test_propose_guardrails_reject_invalid_legend_and_park_human_review",
]
