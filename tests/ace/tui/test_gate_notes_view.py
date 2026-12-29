"""How the custom gate draws its notes: cells, styles, wrapping, selection."""

from __future__ import annotations

from dataclasses import replace

import pytest
from textual.content import Content
from textual.pilot import Pilot
from textual.selection import SELECT_ALL
from textual.widgets import Static

from sase.ace.testing import wait_for
from sase.ace.tui.modals.custom_gate_modal import CustomGateModal, CustomGateModalData
from sase.ace.tui.modals.gate_copy_items import join_gate_notes
from sase.ace.tui.modals.gate_notes_view import GateNotesView
from sase.ace.tui.modals.question_pane_cues import (
    COPIED_CHIP_STYLE,
    UNCOPIED_CHIP_STYLE,
)
from sase.core.question_copy_facade import QuestionCopyItem

from ._custom_gate_modal_helpers import (
    StyledGateTestApp,
    data,
    option,
    wait_for_terminal,
)
from ._gate_copy_helpers import (
    MAC_GATE_NOTES,
    RELEASE_REHEARSAL_URL,
    RELEASE_STRUCTURED_NOTES,
    mac_gate_data,
    open_gate,
    record_clipboard,
    release_gate_data,
    with_found_values,
)

_FOUND_STYLE = "underline $text on #00D7AF 10%"


def _gate(*notes: str, snippets: tuple[str, ...] = ()) -> CustomGateModalData:
    return with_found_values(
        data(options=(option("go"),), branches=(("go",),), notes=notes),
        tuple(QuestionCopyItem(text) for text in snippets),
    )


def _cells(modal: CustomGateModal) -> list[Static]:
    return list(modal.query_one(GateNotesView).query(Static))


def _content(cell: Static) -> Content:
    content = cell.render()
    assert isinstance(content, Content)
    return content


def _styled(modal: CustomGateModal, style: str) -> list[str]:
    """Return every run of characters whose winning style is *style*."""
    runs: list[str] = []
    for content in map(_content, _cells(modal)):
        winners = [""] * len(content.plain)
        for start, end, applied in content.spans:
            winners[start:end] = [str(applied)] * (end - start)
        previous = ""
        for char, winner in zip(content.plain, winners, strict=True):
            if winner == style:
                if previous != style:
                    runs.append("")
                runs[-1] += char
            previous = winner
    return runs


def _select_all(modal: CustomGateModal) -> str | None:
    modal.selections = dict.fromkeys(_cells(modal), SELECT_ALL)
    return modal.get_selected_text()


@pytest.mark.parametrize(
    "notes",
    [
        MAC_GATE_NOTES,
        RELEASE_STRUCTURED_NOTES,
        ("Merge <branch> as [red]x[/] with <b>care</b>.", "A:   1\r\nBB: 2\r\n\r\nend"),
        ("Run\n```sh\nmake a\n\nmake b\n```", "- one\n  more\n-  two", "", "last"),
    ],
    ids=["steps", "facts", "literal", "code"],
)
async def test_cells_hold_and_select_the_exact_notes(notes: tuple[str, ...]) -> None:
    async with StyledGateTestApp().run_test(size=(120, 50)) as pilot:
        modal = await open_gate(pilot, _gate(*notes))
        # The display drops carriage returns, as it did for one flat text.
        assert _select_all(modal) == join_gate_notes(notes).replace("\r", "")


async def test_values_wear_declared_found_and_copied_styles() -> None:
    gate = _gate(
        "Copy `y` or copy y, then `make deploy --all`.",
        "Fragments: `make deploy` stays free, but remake deploys does not.",
        "```\nfirst line\nsecond line\n```",
        snippets=("y", "make deploy", "first line\nsecond line"),
    )
    gate = replace(gate, copy_candidates=())
    async with StyledGateTestApp().run_test(size=(120, 50)) as pilot:
        modal = await open_gate(pilot, gate)
        assert _styled(modal, UNCOPIED_CHIP_STYLE) == [
            "y",
            "y",
            "make deploy",
            "make deploy",
            "first line\nsecond line",
        ]
        modal._mark_copied({"make deploy"})
        assert _styled(modal, COPIED_CHIP_STYLE) == ["make deploy", "make deploy"]


