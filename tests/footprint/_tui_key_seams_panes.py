"""Pane key handlers and list activation seam coverage."""

from __future__ import annotations

from collections.abc import Callable
from types import SimpleNamespace
from typing import Any

import pytest
from textual.events import Key

from sase.ace.testing import AcePage
from sase.ace.tui.modals.config_center_modal import ConfigCenterModal
from sase.ace.tui.modals.machines_pane import MachinesPane
from sase.ace.tui.modals.memory_pane import MemoryPane
from sase.ace.tui.modals.project_inventory_panes import RepoInventoryPane
from sase.ace.tui.modals.projects_pane import ProjectsPane
from sase.ace.tui.modals.tool_runs_pane import ToolRunsPane
from sase.ace.tui.widgets.artifacts.beads_pane import ArtifactsBeadsPane
from sase.ace.tui.widgets.artifacts.commits_pane import CommitsPane
from sase.ace.tui.widgets.artifacts.files_pane import ArtifactsFilesPane
from sase.ace.tui.widgets.artifacts.plans_pane import ArtifactsDocumentsPane
from tests.ace.tui._projects_pane_test_helpers import (
    focus_projects_filter,
    patch_panes,
)
from tests.footprint._tui_recorder import TuiRecorder, bundled_registry
from tests.footprint._tui_key_seams_support import Hits, pane_stub


# ---------------------------------------------------------------------------
# Panes that handle configured keys before Textual checks bindings
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "field", ["cycle_subtab", "cycle_subtab_reverse", "toggle_scope", "reload"]
)
def test_tools_pane_key_handler_records_its_configured_keys(field: str) -> None:
    recorder = TuiRecorder()
    pane = pane_stub(ToolRunsPane, recorder, "tool_runs")
    pane.on_key(Key(getattr(bundled_registry().tool_runs, field), None))
    assert recorder.hits == [(f"tui:tool_runs.{field}", "key")]


def test_machines_pane_key_handler_records_the_filter_key() -> None:
    recorder = TuiRecorder()
    pane = pane_stub(
        MachinesPane, recorder, "machines", _filter_has_focus=lambda _self: False
    )
    pane.on_key(Key(bundled_registry().machines.focus_filter, None))
    assert recorder.hits == [("tui:machines.focus_filter", "key")]


def test_memory_timeline_hidden_key_is_recorded() -> None:
    recorder = TuiRecorder()
    pane = pane_stub(MemoryPane, recorder, "memory", parent=None, _lens="timeline")
    pane.on_key(Key("full_stop", "."))
    assert recorder.hits == [("tui:memory.history_toggle_hidden", "key")]


async def test_projects_pane_keys_record_once_each(
    hits: Hits, monkeypatch: pytest.MonkeyPatch
) -> None:
    patch_panes(monkeypatch)
    async with AcePage() as page:
        modal = ConfigCenterModal(initial_tab="projects")
        page.app.push_screen(modal)
        await page.expect_modal("ConfigCenterModal")
        await page.wait_for(lambda _s: bool(modal.query("#projects")))
        pane = modal.query_one("#projects", ProjectsPane)
        await page.wait_for(lambda _s: page.app.focused is not None)

        async def press(key: str, field: str) -> None:
            hits.clear()
            await page.press(key)
            await page.pause()
            assert hits == {(f"tui:projects.{field}", "key"): 1}, key

        # Typed into the filter, the bracket keys reach the pane's own handler.
        await focus_projects_filter(page)
        await press("right_square_bracket", "cycle_subtab")
        assert pane._active_subtab == "repos"

        repos = pane.query_one(RepoInventoryPane)
        repos.set_project_filter("alpha")
        repos.focus_default()
        await page.pause()
        await press("R", "reload")
        await press("escape", "clear_project_filter")
        await press("left_square_bracket", "cycle_subtab_reverse")
        await press("R", "reload")


# ---------------------------------------------------------------------------
# Enter on an Artifacts list
# ---------------------------------------------------------------------------


def _commits(pane: Any, event: Any) -> None:
    CommitsPane.on_commits_timeline_open_requested(pane, event)


@pytest.mark.parametrize(
    ("handler", "action"),
    [
        (ArtifactsBeadsPane._on_option_selected, "beads_view_selected"),
        (ArtifactsDocumentsPane._on_option_selected, "plans_view_selected"),
        (ArtifactsFilesPane._on_option_selected, "files_view_selected"),
        (_commits, "stitches_view_selected"),
    ],
)
def test_opening_a_list_entry_records_the_view_key(
    handler: Callable[[Any, Any], None], action: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A focused list consumes Enter, so ``run_action`` never sees the key."""
    recorder: Any = TuiRecorder()
    recorder.action_beads_view_selected = lambda: None
    recorder.action_files_view_selected = lambda: None
    recorder.push_screen = lambda _screen: None
    pane = SimpleNamespace(
        app=recorder,
        open_commit=lambda _index: None,
        selected_preview=lambda: SimpleNamespace(),
    )
    event = SimpleNamespace(stop=lambda: None, commit_index=0)
    monkeypatch.setattr(
        "sase.ace.tui.modals.preview_panel_modal.PreviewPanelModal",
        lambda payload: payload,
    )
    handler(pane, event)
    assert recorder.hits == [(f"tui:app.{action}", "key")]
