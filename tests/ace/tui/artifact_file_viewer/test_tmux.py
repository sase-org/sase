"""Compatibility facade for tmux viewer tests.

The concrete tests live in focused modules. Keep their original import path
available without collecting the re-exported tests a second time.
"""

from __future__ import annotations

from .test_tmux_decoration import (
    test_artifact_file_viewer_notifies_parent_pid_on_exit,
    test_tmux_artifact_decoration_failure_does_not_block_viewing,
    test_tmux_artifact_decoration_snapshots_sets_and_restores,
    test_tmux_artifact_decoration_uses_explicit_origin_pane,
)
from .test_tmux_helpers import (
    test_artifact_file_viewer_module_command_raises_value_error_on_missing_path,
    test_tmux_pane_close_refuses_current_pane,
    test_tmux_pane_helpers_check_and_kill_tracked_pane,
    test_tmux_pane_view_warns_instead_of_crashing_on_missing_path,
    test_tmux_select_pane_helper_focuses_pane,
    test_tmux_select_pane_helper_surfaces_failure,
    test_tmux_zoom_helper_surfaces_failure,
    test_tmux_zoom_helper_toggles_current_tmux_pane,
    test_tmux_zoom_helper_uses_current_pane_without_tmux_pane_env,
)
from .test_tmux_launch import (
    test_tmux_detection_returns_false_outside_tmux,
    test_tmux_pane_launch_invokes_multi_artifact_entrypoint,
    test_tmux_pane_launch_invokes_split_window_with_module_entrypoint,
    test_tmux_pane_launch_passes_launch_context_env,
    test_tmux_pane_launch_passes_notify_pid_env_when_available,
    test_tmux_pane_launch_passes_return_pane_env_when_available,
    test_tmux_pane_launch_timeout_surfaces_warning,
    test_tmux_pane_launch_warns_when_tmux_is_unavailable,
    test_tmux_pane_launch_with_zoom_failure_preserves_live_pane,
    test_tmux_pane_launch_with_zoom_resizes_returned_pane,
    test_tmux_pane_preflights_missing_pdftoppm_before_splitting,
)

__all__ = (
    "test_artifact_file_viewer_module_command_raises_value_error_on_missing_path",
    "test_artifact_file_viewer_notifies_parent_pid_on_exit",
    "test_tmux_artifact_decoration_failure_does_not_block_viewing",
    "test_tmux_artifact_decoration_snapshots_sets_and_restores",
    "test_tmux_artifact_decoration_uses_explicit_origin_pane",
    "test_tmux_detection_returns_false_outside_tmux",
    "test_tmux_pane_helpers_check_and_kill_tracked_pane",
    "test_tmux_pane_close_refuses_current_pane",
    "test_tmux_pane_launch_invokes_multi_artifact_entrypoint",
    "test_tmux_pane_launch_invokes_split_window_with_module_entrypoint",
    "test_tmux_pane_launch_passes_launch_context_env",
    "test_tmux_pane_launch_passes_notify_pid_env_when_available",
    "test_tmux_pane_launch_passes_return_pane_env_when_available",
    "test_tmux_pane_launch_timeout_surfaces_warning",
    "test_tmux_pane_launch_warns_when_tmux_is_unavailable",
    "test_tmux_pane_launch_with_zoom_failure_preserves_live_pane",
    "test_tmux_pane_launch_with_zoom_resizes_returned_pane",
    "test_tmux_pane_preflights_missing_pdftoppm_before_splitting",
    "test_tmux_pane_view_warns_instead_of_crashing_on_missing_path",
    "test_tmux_select_pane_helper_focuses_pane",
    "test_tmux_select_pane_helper_surfaces_failure",
    "test_tmux_zoom_helper_surfaces_failure",
    "test_tmux_zoom_helper_toggles_current_tmux_pane",
    "test_tmux_zoom_helper_uses_current_pane_without_tmux_pane_env",
)

__test__ = False