async def test_a_found_value_never_shows_a_leftover_of_a_declared_one() -> None:
    # The detector offers the longer command; the declared part still wins.
    gate = _gate("Run `make deploy --all` or `make test`.", snippets=("make deploy",))
    assert [item.text for item in gate.copy_candidates] == [
        "make deploy --all",
        "make test",
    ]
    async with StyledGateTestApp().run_test(size=(120, 50)) as pilot:
        modal = await open_gate(pilot, gate)
        assert _styled(modal, UNCOPIED_CHIP_STYLE) == ["make deploy"]
        assert _styled(modal, _FOUND_STYLE) == ["make test"]


async def test_crlf_notes_keep_styles_on_the_right_characters() -> None:
    gate = _gate("Branch: main\r\nCommit: abc\r\n\r\nThen run `x-1`", snippets=("x-1",))
    async with StyledGateTestApp().run_test(size=(120, 50)) as pilot:
        modal = await open_gate(pilot, gate)
        assert _styled(modal, UNCOPIED_CHIP_STYLE) == ["x-1"]
        assert _styled(modal, "bold $text-accent") == ["Branch:", "Commit:"]


async def test_copying_a_found_value_restyles_the_mounted_cells() -> None:
    async with StyledGateTestApp().run_test(size=(120, 50)) as pilot:
        modal = await open_gate(pilot, mac_gate_data(), copy_bundle_key="/gate/a")
        cells = _cells(modal)
        assert "claude auth login" in _styled(modal, _FOUND_STYLE)

        modal._mark_copied({"claude auth login"})
        assert _cells(modal) == cells
        assert _styled(modal, COPIED_CHIP_STYLE) == ["claude auth login"]
        assert "claude auth login" not in _styled(modal, _FOUND_STYLE)

        # A reopened gate starts from the same progress.
        await pilot.press("q")
        again = await open_gate(pilot, mac_gate_data(), copy_bundle_key="/gate/a")
        assert _styled(again, COPIED_CHIP_STYLE) == ["claude auth login"]


