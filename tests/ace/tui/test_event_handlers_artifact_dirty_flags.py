"""Artifact-change dirty flag routing tests.

Split facade: the tests now live in
``test_event_handlers_artifact_dirty_flags_markers`` and
``test_event_handlers_artifact_dirty_flags_paths``. This module
re-exports the public names so the original import path keeps working. It
collects no tests itself.
"""

from __future__ import annotations

from tests.ace.tui.test_event_handlers_artifact_dirty_flags_markers import (
    test_agent_directory_refresh_pulse_marks_agents_dirty_with_exact_dir,
    test_agent_directory_refresh_pulse_schedules_exact_delta,
    test_artifact_change_marks_agents_dirty_for_loader_visible_markers,
    test_artifact_change_marks_all_surfaces_dirty,
    test_artifact_change_marks_only_agents_dirty_for_done_marker,
    test_artifact_day_shard_path_does_not_poison_deltas,
    test_artifact_day_shard_path_does_not_poison_queued_delta,
    test_artifact_delta_queue_accepts_large_runner_burst,
    test_artifact_delta_queue_overflow_uses_broad_fallback,
    test_artifact_month_shard_path_does_not_poison_deltas,
    test_delta_dirs_arriving_during_broad_load_survive_acknowledgment,
    test_exact_delta_ack_waits_for_apply_and_keeps_other_token_drift,
    test_known_marker_change_schedules_artifact_delta_not_broad_load,
    test_mixed_unmapped_artifact_path_keeps_mapped_delta,
    test_project_refresh_pulses_do_not_mark_agents_dirty,
    test_project_refresh_pulses_do_not_poison_queued_delta,
    test_project_refresh_pulses_do_not_schedule_agents_load,
)
from tests.ace.tui.test_event_handlers_artifact_dirty_flags_paths import (
    test_artifact_change_does_not_schedule_agent_load_for_notifications,
    test_artifact_change_ignores_non_loader_artifact_content,
    test_artifact_change_marks_agents_dirty_for_likely_agent_root_directory,
    test_artifact_change_mixed_marker_and_content_marks_agents_dirty,
    test_artifact_change_schedules_only_patches_for_bead_file,
    test_artifact_change_schedules_only_patches_for_project_directory_noise,
    test_artifact_change_schedules_only_patches_for_project_file,
    test_artifact_change_uses_cached_sdd_beads_dir_for_local_store,
    test_artifact_dir_deletion_schedules_delta_not_broad_load,
    test_existing_moved_artifact_dir_schedules_exact_delta,
    test_expired_self_deletion_registry_entry_does_not_suppress_path,
    test_registered_self_deletion_marker_path_is_dropped,
    test_registered_self_deletion_path_is_dropped,
    test_selection_navigation_does_not_trigger_refresh_work,
)

__test__ = False

__all__ = [
    "test_agent_directory_refresh_pulse_marks_agents_dirty_with_exact_dir",
    "test_agent_directory_refresh_pulse_schedules_exact_delta",
    "test_artifact_change_does_not_schedule_agent_load_for_notifications",
    "test_artifact_change_ignores_non_loader_artifact_content",
    "test_artifact_change_marks_agents_dirty_for_likely_agent_root_directory",
    "test_artifact_change_marks_agents_dirty_for_loader_visible_markers",
    "test_artifact_change_marks_all_surfaces_dirty",
    "test_artifact_change_marks_only_agents_dirty_for_done_marker",
    "test_artifact_change_mixed_marker_and_content_marks_agents_dirty",
    "test_artifact_change_schedules_only_patches_for_bead_file",
    "test_artifact_change_schedules_only_patches_for_project_directory_noise",
    "test_artifact_change_schedules_only_patches_for_project_file",
    "test_artifact_change_uses_cached_sdd_beads_dir_for_local_store",
    "test_artifact_day_shard_path_does_not_poison_deltas",
    "test_artifact_day_shard_path_does_not_poison_queued_delta",
    "test_artifact_delta_queue_accepts_large_runner_burst",
    "test_artifact_delta_queue_overflow_uses_broad_fallback",
    "test_artifact_dir_deletion_schedules_delta_not_broad_load",
    "test_artifact_month_shard_path_does_not_poison_deltas",
    "test_delta_dirs_arriving_during_broad_load_survive_acknowledgment",
    "test_exact_delta_ack_waits_for_apply_and_keeps_other_token_drift",
    "test_existing_moved_artifact_dir_schedules_exact_delta",
    "test_expired_self_deletion_registry_entry_does_not_suppress_path",
    "test_known_marker_change_schedules_artifact_delta_not_broad_load",
    "test_mixed_unmapped_artifact_path_keeps_mapped_delta",
    "test_project_refresh_pulses_do_not_mark_agents_dirty",
    "test_project_refresh_pulses_do_not_poison_queued_delta",
    "test_project_refresh_pulses_do_not_schedule_agents_load",
    "test_registered_self_deletion_marker_path_is_dropped",
    "test_registered_self_deletion_path_is_dropped",
    "test_selection_navigation_does_not_trigger_refresh_work",
]
