"""Copy-key, cue, and state-safety coverage for the shared gate modal."""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import replace

import pytest
from textual import events
from textual.app import App
from textual.containers import VerticalScroll
from textual.pilot import Pilot
from textual.widgets import Button, Static

from sase.ace.testing import AcePage, wait_for
from sase.ace.tui.keymaps import GateModalKeymaps
from sase.ace.tui.modals.copy_as_types import CopyAsContext, CopyAsRow
from sase.ace.tui.modals.custom_gate_modal import (
    CustomGateModal,
    CustomGateModalData,
    CustomGateModalResult,
)
from sase.ace.tui.modals.gate_action_controls import GateActionsData
from sase.ace.tui.modals.gate_branch_controls import GateBranchControls
from sase.ace.tui.modals.gate_copy_modal import GateCopyModal
from sase.ace.tui.modals.gate_copying import _GateCopyCue
from sase.ace.tui.modals.gate_input_panel import GateInputPanel
from sase.ace.tui.widgets.vim_text_area import VimTextArea
from sase.notification_gates.model_operations import GateOperation
from sase.notification_gates.models import GateGroup

from ._custom_gate_modal_helpers import (
    GateTestApp,
    StyledGateTestApp,
    data,
    open_panel,
    option,
)
from ._gate_copy_helpers import (
    MAC_GATE_COMMAND,
    MAC_GATE_NOTES,
    MAC_GATE_SNIPPETS,
    mac_gate_data,
    with_found_values,
)

_CUE = "#custom-gate-copy-cue"
_NOTES_TEXT = "\n".join(MAC_GATE_NOTES)


@pytest.fixture(name="clipboard")
def clipboard_fixture(monkeypatch: pytest.MonkeyPatch) -> Iterator[list[str]]:
    """Collect clipboard writes instead of touching the host clipboard."""
    copied: list[str] = []
    monkeypatch.setattr(
        "sase.ace.tui.actions.clipboard._delivery.copy_to_system_clipboard",
        lambda content: copied.append(content) is None or True,
    )
    yield copied


async def _open(
    pilot: Pilot[None],
    gate: CustomGateModalData,
    results: list[CustomGateModalResult | None],
    *,
    gate_keymaps: GateModalKeymaps | None = None,
    copy_bundle_key: str | None = None,
) -> CustomGateModal:
    modal = CustomGateModal(
        gate, gate_keymaps=gate_keymaps, copy_bundle_key=copy_bundle_key
    )
    pilot.app.push_screen(modal, results.append)
    await wait_for(pilot, lambda: pilot.app.focused is not None)
    return modal


def _panel(app: App[None]) -> GateCopyModal:
    screen = app.screen
    assert isinstance(screen, GateCopyModal)
    return screen


async def _open_panel(pilot: Pilot[None]) -> GateCopyModal:
    await pilot.press("y")
    await wait_for(pilot, lambda: isinstance(pilot.app.screen, GateCopyModal))
    await pilot.pause()
    return _panel(pilot.app)


async def test_y_3_copies_the_screenshot_command_byte_for_byte(
    clipboard: list[str],
) -> None:
    results: list[CustomGateModalResult | None] = []
    async with GateTestApp().run_test(size=(120, 40)) as pilot:
        modal = await _open(pilot, mac_gate_data(), results)
        await _open_panel(pilot)
        await pilot.press("3")
        await wait_for(pilot, lambda: bool(clipboard))

        assert clipboard == [MAC_GATE_COMMAND]
        assert pilot.app.screen is modal
        assert results == []


@pytest.mark.parametrize("queued", [False, True], ids=["slow", "queued"])
@pytest.mark.parametrize(
    ("second", "expected"),
    [("1", "claude auth status"), ("enter", _NOTES_TEXT)],
    ids=["digit", "enter"],
)
async def test_copy_key_pairs_copy_and_never_submit(
    clipboard: list[str], second: str, expected: str, queued: bool
) -> None:
    results: list[CustomGateModalResult | None] = []
    async with GateTestApp().run_test(size=(120, 40)) as pilot:
        modal = await _open(pilot, mac_gate_data(), results)
        if queued:
            # Both keys reach the app before it handles either one, the way
            # SSH and tmux can deliver a quick pair.
            pilot.app.post_message(events.Key("y", "y"))
            pilot.app.post_message(
                events.Key(second, second if len(second) == 1 else "\r")
            )
        else:
            await _open_panel(pilot)
            await pilot.press(second)
        await wait_for(pilot, lambda: bool(clipboard))
        await wait_for(pilot, lambda: pilot.app.screen is modal)

        assert clipboard == [expected]
        assert results == []


