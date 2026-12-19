"""Compatibility exports for Config Center PNG visual snapshot helpers."""

from __future__ import annotations

from tests.ace.tui.visual._ace_config_center_config_helpers import (
    _build_view,
    _config_layers,
    _config_schema,
    _patch_config_view,
)
from tests.ace.tui.visual._ace_config_center_logs_helpers import (
    _seed_focused_error_log,
    _seed_logs_tab_files,
)
from tests.ace.tui.visual._ace_config_center_modal_helpers import (
    _open_config_modal,
    _open_logs_modal,
    _open_modal,
    _open_plugins_modal,
    _open_procs_modal,
    _open_projects_modal,
    _open_statistics_modal,
    _wait_for_plugins_detail,
)
from tests.ace.tui.visual._ace_config_center_plugins_helpers import (
    _PLUGINS_NOW,
    _agent_cli_history,
    _patch_plugins_catalog,
    _visual_incoming_commits,
)
from tests.ace.tui.visual._ace_config_center_procs_helpers import (
    _FIXED_TASK_NOW,
    _freeze_procs_clock,
    _seed_tasks_tab_queue,
)
from tests.ace.tui.visual._ace_config_center_projects_helpers import (
    _patch_project_records,
)
from tests.ace.tui.visual._ace_config_center_statistics_helpers import (
    _patch_statistics_empty,
    _patch_statistics_footprint,
    _patch_statistics_loading,
    _patch_statistics_perf_degraded,
    _patch_statistics_populated,
    _patch_statistics_projects_measuring_code,
    _patch_statistics_usage,
)
from tests.ace.tui.visual._ace_config_center_macro_helpers import (
    _patch_macro_sources,
)

__all__ = [
    "_FIXED_TASK_NOW",
    "_freeze_procs_clock",
    "_PLUGINS_NOW",
    "_agent_cli_history",
    "_build_view",
    "_config_layers",
    "_config_schema",
    "_open_config_modal",
    "_open_logs_modal",
    "_open_modal",
    "_open_plugins_modal",
    "_open_procs_modal",
    "_open_projects_modal",
    "_open_statistics_modal",
    "_patch_config_view",
    "_patch_plugins_catalog",
    "_patch_project_records",
    "_patch_statistics_empty",
    "_patch_statistics_footprint",
    "_patch_statistics_loading",
    "_patch_statistics_perf_degraded",
    "_patch_statistics_populated",
    "_patch_statistics_projects_measuring_code",
    "_patch_statistics_usage",
    "_patch_macro_sources",
    "_seed_focused_error_log",
    "_seed_logs_tab_files",
    "_seed_tasks_tab_queue",
    "_visual_incoming_commits",
    "_wait_for_plugins_detail",
]