async def test_t_copies_the_joined_notes_whatever_their_layout(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    clipboard = record_clipboard(monkeypatch)
    async with StyledGateTestApp().run_test(size=(120, 50)) as pilot:
        await open_gate(pilot, release_gate_data(RELEASE_STRUCTURED_NOTES))
        await pilot.press("y", "t")
        await wait_for(pilot, lambda: bool(clipboard))
        assert clipboard == [join_gate_notes(RELEASE_STRUCTURED_NOTES)]


async def _drag(
    pilot: Pilot[None],
    start: tuple[Static, tuple[int, int]],
    end: tuple[Static, tuple[int, int]],
) -> str | None:
    await pilot.mouse_down(start[0], offset=start[1])
    await pilot.hover(end[0], offset=end[1])
    await pilot.pause()
    selected = pilot.app.screen.get_selected_text()
    await pilot.mouse_up(end[0], offset=end[1])
    return selected


async def test_mouse_selection_crosses_a_fact_row_and_notes() -> None:
    gate = _gate("First note.", "Branch: main\nCommit:    abc", "Last note.")
    async with StyledGateTestApp().run_test(size=(120, 50)) as pilot:
        modal = await open_gate(pilot, gate)
        first, _, _, commit, value, last = _cells(modal)

        # The separator is the authored one, not the padding of the column.
        assert await _drag(pilot, (commit, (0, 0)), (value, (3, 0))) == "Commit:    abc"
        assert await _drag(pilot, (first, (6, 0)), (last, (4, 0))) == (
            "note.\nBranch: main\nCommit:    abc\nLast"
        )


async def test_blank_rows_indents_and_columns_come_from_layout() -> None:
    gate = _gate("Lead.", "A: 1\nLonger: 2", "- one\n- two")
    async with StyledGateTestApp().run_test(size=(120, 50)) as pilot:
        modal = await open_gate(pilot, gate)
        lead, a, one, longer, two, *_ = _cells(modal)
        top = lead.region.y
        assert [cell.region.y - top for cell in _cells(modal)] == [
            0,
            2,
            2,
            3,
            3,
            5,
            5,
            6,
            6,
        ]
        assert one.region.x == two.region.x == a.region.x + len("Longer: ")
        assert longer.region.x == lead.region.x


async def test_wide_labels_align_by_cells() -> None:
    async with StyledGateTestApp().run_test(size=(120, 50)) as pilot:
        modal = await open_gate(pilot, _gate("警告: a\nB: b"))
        _, a, label, b = _cells(modal)
        assert a.region.x == b.region.x == label.region.x + 6


async def test_prose_stops_at_a_readable_measure() -> None:
    gate = _gate("word " * 60, "- " + "word " * 60, "```\n" + "x" * 115 + "\n```")
    async with StyledGateTestApp().run_test(size=(200, 60)) as pilot:
        modal = await open_gate(pilot, gate)
        prose, marker, item, code = _cells(modal)
        assert prose.region.width == 104
        assert item.region.right - marker.region.x == 104
        assert code.region.width > 104
        assert code.region.height == 3


async def test_facts_stack_and_unstack_across_the_threshold() -> None:
    gate = release_gate_data(RELEASE_STRUCTURED_NOTES)
    async with StyledGateTestApp().run_test(size=(120, 50)) as pilot:
        modal = await open_gate(pilot, gate)
        view = modal.query_one(GateNotesView)
        _, label, value, *_ = _cells(modal)

        def beside() -> bool:
            return value.region.y == label.region.y and value.region.x > label.region.x

        def below() -> bool:
            return value.region.y == label.region.y + 1

        await wait_for(pilot, beside)
        for width, stacked in ((70, True), (120, False)):
            await pilot.resize_terminal(width, 50)
            await wait_for_terminal(pilot, width, 50)
            await wait_for(pilot, below if stacked else beside)
            assert (view.size.width < 60) is stacked


async def test_narrow_rail_shows_all_of_a_long_url_and_the_full_cue() -> None:
    gate = replace(
        release_gate_data(
            (*RELEASE_STRUCTURED_NOTES, "Try `make a`, `make b`, or `make c`."),
            preview_name="release.md",
            preview_text="# Release\n",
        ),
        copy_unavailable=1,
    )
    async with StyledGateTestApp().run_test(size=(120, 40)) as pilot:
        modal = await open_gate(pilot, gate)
        view = modal.query_one(GateNotesView)
        assert view.has_class("-stacked")

        url = next(c for c in _cells(modal) if c.render() == RELEASE_REHEARSAL_URL)
        assert url.region.right <= view.region.right
        assert url.size.height > 1
        assert "".join(_painted(url)) == RELEASE_REHEARSAL_URL

        cue = modal.query_one("#custom-gate-copy-cue", Static)
        assert cue.region.right <= view.region.right
        assert cue.size.height == 2
        assert " ".join(_painted(cue)) == (
            "Copy · 2 snippets · 1 unavailable · 3 found · y"
        )


def _painted(widget: Static) -> list[str]:
    """Return the text of each row the widget really paints."""
    return [widget.render_line(y).text.strip() for y in range(widget.size.height)]


async def test_no_notes_keeps_the_fallback() -> None:
    gate = replace(_gate("x"), notes=())
    async with StyledGateTestApp().run_test(size=(120, 40)) as pilot:
        modal = await open_gate(pilot, gate)
        assert [_content(cell).plain for cell in _cells(modal)] == [
            "No notes were provided."
        ]