async def test_bare_digit_still_submits(clipboard: list[str]) -> None:
    results: list[CustomGateModalResult | None] = []
    async with GateTestApp().run_test(size=(120, 40)) as pilot:
        await _open(pilot, mac_gate_data(), results)
        await pilot.press("1")
        await wait_for(pilot, lambda: bool(results))

    assert results == [CustomGateModalResult(("ready",), None)]
    assert clipboard == []


@pytest.mark.parametrize("how", ["key", "click"])
async def test_copying_keeps_decision_toggle_note_and_scroll(
    clipboard: list[str], how: str
) -> None:
    results: list[CustomGateModalResult | None] = []
    gate = with_found_values(
        data(
            options=(
                option("approve", feedback="optional"),
                option("audit", selected=False),
                option("reject"),
            ),
            branches=(("approve", "audit"), ("reject",)),
            groups=(GateGroup(("approve", "audit"), "Approve", "✅"),),
            notes=("Run `make deploy` first.", *(f"line {n}" for n in range(30))),
        )
    )
    async with StyledGateTestApp().run_test(size=(100, 24)) as pilot:
        modal = await _open(pilot, gate, results)
        controls = modal.query_one(GateBranchControls)
        controls.toggle_option(0, 1)
        modal.query_one("#gate-option-0-0", Button).focus()
        await pilot.press("i")
        await wait_for(pilot, lambda: isinstance(pilot.app.screen, GateInputPanel))
        open_panel(pilot.app).query_one(VimTextArea).text = "keep me"
        await pilot.pause()
        open_panel(pilot.app).action_cancel()
        # Closing the note panel puts focus back first; then pick a decision.
        await wait_for(
            pilot, lambda: modal.query_one("#gate-option-0-0", Button).has_focus
        )
        await pilot.pause()
        modal.query_one("#gate-singleton-1", Button).focus(scroll_visible=False)
        await pilot.pause()
        scroll = modal.query_one("#custom-gate-review-scroll", VerticalScroll)
        # Bring the cue into view, but leave the pane at a non-default offset.
        cue = modal.query_one(_CUE, _GateCopyCue)
        scroll.scroll_to_widget(cue, animate=False)
        await pilot.pause()
        offset = scroll.scroll_y
        assert offset > 0

        if how == "click":
            await pilot.click(_CUE)
            await wait_for(pilot, lambda: isinstance(pilot.app.screen, GateCopyModal))
            await pilot.pause()
        else:
            await _open_panel(pilot)
        await pilot.press("1")
        await wait_for(pilot, lambda: bool(clipboard))
        await pilot.pause()

        assert clipboard == ["make deploy"]
        assert pilot.app.screen is modal
        assert modal.query_one("#gate-singleton-1", Button).has_focus
        assert scroll.scroll_y == offset
        assert results == []

        # Submitting afterwards sends the same toggles and typed note.
        await pilot.press("1")
        await wait_for(pilot, lambda: bool(results))
    assert results == [CustomGateModalResult(("approve", "audit"), "keep me")]


async def test_escape_closes_only_the_panel(clipboard: list[str]) -> None:
    results: list[CustomGateModalResult | None] = []
    async with GateTestApp().run_test(size=(120, 40)) as pilot:
        modal = await _open(pilot, mac_gate_data(), results)
        await _open_panel(pilot)
        await pilot.press("escape")
        await wait_for(pilot, lambda: pilot.app.screen is modal)
        assert results == []
        assert clipboard == []


async def test_cue_is_one_line_outside_the_control_ring() -> None:
    async with StyledGateTestApp().run_test(size=(120, 40)) as pilot:
        modal = await _open(pilot, mac_gate_data(), [])
        cue = modal.query_one(_CUE, _GateCopyCue)
        assert cue.render().plain == "Copy · 5 found · y"  # type: ignore[union-attr]
        assert cue.size.height == 1
        assert not cue.focusable
        assert cue.id not in modal._gate_control_ids()


