"""Key mode, command, framework action, and scope seam coverage."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from textual.app import App
from textual.events import Key
from textual.widgets import Button, Input, OptionList

from sase.ace.testing import AcePage
from sase.ace.tui._app_watchers_footprint import note_scoped_key
from sase.ace.tui.modals.command_palette_modal import CommandPaletteModal
from sase.ace.tui.modals.plan_approval_modal import PlanApprovalModal
from sase.ace.tui.modals.project_select_modal import ProjectSelectModal
from tests.ace.tui.command_line._transcript_blocks_shared import (
    open_seeded_panel,
    to_normal,
)
from tests.footprint._tui_recorder import TuiRecorder
from tests.footprint._tui_key_seams_support import Hits, agent


# ---------------------------------------------------------------------------
# Gate dialogs
# ---------------------------------------------------------------------------


async def test_plan_approval_key_records_one_gate_hit(
    hits: Hits, tmp_path: Path
) -> None:
    plan = tmp_path / "plan.md"
    plan.write_text("# Plan\n", encoding="utf-8")
    async with AcePage() as page:
        page.app.push_screen(PlanApprovalModal(str(plan), plan_content="# Plan\n"))
        await page.expect_modal("PlanApprovalModal")
        hits.clear()

        await page.press("j")
        await page.pause()

        assert hits == {("tui:gate.next_control", "key"): 1}


# ---------------------------------------------------------------------------
# Copy as
# ---------------------------------------------------------------------------


async def test_copy_as_picks_record_the_group_that_was_open(
    hits: Hits, monkeypatch: pytest.MonkeyPatch
) -> None:
    async with AcePage(initial_tab="agents") as page:
        app = page.app
        monkeypatch.setattr(app, "_get_selected_agent", lambda: agent("copied"))
        handled: list[str] = []
        original = app._handle_copy_key

        def handle(key: str) -> bool:
            handled.append(key)
            app._copy_mode_active = False
            app._restore_copy_footer()
            return True

        monkeypatch.setattr(app, "_handle_copy_key", handle)

        # ``s`` is the snapshot key in every copy group.
        await page.press("%")
        await page.expect_modal("CopyAsModal")
        hits.clear()
        await page.press("s")
        await page.expect_no_modal()
        await page.pause()
        assert handled == ["s"]
        assert hits == {("tui:copy.agents.snapshot", "mode"): 1}

        # Cancelling picks nothing.
        monkeypatch.setattr(app, "_handle_copy_key", original)
        await page.press("%")
        await page.expect_modal("CopyAsModal")
        hits.clear()
        await page.press("escape")
        await page.expect_no_modal()
        await page.pause()
        assert hits == {}


async def test_copy_key_reaching_the_app_does_not_count_the_pick_again(
    hits: Hits, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A snapshot pick waits for a refresh with copy mode still active."""
    async with AcePage(initial_tab="agents") as page:
        monkeypatch.setattr(page.app, "_handle_copy_key", lambda _key: True)
        page.app._copy_mode_active = True
        page.app.on_key(Key("s", "s"))
        assert hits == {}


def test_copy_pick_normalizes_its_group() -> None:
    recorder = TuiRecorder()
    recorder._footprint_record_copy_pick("artifacts_files", "path")
    recorder._footprint_record_copy_pick("artifacts_ref:plan", "title")
    recorder._footprint_record_copy_pick("patches", "cl_number")
    recorder._footprint_record_copy_pick("patches", "no_such_target")
    assert recorder.hits == [
        ("tui:copy.artifacts_other.path", "mode"),
        ("tui:copy.artifacts_plans.title", "mode"),
        ("tui:copy.patches.pr_number", "mode"),
    ]


# ---------------------------------------------------------------------------
# Fold mode
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("tab", "expected"),
    [
        ("artifacts", "tui:fold.set_level_1"),
        ("agents", "tui:fold.agents.set_level_1"),
    ],
)
async def test_shared_fold_key_records_the_field_the_tab_uses(
    hits: Hits, tab: Any, expected: str
) -> None:
    async with AcePage(initial_tab=tab) as page:
        hits.clear()
        page.app._fold_mode_active = True
        page.app.on_key(Key("1", "1"))
        assert hits == {(expected, "mode"): 1}


async def test_fold_key_the_tab_ignores_records_nothing(hits: Hits) -> None:
    """``c`` cycles stitches on Artifacts and means nothing on Agents."""
    async with AcePage(initial_tab="agents") as page:
        hits.clear()
        page.app._fold_mode_active = True
        page.app.on_key(Key("c", "c"))
        assert hits == {}


# ---------------------------------------------------------------------------
# Command line
# ---------------------------------------------------------------------------


