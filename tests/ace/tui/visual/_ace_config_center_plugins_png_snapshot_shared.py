"""Shared Config Center Updates PNG snapshot helpers.

Public helpers for the ``test_ace_png_snapshots_config_center_plugins*``
split. This module is private (``_``-prefixed); the helpers are public so
each split test module can import them without importing a ``_``-prefixed
name across modules.
"""

from __future__ import annotations

import pytest

from tests.ace.tui._plugins_browser_pane_helpers import (
    _catalog as default_catalog,
    _highlight_row as highlight_row,
)
from tests.ace.tui.test_plugins_browser_pane import (
    _all_current_catalog as all_current_catalog,
    _core_versions as core_versions,
    _entry as entry,
    _uv_tool as uv_tool,
)
from tests.ace.tui.visual._ace_config_center_png_snapshot_helpers import (
    _PLUGINS_NOW as PLUGINS_NOW,
    _agent_cli_history as agent_cli_history,
    _build_view,
    _config_layers,
    _config_schema,
    _open_modal as open_modal,
    _open_plugins_modal as open_plugins_modal,
    _patch_config_view,
    _patch_macro_sources,
    _patch_plugins_catalog as patch_plugins_catalog,
    _wait_for_plugins_detail as wait_for_plugins_detail,
)
from tests.ace.tui.visual._ace_png_snapshot_helpers import patch_startup_loaders


def patch_plugins_view(monkeypatch: pytest.MonkeyPatch) -> None:
    patch_startup_loaders(monkeypatch)
    _patch_macro_sources(monkeypatch)
    _patch_config_view(monkeypatch, _build_view(_config_schema(), _config_layers()))


__all__ = [
    "PLUGINS_NOW",
    "agent_cli_history",
    "all_current_catalog",
    "core_versions",
    "default_catalog",
    "entry",
    "highlight_row",
    "open_modal",
    "open_plugins_modal",
    "patch_plugins_catalog",
    "patch_plugins_view",
    "uv_tool",
    "wait_for_plugins_detail",
]