async def test_nothing_found_hides_the_cue_but_y_still_copies_notes(
    clipboard: list[str],
) -> None:
    gate = with_found_values(data(options=(option("go"),), branches=(("go",),)))
    async with GateTestApp().run_test(size=(120, 40)) as pilot:
        modal = await _open(pilot, gate, [])
        assert not modal.query(_GateCopyCue)
        await _open_panel(pilot)
        await pilot.press("t")
        await wait_for(pilot, lambda: bool(clipboard))
        assert clipboard == ["Review guarded work."]


async def test_backtick_styling_keeps_every_displayed_character() -> None:
    async with GateTestApp().run_test(size=(120, 40)) as pilot:
        modal = await _open(pilot, mac_gate_data(), [])
        rendered = modal.query_one("#custom-gate-notes", Static).render()
        assert rendered.plain == _NOTES_TEXT  # type: ignore[union-attr]
        assert rendered.spans  # type: ignore[union-attr]


def _y_action() -> GateActionsData:
    return GateActionsData(
        operations=(
            GateOperation.from_mapping(
                {
                    "id": "show",
                    "kind": "run_command",
                    "command": {"argv": ["commands/show"]},
                    "label": "Show diff",
                    "key": "y",
                },
                0,
            ),
        )
    )


async def test_action_that_asked_for_y_moves_and_shows_its_new_key() -> None:
    gate = replace(mac_gate_data(), actions=_y_action())
    async with GateTestApp().run_test(size=(120, 40)) as pilot:
        modal = await _open(pilot, gate, [])
        button = modal.query_one("#gate-action-0", Button)
        assert str(button.label) == "a Show diff"
        assert "a Show diff" in modal._footer_text().plain
        assert "y copy" in modal._footer_text().plain
        await _open_panel(pilot)


async def test_reviewer_keymap_that_uses_y_keeps_its_meaning(
    clipboard: list[str],
) -> None:
    results: list[CustomGateModalResult | None] = []
    async with StyledGateTestApp().run_test(size=(120, 40)) as pilot:
        modal = await _open(
            pilot,
            mac_gate_data(),
            results,
            gate_keymaps=GateModalKeymaps(next_control="y,down"),
        )
        assert "y copy" not in modal._footer_text().plain
        cue = modal.query_one(_CUE, _GateCopyCue)
        assert cue.render().plain == "Copy · 5 found"  # type: ignore[union-attr]

        await pilot.press("y")
        await pilot.pause()
        assert pilot.app.screen is modal
        assert modal.query_one("#gate-singleton-1", Button).has_focus

        await pilot.click(_CUE)
        await wait_for(pilot, lambda: isinstance(pilot.app.screen, GateCopyModal))
        await pilot.pause()
        await pilot.press("1")
        await wait_for(pilot, lambda: bool(clipboard))
        assert clipboard == ["claude auth status"]
        assert results == []


