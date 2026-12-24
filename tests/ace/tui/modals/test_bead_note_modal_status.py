"""What the Add note dialog says will happen, and where it puts it."""

from __future__ import annotations

from collections.abc import AsyncGenerator, Callable
from contextlib import asynccontextmanager
from pathlib import Path
from threading import Event

import pytest
from textual.app import App
from textual.pilot import Pilot
from textual.widgets import Button, Label, TextArea

from sase.ace.testing.wait import wait_for
from sase.ace.tui.modals._bead_note_status import NoteOutlookLine, StopMonitorCheckbox
from sase.ace.tui.modals.bead_note_modal import BeadNoteModal, NoteTarget
from sase.bead.changes.interrupt import InterruptChoice
from sase.bead.changes.outlook import AgentState, NoteOutlook

_ROOT = Path(__file__).resolve().parents[4]
_SIZES = [(120, 40), (80, 24), (65, 20)]
_AGENT = "sase-23i"
_LONG_AGENT = "research.sase-24c.one_of_the_longer_agent_names.cdx"
_LONG_COMMAND = "just test tests/ace/tui/modals/test_one_long_name.py"


class _StyledApp(App[None]):
    CSS_PATH = _ROOT / "src/sase/ace/tui/styles.tcss"
    ENABLE_COMMAND_PALETTE = False


def _monitoring(agent: str = _AGENT) -> NoteOutlook:
    return NoteOutlook(
        "monitoring", agent, f"{agent} sees this when its monitor finishes."
    )


def _choice(command: str = "just check", agent: str = _AGENT) -> InterruptChoice:
    return InterruptChoice("mon-1", f"Stop `{command}` now (8m so far)", command, agent)


@asynccontextmanager
async def _dialog(
    size: tuple[int, int] = (80, 24),
    *,
    outlook: NoteOutlook | None = None,
    choice: InterruptChoice | None = None,
    find_outlook: Callable[[], NoteOutlook | None] | None = None,
    error: str | None = None,
    title: str = "Return JSON",
) -> AsyncGenerator[tuple[Pilot[None], BeadNoteModal]]:
    """Open the dialog with the app's own styles, once its lookups are done."""
    modal = BeadNoteModal(
        "sase-23i",
        "Stop.",
        error,
        find_bead=lambda: NoteTarget(title, _ROOT),
        find_outlook=find_outlook or (lambda: outlook),
        find_interrupt=lambda: choice,
    )
    async with _StyledApp().run_test(size=size) as pilot:
        pilot.app.push_screen(modal)
        await pilot.pause()
        if find_outlook is None:
            await pilot.app.workers.wait_for_complete()
            await pilot.pause()
        yield pilot, modal


def _line(modal: BeadNoteModal) -> NoteOutlookLine:
    return modal.query_one("#bead-note-outlook", NoteOutlookLine)


def _box(modal: BeadNoteModal) -> StopMonitorCheckbox:
    return modal.query_one("#bead-note-interrupt", StopMonitorCheckbox)


def _places(modal: BeadNoteModal) -> list[object]:
    """Return where the rows around the choice are, and the buttons."""
    rows = modal.query("#bead-note-text, #bead-note-hint, #bead-note-outlook")
    return [widget.region for widget in (*rows, *modal.query(Button))]


def _assert_buttons_are_visible(modal: BeadNoteModal) -> None:
    dialog = modal.query_one("#bead-note-container").region
    assert modal.region.contains_region(dialog)
    for button in modal.query(Button):
        assert button.region.height == 3
        assert dialog.contains_region(button.region)


@pytest.mark.parametrize(
    ("state", "glyph"),
    [
        ("working", "▶"),
        ("monitoring", "◷"),
        ("asking", "?"),
        ("starting", "◐"),
        ("finished", "○"),
        ("elsewhere", "↻"),
        ("none", "○"),
    ],
)
async def test_every_state_shows_its_line_and_no_stop(
    state: AgentState, glyph: str
) -> None:
    async with _dialog(outlook=NoteOutlook(state, "", "What happens [next].")) as (
        pilot,
        modal,
    ):
        assert str(_line(modal).render()) == f"{glyph} What happens [next]."
        await pilot.press("ctrl+r")
        assert not _box(modal).display
        assert not modal.query_one("#bead-note-interrupt-key").display
        assert modal.interrupt_requested is None


