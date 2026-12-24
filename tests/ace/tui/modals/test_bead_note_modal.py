"""Unit coverage for the bead add-note modal attachment UX."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from threading import Event, get_ident
from typing import Any

import pytest
from textual.app import App, ComposeResult
from textual.pilot import Pilot
from textual.widgets import Checkbox, Label

from sase.ace.testing.wait import wait_for
from sase.ace.tui.modals.bead_note_modal import (
    AUDIENCE_MODES,
    BeadNoteDraft,
    BeadNoteModal,
    BeadNoteResult,
    NoteTarget,
    _attachment_trigger_at,
    _complete_attachment_prefix,
    _format_pasted_path_for_note,
    _longest_common_prefix,
)

from sase.bead.changes.interrupt import InterruptChoice


def test_trigger_detects_plain_and_quoted_paths() -> None:
    assert _attachment_trigger_at("see @./shots/lo") == (4, "./shots/lo", False)
    assert _attachment_trigger_at('see @"my sh') == (4, "my sh", True)
    assert _attachment_trigger_at("@") == (0, "", False)


def test_trigger_ignores_escapes_reuse_and_citations() -> None:
    assert _attachment_trigger_at("literal @@./x") is None
    assert _attachment_trigger_at("reuse @attachment:login.png") is None
    assert _attachment_trigger_at("cite @research:plan.md") is None
    assert _attachment_trigger_at("mail me@host") is None
    assert _attachment_trigger_at("@large") == (0, "large", False)


def test_trigger_requires_boundary() -> None:
    assert _attachment_trigger_at("word@./x.png") is None
    assert _attachment_trigger_at("(@./x.png") == (1, "./x.png", False)


def test_completion_lists_files_and_dirs(tmp_path: Path) -> None:
    (tmp_path / "login.png").write_bytes(b"x")
    (tmp_path / "logs").mkdir()
    (tmp_path / "notes.md").write_text("hi")

    candidates = _complete_attachment_prefix("./lo", tmp_path)

    assert "login.png" in candidates
    assert "logs/" in candidates
    assert "notes.md" not in candidates


def test_completion_empty_query_lists_cwd(tmp_path: Path) -> None:
    (tmp_path / "a.log").write_text("a")

    assert "a.log" in _complete_attachment_prefix("", tmp_path)


def test_completion_missing_dir_is_empty(tmp_path: Path) -> None:
    assert _complete_attachment_prefix("./nope/", tmp_path) == []


def test_longest_common_prefix() -> None:
    assert _longest_common_prefix([]) == ""
    assert _longest_common_prefix(["login.png", "logout.png"]) == "log"
    assert _longest_common_prefix(["a"]) == "a"


def test_paste_single_existing_file_becomes_quoted_ref(tmp_path: Path) -> None:
    target = tmp_path / "crash.log"
    target.write_text("boom")

    assert _format_pasted_path_for_note(str(target), tmp_path) == f'@"{target}"'


def test_paste_ignores_prose_and_missing_files(tmp_path: Path) -> None:
    assert _format_pasted_path_for_note("just some words", tmp_path) is None
    assert _format_pasted_path_for_note(str(tmp_path / "gone.log"), tmp_path) is None
    assert _format_pasted_path_for_note("line one\nline two", tmp_path) is None


class _TestApp(App[None]):
    ENABLE_COMMAND_PALETTE = False

    def compose(self) -> ComposeResult:
        yield from ()


async def test_modal_shows_inline_error_and_keeps_text() -> None:
    dismissed: list[Any] = []
    async with _TestApp().run_test(size=(100, 40)) as pilot:
        modal = BeadNoteModal(
            "sase-1ck.8",
            initial_value="see @./missing.png",
            error="Error: 1 attachment problem\n  @./missing.png: file not found",
        )
        pilot.app.push_screen(modal, callback=dismissed.append)
        await pilot.pause()

        error = modal.query_one("#bead-note-error")
        assert error.display

        modal.action_save()
        await pilot.pause()

        assert len(dismissed) == 1
        result = dismissed[0]
        assert isinstance(result, BeadNoteResult)
        assert result.text == "see @./missing.png"
        assert result.audience_requested == "auto"


def test_audience_toggle_cycles_auto_private_public() -> None:
    modal = BeadNoteModal("sase-1d5.7")
    assert modal.audience_requested == "auto"
    assert modal.toggle_audience() == "private"
    assert modal.toggle_audience() == "public"
    assert modal.toggle_audience() == "auto"
    assert AUDIENCE_MODES == ("auto", "private", "public")


def test_audience_toggle_hidden_is_noop() -> None:
    modal = BeadNoteModal("sase-1d5.7", show_audience_toggle=False)
    assert modal.toggle_audience() == "auto"
    assert modal.audience_requested == "auto"


def test_invalid_audience_requested_defaults_to_auto() -> None:
    assert BeadNoteResult("hi", "everyone").audience_requested == "auto"
    assert BeadNoteModal(
        "sase-1d5.7", audience_requested="wide"
    ).audience_requested == ("auto")


async def test_modal_save_carries_toggled_audience() -> None:
    dismissed: list[Any] = []
    async with _TestApp().run_test(size=(100, 40)) as pilot:
        modal = BeadNoteModal("sase-1d5.7", initial_value="note text")
        pilot.app.push_screen(modal, callback=dismissed.append)
        await pilot.pause()

        modal.toggle_audience()
        modal.action_save()
        await pilot.pause()

        assert len(dismissed) == 1
        result = dismissed[0]
        assert isinstance(result, BeadNoteResult)
        assert result.text == "note text"
        assert result.audience_requested == "private"


async def test_modal_hides_audience_row_when_flag_off() -> None:
    async with _TestApp().run_test(size=(100, 40)) as pilot:
        modal = BeadNoteModal("sase-1d5.7", show_audience_toggle=False)
        pilot.app.push_screen(modal)
        await pilot.pause()

        audience = modal.query_one("#bead-note-audience")
        assert not audience.display
        assert modal._audience_text() == ""


def test_toggle_note_audience_key_has_default() -> None:
    from sase.ace.tui.keymaps import load_builtin_app_defaults, load_keymap_registry

    assert load_builtin_app_defaults()["beads_toggle_note_audience"] == "ctrl+t"
    assert load_keymap_registry({}).app.beads_toggle_note_audience == "ctrl+t"


_CHOICE = InterruptChoice("mon-1", "Stop `just check [fast]` now (8m so far)")


def _shown(modal: BeadNoteModal, selector: str) -> str:
    return str(modal.query_one(selector, Label).content)


async def _wait_for_choice(pilot: Pilot[None], modal: BeadNoteModal) -> Checkbox:
    checkbox = modal.query_one("#bead-note-interrupt", Checkbox)
    await wait_for(pilot, lambda: bool(checkbox.display))
    return checkbox


async def test_the_interrupt_choice_is_off_until_its_key_is_pressed() -> None:
    dismissed: list[Any] = []
    threads: list[int] = []

    def find() -> InterruptChoice:
        threads.append(get_ident())
        return _CHOICE

    async with _TestApp().run_test(size=(100, 40)) as pilot:
        for press, interrupt in (((), None), (("ctrl+r",), "mon-1")):
            modal = BeadNoteModal(
                "sase-23l", initial_value="Stop.", find_interrupt=find
            )
            pilot.app.push_screen(modal, callback=dismissed.append)
            await pilot.pause()
            checkbox = await _wait_for_choice(pilot, modal)
            assert str(checkbox.label) == _CHOICE.text
            assert _shown(modal, "#bead-note-interrupt-key") == "Ctrl+R"
            assert checkbox.value is False

            await pilot.press(*press, "ctrl+s")
            await pilot.pause()
            assert dismissed.pop() == BeadNoteResult("Stop.", interrupt=interrupt)
    assert get_ident() not in threads


async def test_nothing_to_stop_shows_no_choice() -> None:
    dismissed: list[Any] = []
    async with _TestApp().run_test(size=(100, 40)) as pilot:
        modal = BeadNoteModal(
            "sase-23l", initial_value="Hi.", find_interrupt=lambda: None
        )
        pilot.app.push_screen(modal, callback=dismissed.append)
        await pilot.pause()
        await pilot.app.workers.wait_for_complete()

        await pilot.press("ctrl+r")
        assert not modal.query_one("#bead-note-interrupt").display
        assert not modal.query_one("#bead-note-error").display
        await pilot.press("ctrl+s")
        await pilot.pause()

    assert dismissed == [BeadNoteResult("Hi.")]


async def test_a_restored_choice_saves_only_once_its_monitor_is_found() -> None:
    dismissed: list[Any] = []
    release = Event()

    def find() -> InterruptChoice:
        release.wait(30)
        return _CHOICE

    async with _TestApp().run_test(size=(100, 40)) as pilot:
        modal = BeadNoteModal(
            "sase-23l",
            initial_value="Stop.",
            find_interrupt=find,
            interrupt_requested="mon-1",
        )
        pilot.app.push_screen(modal, callback=dismissed.append)
        await pilot.pause()
        await pilot.press("ctrl+s")
        await pilot.pause()
        assert dismissed == [] and pilot.app.screen is modal

        release.set()
        await wait_for(pilot, lambda: bool(dismissed))

    assert dismissed == [BeadNoteResult("Stop.", interrupt="mon-1")]


def _broken_lookup() -> InterruptChoice:
    raise OSError("index is gone")


@pytest.mark.parametrize(
    ("find", "why", "offered"),
    [
        (lambda: None, "could not find the monitor", False),
        (_broken_lookup, "could not find the monitor", False),
        (lambda: InterruptChoice("mon-2", "Stop `x` now"), "a different monitor", True),
    ],
    ids=["ended", "lookup-failed", "another-one"],
)
async def test_a_restored_choice_is_cleared_when_its_monitor_is_gone(
    find: Callable[[], InterruptChoice | None], why: str, offered: bool
) -> None:
    dismissed: list[Any] = []
    release = Event()

    def held() -> InterruptChoice | None:
        release.wait(30)
        return find()

    async with _TestApp().run_test(size=(100, 40)) as pilot:
        modal = BeadNoteModal(
            "sase-23l",
            initial_value="Stop.",
            error="No space [left].",
            find_interrupt=held,
            interrupt_requested="mon-1",
        )
        pilot.app.push_screen(modal, callback=dismissed.append)
        await pilot.pause()
        await pilot.press("ctrl+s")
        release.set()
        error = modal.query_one("#bead-note-error", Label)
        await wait_for(pilot, lambda: why in str(error.content))
        await pilot.pause()

        assert dismissed == [] and pilot.app.screen is modal
        assert str(error.content).endswith("\nNo space [left].")
        checkbox = modal.query_one("#bead-note-interrupt", Checkbox)
        assert (checkbox.display, checkbox.value) == (offered, False)
        await pilot.press("ctrl+s")
        await pilot.pause()

    assert dismissed == [BeadNoteResult("Stop.")]


async def test_a_bead_that_cannot_be_found_keeps_the_text_and_is_not_saved() -> None:
    dismissed: list[Any] = []

    def missing() -> NoteTarget:
        raise LookupError("alpha-9 is not in the bead store of Alpha.")

    async with _TestApp().run_test(size=(100, 40)) as pilot:
        modal = BeadNoteModal("alpha-9", initial_value="Typed", find_bead=missing)
        pilot.app.push_screen(modal, callback=dismissed.append)
        await pilot.pause()
        error = modal.query_one("#bead-note-error", Label)
        await wait_for(pilot, lambda: "not in the bead store" in str(error.content))

        await pilot.press("ctrl+s")
        await pilot.pause()
        assert dismissed == [] and pilot.app.screen is modal
        await pilot.press("escape")
        await pilot.pause()

    assert dismissed == [BeadNoteDraft("Typed")]


async def test_an_early_save_waits_for_the_bead_but_not_for_the_offer(
    tmp_path: Path,
) -> None:
    dismissed: list[Any] = []
    found, looked = Event(), Event()

    def find_bead() -> NoteTarget:
        found.wait(30)
        return NoteTarget("Return JSON", tmp_path)

    def find_interrupt() -> None:
        looked.wait(30)

    async with _TestApp().run_test(size=(100, 40)) as pilot:
        modal = BeadNoteModal(
            "sase-23l",
            initial_value="Hi @./sh",
            find_bead=find_bead,
            find_interrupt=find_interrupt,
        )
        pilot.app.push_screen(modal, callback=dismissed.append)
        await pilot.pause()
        # There is nothing to complete against before the checkout is known.
        await pilot.press("tab")
        hint = modal.query_one("#bead-note-hint", Label)
        assert "Still finding" in str(hint.content)
        await pilot.press("ctrl+s")
        await pilot.pause()
        assert dismissed == []

        found.set()
        await wait_for(pilot, lambda: bool(dismissed))
        looked.set()

    assert dismissed == [BeadNoteResult("Hi @./sh")]


async def test_configured_keys_replace_the_defaults() -> None:
    from sase.ace.tui.keymaps import load_keymap_registry

    keymaps = load_keymap_registry(
        {
            "keymaps": {
                "bead_note": {"toggle_interrupt": "f9"},
                "app": {"beads_toggle_note_audience": "unbound"},
            }
        }
    )
    async with _TestApp().run_test(size=(100, 40)) as pilot:
        modal = BeadNoteModal(
            "sase-23l", find_interrupt=lambda: _CHOICE, keymaps=keymaps
        )
        pilot.app.push_screen(modal)
        await pilot.pause()
        checkbox = await _wait_for_choice(pilot, modal)

        await pilot.press("ctrl+r")
        assert checkbox.value is False
        await pilot.press("f9")
        assert checkbox.value is True
        assert _shown(modal, "#bead-note-interrupt-key") == "f9"
        assert [str(key.content) for key in modal.query(".bead-note-key")] == ["", "f9"]