async def test_percent_copy_mode_still_receives_y(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    row = CopyAsRow(
        key="y", key_display="y", target="raw", label="Raw", category="Identity"
    )
    monkeypatch.setattr(
        "sase.ace.tui.actions.clipboard._core.build_copy_as_context",
        lambda _app: CopyAsContext(
            group="patches", subtitle="", unknown_context="patches", rows=(row,)
        ),
    )
    async with AcePage() as page:
        forwarded: list[str] = []

        def handle(key: str) -> bool:
            forwarded.append(key)
            page.app._copy_mode_active = False
            return True

        monkeypatch.setattr(page.app, "_handle_copy_key", handle)
        page.app.push_screen(CustomGateModal(mac_gate_data()))
        await page.expect_modal("CustomGateModal")

        # ``%`` opens the app's own palette over the gate, and ``y`` is its key.
        await page.press("percent_sign")
        await page.expect_modal("CopyAsModal")
        await page.press("y")
        await page.expect_modal("CustomGateModal")
        assert forwarded == ["y"]

        # Copy mode can also be active with no palette in between. The gate's
        # priority binding must then step aside and let the app have the key.
        page.app._copy_mode_active = True
        await page.press("y")
        await page.expect_modal("CustomGateModal")
        assert forwarded == ["y", "y"]

        # The next ``y`` is the gate's own again.
        await page.press("y")
        await page.expect_modal("GateCopyModal")
        assert forwarded == ["y", "y"]


async def test_check_marks_survive_reopening_the_same_gate(
    clipboard: list[str],
) -> None:
    async with GateTestApp().run_test(size=(120, 40)) as pilot:
        modal = await _open(pilot, mac_gate_data(), [], copy_bundle_key="/gate/a")
        await _open_panel(pilot)
        await pilot.press("2")
        await wait_for(pilot, lambda: modal._copied_texts() == {"claude auth login"})
        await pilot.press("q")
        await wait_for(pilot, lambda: pilot.app.screen is not modal)

        await _open(pilot, mac_gate_data(), [], copy_bundle_key="/gate/a")
        panel = await _open_panel(pilot)
        markers = [row.marker for row in panel.context.rows]
        assert markers == [None, "✓", None, None, None, None]
        assert clipboard == ["claude auth login"]


async def test_p_copies_the_edited_document_and_clears_an_old_block(
    clipboard: list[str],
) -> None:
    gate = replace(
        mac_gate_data(preview_name="plan.md", preview_text="# Cut\n"),
        preview_copy_blocked="Only part is shown",
    )
    async with GateTestApp().run_test(size=(120, 40)) as pilot:
        app = pilot.app
        assert isinstance(app, GateTestApp)
        modal = await _open(pilot, gate, [])
        panel = await _open_panel(pilot)
        await pilot.press("p")
        await pilot.pause()
        assert app.screen is panel
        assert app.recorded_notifications == [("Only part is shown", "warning")]
        assert clipboard == []
        await pilot.press("escape")
        await wait_for(pilot, lambda: app.screen is modal)

        modal.render_reviewed_content("# Edited\n\nWhole file.\n")
        await _open_panel(pilot)
        await pilot.press("p")
        await wait_for(pilot, lambda: bool(clipboard))
        assert clipboard == ["# Edited\n\nWhole file.\n"]


async def test_declared_snippets_are_pasted_in_order_with_y_enter(
    clipboard: list[str],
) -> None:
    results: list[CustomGateModalResult | None] = []
    gate = mac_gate_data(MAC_GATE_SNIPPETS)
    async with GateTestApp().run_test(size=(120, 40)) as pilot:
        modal = await _open(pilot, gate, results)
        cue = modal.query_one(_CUE, _GateCopyCue)
        assert (
            cue.render().plain  # type: ignore[union-attr]
            == "Copy · 2 snippets · 3 found · y"
        )
        # Each ``y`` ``Enter`` takes the next uncopied snippet.
        for count, item in enumerate(MAC_GATE_SNIPPETS, start=1):
            await _open_panel(pilot)
            await pilot.press("enter")
            await wait_for(pilot, lambda n=count: len(modal._copied_texts()) == n)
            assert clipboard[-1] == item.text
        assert clipboard == ["claude auth status", MAC_GATE_COMMAND]

        # With every snippet copied, the panel is back on the whole notes.
        panel = await _open_panel(pilot)
        assert panel.context.initial_row_key == "t"
        await pilot.press("3")
        await wait_for(pilot, lambda: len(clipboard) == 3)
        assert clipboard[-1] == "claude auth login"
        assert results == []


async def test_a_copies_every_declared_snippet_and_checks_them_all(
    clipboard: list[str],
) -> None:
    results: list[CustomGateModalResult | None] = []
    texts = [item.text for item in MAC_GATE_SNIPPETS]
    async with GateTestApp().run_test(size=(120, 40)) as pilot:
        modal = await _open(pilot, mac_gate_data(MAC_GATE_SNIPPETS), results)
        await _open_panel(pilot)
        await pilot.press("a")
        await wait_for(pilot, lambda: modal._copied_texts() == set(texts))
        assert clipboard == ["\n".join(texts)]
        assert pilot.app.screen is modal
        assert results == []


async def test_only_malformed_snippets_still_show_a_cue_and_open(
    clipboard: list[str],
) -> None:
    gate = replace(
        data(options=(option("go"),), branches=(("go",),)), copy_unavailable=1
    )
    async with GateTestApp().run_test(size=(120, 40)) as pilot:
        modal = await _open(pilot, gate, [])
        cue = modal.query_one(_CUE, _GateCopyCue)
        assert cue.render().plain == "Copy · 1 unavailable · y"  # type: ignore[union-attr]
        await _open_panel(pilot)
        await pilot.press("enter")
        await wait_for(pilot, lambda: bool(clipboard))
        assert clipboard == ["Review guarded work."]
