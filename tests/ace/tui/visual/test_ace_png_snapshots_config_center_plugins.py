"""sase's TUI PNG visual snapshots for Config Center Updates tab list states.

This module is a facade: the tests live in the ``*_headers``, ``*_agent_clis``,
and ``*_details`` modules with shared helpers in
``_ace_config_center_plugins_png_snapshot_shared``. The public names are
re-exported here so the original import path keeps working.
"""

from __future__ import annotations

import pytest

from tests.ace.tui.visual.test_ace_png_snapshots_config_center_plugins_agent_clis import (
    test_config_center_agent_clis_history_all_png_snapshot,
    test_config_center_agent_clis_history_empty_png_snapshot,
    test_config_center_agent_clis_history_png_snapshot,
    test_config_center_agent_clis_marked_png_snapshot,
    test_config_center_agent_clis_update_preview_png_snapshot,
)
from tests.ace.tui.visual.test_ace_png_snapshots_config_center_plugins_details import (
    test_config_center_plugins_community_detail_png_snapshot,
    test_config_center_plugins_dev_update_available_png_snapshot,
    test_config_center_plugins_empty_png_snapshot,
    test_config_center_plugins_loading_png_snapshot,
    test_config_center_plugins_long_description_png_snapshot,
    test_config_center_plugins_offline_png_snapshot,
    test_config_center_plugins_tab_commands_png_snapshot,
    test_config_center_plugins_verbose_png_snapshot,
    test_config_center_updates_marks_hidden_by_filter_png_snapshot,
)
from tests.ace.tui.visual.test_ace_png_snapshots_config_center_plugins_headers import (
    test_config_center_plugins_tab_png_snapshot,
    test_config_center_updates_all_current_png_snapshot,
    test_config_center_updates_core_update_available_png_snapshot,
    test_config_center_updates_digest_png_snapshot,
    test_config_center_updates_failed_source_header_png_snapshot,
    test_config_center_updates_tab_overflow_png_snapshot,
)

pytestmark = pytest.mark.visual

__test__ = False

__all__ = [
    "test_config_center_agent_clis_history_all_png_snapshot",
    "test_config_center_agent_clis_history_empty_png_snapshot",
    "test_config_center_agent_clis_history_png_snapshot",
    "test_config_center_agent_clis_marked_png_snapshot",
    "test_config_center_agent_clis_update_preview_png_snapshot",
    "test_config_center_plugins_community_detail_png_snapshot",
    "test_config_center_plugins_dev_update_available_png_snapshot",
    "test_config_center_plugins_empty_png_snapshot",
    "test_config_center_plugins_loading_png_snapshot",
    "test_config_center_plugins_long_description_png_snapshot",
    "test_config_center_plugins_offline_png_snapshot",
    "test_config_center_plugins_tab_commands_png_snapshot",
    "test_config_center_plugins_tab_png_snapshot",
    "test_config_center_plugins_verbose_png_snapshot",
    "test_config_center_updates_all_current_png_snapshot",
    "test_config_center_updates_core_update_available_png_snapshot",
    "test_config_center_updates_digest_png_snapshot",
    "test_config_center_updates_failed_source_header_png_snapshot",
    "test_config_center_updates_marks_hidden_by_filter_png_snapshot",
    "test_config_center_updates_tab_overflow_png_snapshot",
]