async def test_command_line_keys_record_once_each(
    hits: Hits, monkeypatch: pytest.MonkeyPatch
) -> None:
    async with AcePage() as page:
        screen = await open_seeded_panel(page, monkeypatch, ["bead list", "doctor"])

        async def press(key: str, action: str) -> None:
            hits.clear()
            await page.press(key)
            await page.pause()
            assert hits == {(f"tui:command_line.{action}", "key"): 1}, key

        await press("up", "history_prev")
        await press("down", "history_next")
        await press("ctrl+r", "history_search")
        await page.press("escape")
        await press("ctrl+d", "scroll_transcript_down")
        await press("ctrl+u", "scroll_transcript_up")
        await press("ctrl+t", "toggle_full_height")

        widget = to_normal(screen)
        await press("k", "block_prev")
        await press("g", "block_first")
        await press("j", "block_next")
        await press("G", "block_last")
        await press("o", "block_toggle_expand")
        await press("i", "block_focus_input")

        # Letters typed into the line are text, not panel keys.
        widget._enter_insert_mode()
        hits.clear()
        await page.press("j", "o", "backspace", "backspace")
        await page.pause()
        assert hits == {}

        await press("escape", "hide_panel")
        await page.expect_no_modal()


async def test_command_line_hop_to_palette_records_once(
    hits: Hits, monkeypatch: pytest.MonkeyPatch
) -> None:
    async with AcePage() as page:
        await open_seeded_panel(page, monkeypatch, [])
        hits.clear()
        await page.press("semicolon")
        await page.expect_modal("CommandPaletteModal")
        assert hits == {("tui:command_line.hop_to_palette", "key"): 1}


# ---------------------------------------------------------------------------
# Textual's own actions
# ---------------------------------------------------------------------------


async def test_text_editing_and_focus_keys_record_nothing(hits: Hits) -> None:
    # Artifacts reserves Tab for its own use, so focus cycling runs on Agents.
    async with AcePage(initial_tab="agents") as page:
        hits.clear()
        assert await page.app.run_action("app.focus_next") is True
        assert hits == {}

        page.app.action_open_command_palette()
        await page.expect_modal("CommandPaletteModal")
        modal = page.app.screen
        assert isinstance(modal, CommandPaletteModal)
        assert isinstance(page.app.focused, Input)
        hits.clear()

        await page.press("a", "b", "left", "backspace", "delete")
        await page.pause()
        assert hits == {}


def test_framework_actions_are_skipped_but_configured_keys_are_kept() -> None:
    recorder = TuiRecorder()

    def record(owner: type, action: str) -> list[str]:
        recorder._footprint_record_action(owner.__new__(owner), action, ())
        return recorder.take()

    class _FilterInput(Input):
        """A sase subclass still inherits Textual's editing actions."""

        def action_delete_left(self) -> None: ...

    from sase.ace.tui.app import AceApp
    from sase.ace.tui.modals.statistics_pane import StatisticsPane

    assert record(_FilterInput, "delete_left") == []
    assert record(Button, "press") == []
    assert record(OptionList, "select") == []
    assert record(AceApp, "focus_next") == []
    assert record(PlanApprovalModal, "copy_text") == []
    # Textual defines these names too, but sase's keymap owns the keys.
    assert record(AceApp, "quit") == ["tui:app.quit"]
    assert record(StatisticsPane, "scroll_down") == ["tui:statistics.scroll_down"]


def test_action_prefix_selects_the_target() -> None:
    recorder = TuiRecorder()
    screen, widget = object(), object()
    recorder.screen = screen  # type: ignore[attr-defined]

    resolve = recorder._footprint_resolve_action
    assert resolve("app.focus_next", widget, None) == (recorder, "focus_next", ())
    assert resolve("screen.dismiss(1)", widget, None) == (screen, "dismiss", (1,))
    assert resolve("cancel", widget, None) == (widget, "cancel", ())
    assert resolve("cancel", None, None) == (recorder, "cancel", ())
    assert resolve(("", "jump", (2,)), widget, None) == (widget, "jump", (2,))
    assert resolve("here.jump", widget, {"here": screen}) == (screen, "jump", ())
    assert resolve("bad(", None, None) is not None
    assert resolve(None, None, None) is None


def test_skipped_action_still_consumes_the_mouse_flag() -> None:
    """A click that only moved focus must not mark the next key as a click."""
    recorder = TuiRecorder()
    from sase.ace.tui.app import AceApp

    recorder._footprint_mouse_flag = True
    recorder._footprint_record_action(Button.__new__(Button), "press", ())
    recorder._footprint_record_action(AceApp.__new__(AceApp), "zoom_panel", ())
    assert recorder.hits == [("tui:app.zoom_panel", "key")]


# ---------------------------------------------------------------------------
# Scopes are declared, never guessed
# ---------------------------------------------------------------------------


def test_dialogs_without_a_scope_fall_back_to_app() -> None:
    """``ProjectSelectModal`` is not the Projects pane, whatever its name."""
    recorder = TuiRecorder()
    modal = ProjectSelectModal.__new__(ProjectSelectModal)
    recorder._footprint_record_action(modal, "next_option", ())
    assert recorder.take() == ["tui:app.next_option"]


def test_scoped_key_note_needs_a_declared_scope() -> None:
    recorder = TuiRecorder()
    recorder._footprint_record_scoped_key(SimpleNamespace(), "jump_to_entry")
    assert recorder.hits == []
    # A node with no running app never breaks key handling.
    note_scoped_key(SimpleNamespace(), "jump_to_entry")
