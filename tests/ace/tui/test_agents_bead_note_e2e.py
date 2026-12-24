"""Add note from an Agents-tab row, on an agent that waits on a real monitor.

The app loads the row from what the agent's runner wrote. The dialog, the note,
the stop and the follow-up are real too. Only the model is scripted.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Iterator
from contextlib import asynccontextmanager
from pathlib import Path
from unittest.mock import Mock

import pytest
from textual.widgets import Button

from sase.ace.testing import AcePage
from sase.ace.tui.modals._bead_note_status import NoteOutlookLine
from sase.ace.tui.modals.bead_note_modal import BeadNoteModal
from tests._load_tolerant import LOAD_TOLERANT_TIMEOUT
from tests.ace.tui.visual._ace_png_snapshot_helpers import (
    patch_startup_loaders,
    wait_for_startup,
)
from tests.fakey._bead_change_harness import AGENT, NEXT, BeadChangeHarness, git

HEADING = "◈ BEAD CHANGED"
NOTE = "Keep the JSON shape."


@pytest.fixture
def world(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> Iterator[BeadChangeHarness]:
    """An agent whose first turn is over and whose monitor runs until released."""
    made = BeadChangeHarness(tmp_path, monkeypatch)
    try:
        made.turn(1, made.monitor(made.hold("checking", "checked")))
        made.turn(2, made.read_bead())
        made.launch()
        made.wait_running()
        made.wait_signal("checking")
        # The dialog names the agent once the person's own store knows it.
        git(made.primary / "sase" / "repos" / "beads", "pull")
        yield made
    finally:
        made.close()


@asynccontextmanager
async def _typed_on_its_row(
    world: BeadChangeHarness, monkeypatch: pytest.MonkeyPatch
) -> AsyncIterator[tuple[AcePage, BeadNoteModal, Mock]]:
    """Press the key on the agent's row and type the note. Yields the toasts too."""
    patch_startup_loaders(monkeypatch, use_real_agent_loader=True)
    async with AcePage(initial_tab="agents") as page:
        await wait_for_startup(page)
        [row] = page.app._agents
        assert (row.agent_session, row.status) == (AGENT, "TESTING")
        assert page.app._get_selected_agent() is row
        toasts = Mock()
        monkeypatch.setattr(page.app, "notify", toasts)

        await page.press("comma", "n")
        await page.expect_modal("BeadNoteModal")
        dialog = page.app.screen
        assert isinstance(dialog, BeadNoteModal)
        assert dialog.bead_id == world.bead
        await page.press(*NOTE)
        await page.wait_for(
            lambda _state: dialog.query_one("#bead-note-interrupt").display,
            timeout=LOAD_TOLERANT_TIMEOUT,
        )
        assert _says(dialog) == (
            f"◷ {AGENT} sees this when its monitor finishes.",
            "Add note  Ctrl+S",
        )
        yield page, dialog, toasts


def _says(dialog: BeadNoteModal) -> tuple[str, str]:
    """Return what the dialog says will happen, and what its button does."""
    line = dialog.query_one("#bead-note-outlook", NoteOutlookLine).text
    return line, str(dialog.query_one("#bead-note-save", Button).label)


async def _save(page: AcePage, toasts: Mock, count: int) -> list[str]:
    """Save the note and return the *count* toasts that follow."""
    await page.press("ctrl+s")
    await page.expect_modal(None)
    await page.wait_for(
        lambda _state: toasts.call_count >= count, timeout=2 * LOAD_TOLERANT_TIMEOUT
    )
    assert {call.kwargs["severity"] for call in toasts.call_args_list} == {
        "information"
    }
    return [call.args[0] for call in toasts.call_args_list]


async def test_a_ticked_note_stops_the_monitor_and_restarts_the_agent(
    world: BeadChangeHarness, monkeypatch: pytest.MonkeyPatch
) -> None:
    async with _typed_on_its_row(world, monkeypatch) as (page, dialog, toasts):
        await page.press("ctrl+r")
        await page.pause()
        assert _says(dialog) == (
            f"■ Stops the monitor and restarts {AGENT}.",
            "Add note & stop  Ctrl+S",
        )
        saved, stopped = await _save(page, toasts, 2)
        await asyncio.to_thread(world.wait_for_all, 2)

    assert "Stopping the monitor its agent is waiting on…" in saved
    assert stopped.startswith("Stopped ")
    assert stopped.endswith("\nThe agent is starting again with your note.")
    # Nothing released the command, so only the stop can have ended it.
    assert not (world.turns / "checked").exists()
    assert world.monitor_run()["monitor_stop_status"] == "INTERRUPTED"
    _assert_one_follow_up_leads_with_the_note(world)


async def test_an_unticked_note_waits_for_the_monitor(
    world: BeadChangeHarness, monkeypatch: pytest.MonkeyPatch
) -> None:
    async with _typed_on_its_row(world, monkeypatch) as (page, _dialog, toasts):
        [saved] = await _save(page, toasts, 1)
        assert "will see this when that finishes." in saved
        assert await asyncio.to_thread(world.note_is_saved, NOTE)
        assert world.monitor_run()["monitor_state"] == "running"
        assert world.turn_count() == 1

        world.release("checked")
        await asyncio.to_thread(world.wait_for_all, 2)
        assert toasts.call_count == 1

    assert world.monitor_run()["monitor_stop_status"] == "TESTED"
    _assert_one_follow_up_leads_with_the_note(world)


def _assert_one_follow_up_leads_with_the_note(world: BeadChangeHarness) -> None:
    assert world.follow_ups() == 1
    prompt = world.prompt(2)
    assert prompt.index(HEADING) < prompt.index(NEXT)
    [read] = world.ran(2)
    assert NOTE in read.stdout