@pytest.mark.parametrize("size", _SIZES)
async def test_ticking_changes_the_line_the_colour_and_the_button_but_no_place(
    size: tuple[int, int],
) -> None:
    async with _dialog(size, outlook=_monitoring(), choice=_choice()) as (pilot, modal):
        line, box = _line(modal), _box(modal)
        save = modal.query_one("#bead-note-save", Button)

        def looks() -> tuple[str, str, str]:
            return str(line.render()), str(box.render()), str(save.label)

        off, off_places = looks(), _places(modal)
        off_colours = {line.styles.color, box.styles.color}
        assert off == (
            "◷ sase-23i sees this when its monitor finishes.",
            "[ ] Stop `just check` now (8m so far)",
            "Add note  Ctrl+S",
        )

        await pilot.press("ctrl+r")
        await pilot.pause()
        assert looks() == (
            "■ Stops the monitor and restarts sase-23i.",
            "[✓] Stop `just check` now (8m so far)",
            "Add note & stop  Ctrl+S",
        )
        [amber] = {line.styles.color, box.styles.color}
        assert amber not in off_colours
        assert amber.r > amber.g > amber.b
        assert _places(modal) == off_places
        _assert_buttons_are_visible(modal)

        await pilot.press("ctrl+r")
        await pilot.pause()
        assert looks() == off
        assert {line.styles.color, box.styles.color} == off_colours


@pytest.mark.parametrize("size", _SIZES)
async def test_the_buttons_stay_put_and_visible_while_the_lookup_runs(
    size: tuple[int, int],
) -> None:
    release = Event()

    def find() -> NoteOutlook:
        release.wait(30)
        return _monitoring()

    async with _dialog(size, find_outlook=find, choice=_choice()) as (pilot, modal):
        try:
            # Typing works, and the rows that are not known yet are only blank.
            await pilot.press("x")
            assert modal.query_one("#bead-note-text", TextArea).text == "Stop.x"
            assert _line(modal).text == ""
            before = _places(modal)
            _assert_buttons_are_visible(modal)
        finally:
            release.set()
        await wait_for(pilot, lambda: bool(_line(modal).text and _box(modal).display))
        await pilot.pause()
        assert _places(modal) == before
        if size == (80, 24):
            assert modal.query_one("#bead-note-container").region.height == 21


@pytest.mark.parametrize("size", _SIZES)
async def test_an_error_takes_the_place_of_the_hint_and_moves_no_button(
    size: tuple[int, int],
) -> None:
    async with _dialog(size) as (_, modal):
        buttons = [button.region for button in modal.query(Button)]
    problem = "Error: 2 attachment problems\n  @a.png: not found\n  @b.png: not found"
    async with _dialog(size, error=problem) as (pilot, modal):
        hint = modal.query_one("#bead-note-hint", Label)
        error = modal.query_one("#bead-note-error", Label)
        assert (hint.display, error.display) == (False, True)
        assert modal.query_one("#bead-note-text").region.height >= 3
        assert [button.region for button in modal.query(Button)] == buttons
        _assert_buttons_are_visible(modal)

        # What a key press has to say comes first, until the text changes.
        await pilot.press("space", "@", "/", "n", "o", "p", "e", "tab")
        assert str(hint.content) == "No matching paths"
        assert (hint.display, error.display) == (True, False)
        await pilot.press("x")
        await wait_for(pilot, lambda: bool(error.display))


async def test_a_long_name_is_shortened_in_its_middle_and_never_the_sentence() -> None:
    async with _dialog(
        (65, 20),
        outlook=_monitoring(_LONG_AGENT),
        choice=_choice(_LONG_COMMAND, _LONG_AGENT),
    ) as (pilot, modal):
        line, box = _line(modal), _box(modal)
        assert line.text == f"◷ {_LONG_AGENT} sees this when its monitor finishes."
        shown = str(line.render())
        assert shown.startswith("◷ r") and "…" in shown
        assert shown.endswith("cdx sees this when its monitor finishes.")
        offered = str(box.render())
        assert offered.startswith("[ ] Stop `just") and "…" in offered
        assert offered.endswith(".py` now (8m so far)")

        await pilot.press("ctrl+r")
        await pilot.pause()
        assert str(line.render()).endswith(".cdx.")
        for widget in (line, box):
            assert len(str(widget.render())) <= widget.content_size.width


async def test_names_and_commands_are_never_read_as_markup() -> None:
    async with _dialog(
        outlook=_monitoring("[red]a"),
        choice=_choice("echo [bold]x[/]", "[red]a"),
        title="Fix [red] and [/]",
    ) as (pilot, modal):
        title = modal.query_one("#bead-note-bead-title", Label)
        assert str(title.render()) == "Fix [red] and [/]"
        assert "[red]a sees this" in str(_line(modal).render())
        assert "`echo [bold]x[/]`" in str(_box(modal).render())
        await pilot.press("ctrl+r")
        await pilot.pause()
        assert "restarts [red]a." in str(_line(modal).render())


async def test_a_failed_lookup_leaves_its_line_blank_and_keeps_the_stop() -> None:
    def broken() -> NoteOutlook:
        raise OSError("index is gone")

    async with _dialog(find_outlook=broken, choice=_choice(agent="")) as (pilot, modal):
        await wait_for(pilot, lambda: bool(_box(modal).display))
        assert _line(modal).text == ""
        await pilot.press("ctrl+r")
        await pilot.pause()
        assert _line(modal).text == "■ Stops the monitor and restarts its agent."
