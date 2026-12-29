"""The snippet list under a custom gate's copy cue."""

from __future__ import annotations

import asyncio
from dataclasses import replace
from typing import Any

import pytest
from textual.pilot import Pilot
from textual.widgets import Static

from sase.ace.testing import wait_for
from sase.ace.tui.actions.clipboard._delivery import CopyDeliveryOutcome
from sase.ace.tui.keymaps import GateModalKeymaps
from sase.ace.tui.modals.custom_gate_modal import (
    CustomGateModal,
    CustomGateModalData,
    CustomGateModalResult,
)
from sase.ace.tui.modals.gate_copy_modal import GateCopyModal
from sase.ace.tui.modals.question_copy_shelf import QuestionCopyShelf, _QuestionCopyCard
from sase.core.question_copy_facade import QuestionCopyItem

from ._custom_gate_modal_helpers import GateTestApp, StyledGateTestApp, data, option
from ._gate_copy_helpers import (
    MAC_GATE_COMMAND,
    MAC_GATE_SNIPPETS,
    mac_gate_data,
    open_gate,
    record_clipboard,
)


@pytest.fixture(name="clipboard")
def clipboard_fixture(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    return record_clipboard(monkeypatch)


def _gate(*texts: str) -> CustomGateModalData:
    return replace(
        data(options=(option("go"),), branches=(("go",),)),
        copy_snippets=tuple(QuestionCopyItem(text) for text in texts),
    )


def _cards(modal: CustomGateModal) -> list[_QuestionCopyCard]:
    return list(modal.query(_QuestionCopyCard))


def _copied_cards(modal: CustomGateModal) -> list[str]:
    return [card.item_text for card in _cards(modal) if card.has_class("-copied")]


async def _click_card(pilot: Pilot[None], modal: CustomGateModal, index: int) -> None:
    value = _cards(modal)[index].query_one(".question-copy-value", Static)
    value.scroll_visible(animate=False)
    await pilot.pause()
    await pilot.click(value)
    await pilot.pause()


async def _open_panel(pilot: Pilot[None]) -> GateCopyModal:
    await pilot.press("y")
    await wait_for(pilot, lambda: isinstance(pilot.app.screen, GateCopyModal))
    await pilot.pause()
    screen = pilot.app.screen
    assert isinstance(screen, GateCopyModal)
    return screen


async def test_pills_print_the_chord_the_panel_accepts() -> None:
    texts = [f"value-{n}" for n in range(20)]
    async with StyledGateTestApp().run_test(size=(120, 60)) as pilot:
        modal = await open_gate(pilot, _gate(*texts))
        cards = _cards(modal)
        pills = [
            str(card.query_one(".question-copy-pill", Static).content)[1:-1]
            for card in cards
        ]
        panel = await _open_panel(pilot)
        rows = {row.value: row.key for row in panel.context.rows}

        assert [card.item_text for card in cards] == texts
        assert pills == [f"y{rows[text]}" for text in texts]
        # Digits, then letters, without the panel's own ``p`` for the preview.
        assert pills[8:12] == ["y9", "y0", "yb", "yc"]
        assert "yp" not in pills


async def test_shelf_shows_a_declared_value_the_notes_never_mention(
    clipboard: list[str],
) -> None:
    results: list[CustomGateModalResult | None] = []
    async with StyledGateTestApp().run_test(size=(120, 50)) as pilot:
        modal = await open_gate(pilot, _gate("nowhere in the notes"), results)
        shelf = modal.query_one(QuestionCopyShelf)
        assert shelf.display
        assert shelf.region.y == modal.query_one("#custom-gate-copy-cue").region.bottom

        await _click_card(pilot, modal, 0)
        await wait_for(pilot, lambda: bool(clipboard))
        assert clipboard == ["nowhere in the notes"]
        assert results == []


async def test_gate_without_valid_snippets_mounts_no_shelf() -> None:
    for gate in (mac_gate_data(), replace(_gate(), copy_unavailable=2)):
        async with StyledGateTestApp().run_test(size=(120, 50)) as pilot:
            modal = await open_gate(pilot, gate)
            assert modal.query("#custom-gate-copy-cue")
            assert not modal.query(QuestionCopyShelf)


async def test_rebound_y_hides_the_pills_and_keeps_the_click(
    clipboard: list[str],
) -> None:
    async with StyledGateTestApp().run_test(size=(120, 50)) as pilot:
        modal = await open_gate(
            pilot,
            mac_gate_data(MAC_GATE_SNIPPETS),
            gate_keymaps=GateModalKeymaps(next_control="y,down"),
        )
        for card in _cards(modal):
            assert not card.query_one(".question-copy-pill", Static).display
            assert card.query_one(".question-copy-body").region.x == card.region.x
        await _click_card(pilot, modal, 1)
        await wait_for(pilot, lambda: bool(clipboard))
        assert clipboard == [MAC_GATE_COMMAND]


async def test_percent_copy_mode_blocks_a_card_click(clipboard: list[str]) -> None:
    async with StyledGateTestApp().run_test(size=(120, 50)) as pilot:
        modal = await open_gate(pilot, mac_gate_data(MAC_GATE_SNIPPETS))
        pilot.app._copy_mode_active = True  # type: ignore[attr-defined]
        await _click_card(pilot, modal, 0)
        assert clipboard == []
        assert _copied_cards(modal) == []


async def test_card_and_panel_copies_add_up_and_survive_reopening(
    clipboard: list[str],
) -> None:
    first, second = (item.text for item in MAC_GATE_SNIPPETS)
    gate = mac_gate_data(MAC_GATE_SNIPPETS)
    async with StyledGateTestApp().run_test(size=(120, 50)) as pilot:
        modal = await open_gate(pilot, gate, copy_bundle_key="/gate/a")
        await _click_card(pilot, modal, 1)
        await wait_for(pilot, lambda: _copied_cards(modal) == [second])
        assert _cards(modal)[1].has_class("-flash")

        # The panel reports only what it copied; the first mark must stay.
        await _open_panel(pilot)
        await pilot.press("1")
        await wait_for(pilot, lambda: _copied_cards(modal) == [first, second])
        assert clipboard == [second, first]

        await pilot.press("q")
        await wait_for(pilot, lambda: pilot.app.screen is not modal)
        again = await open_gate(pilot, gate, copy_bundle_key="/gate/a")
        assert _copied_cards(again) == [first, second]
        other = await open_gate(pilot, gate, copy_bundle_key="/gate/b")
        assert _copied_cards(other) == []


async def test_copy_all_checks_every_card(clipboard: list[str]) -> None:
    texts = [item.text for item in MAC_GATE_SNIPPETS]
    async with StyledGateTestApp().run_test(size=(120, 50)) as pilot:
        modal = await open_gate(pilot, mac_gate_data(MAC_GATE_SNIPPETS))
        await _open_panel(pilot)
        await pilot.press("a")
        await wait_for(pilot, lambda: _copied_cards(modal) == texts)
        assert clipboard == ["\n".join(texts)]


async def test_failed_delivery_marks_and_flashes_nothing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    attempts: list[str] = []

    def fail(_owner: object, value: str, **_kwargs: Any) -> asyncio.Future[Any]:
        attempts.append(value)
        outcome: asyncio.Future[Any] = asyncio.get_running_loop().create_future()
        outcome.set_result(CopyDeliveryOutcome.FAILED)
        return outcome

    monkeypatch.setattr(
        "sase.ace.tui.modals.copy_panel_mixin.schedule_copy_delivery", fail
    )
    async with GateTestApp().run_test(size=(120, 50)) as pilot:
        modal = await open_gate(pilot, mac_gate_data(MAC_GATE_SNIPPETS))
        await _click_card(pilot, modal, 0)
        assert attempts == [MAC_GATE_SNIPPETS[0].text]
        assert modal._copied_texts() == set()
        assert _copied_cards(modal) == []
        assert not any(card.has_class("-flash") for card in _cards(modal))
