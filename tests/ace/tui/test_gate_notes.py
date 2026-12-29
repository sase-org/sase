"""Layout, label, and copy-range rules for a gate's notes."""

from __future__ import annotations

import pytest
from hypothesis import given
from hypothesis import strategies as st
from textual.content import Content

from sase.ace.tui.modals.gate_copy_items import join_gate_notes
from sase.ace.tui.modals.gate_notes import GateNotes, NoteRole, parse_gate_notes

_SHA = "777a4833fd7f0c1e5b2d94a86e3fb07c1d52a9e4"

#: One parsed block: its kind, the blank rows above it, and its cell texts.
Layout = tuple[str, int, list[tuple[str | None, str]]]


def _layout(*notes: str) -> list[Layout]:
    parsed = parse_gate_notes(notes)
    return [
        (
            block.kind,
            block.gap,
            [
                (
                    None if row.head is None else parsed.source(row.head),
                    parsed.source(row.body),
                )
                for row in block.rows
            ],
        )
        for block in parsed.blocks
    ]


def _marked(parsed: GateNotes, *roles: NoteRole) -> list[str]:
    return [
        parsed.text[start:end] for start, end, role in parsed.spans if role in roles
    ]


def _labels(*notes: str) -> list[str]:
    return _marked(parse_gate_notes(notes), "label")


def test_note_boundaries_decide_between_paragraphs_and_facts() -> None:
    apart, together = ("A: x", "B: y"), ("A: x\nB: y",)
    assert join_gate_notes(apart) == join_gate_notes(together)

    assert _layout(*apart) == [
        ("text", 0, [(None, "A: x")]),
        ("text", 1, [(None, "B: y")]),
    ]
    assert _layout(*together) == [("fact", 0, [("A:", "x"), ("B:", "y")])]
    assert _labels(*apart) == _labels(*together) == ["A:", "B:"]


def test_facts_need_a_run_of_short_labels_with_values() -> None:
    assert _layout("Intro\nBranch:   main\nCommit: abc\nOutro") == [
        ("text", 0, [(None, "Intro")]),
        ("fact", 0, [("Branch:", "main"), ("Commit:", "abc")]),
        ("text", 0, [(None, "Outro")]),
    ]
    for lonely in (
        "Branch: main\nno label here",
        "Branch: main\nCommit:",
        f"Branch: main\n{'x' * 25}: abc",
        "Branch: main\n\nCommit: abc",
    ):
        assert all(kind == "text" for kind, _, _ in _layout(lonely)), lonely
    assert _layout(f"{'x' * 24}: a\nB: b")[0][0] == "fact"


@pytest.mark.parametrize("marker", ["-", "*", "•", "1.", "12)"])
def test_items_keep_their_continuation_lines(marker: str) -> None:
    assert _layout(f"{marker} one\n  more\n{marker} two\n\nafter") == [
        ("item", 0, [(marker, "one\n  more")]),
        ("item", 0, [(marker, "two")]),
        ("text", 1, [(None, "after")]),
    ]


@pytest.mark.parametrize("line", ["-x", "123. x", "**bold** x", "1.5 GB", "–  x"])
def test_lookalike_markers_stay_prose(line: str) -> None:
    assert _layout(line) == [("text", 0, [(None, line)])]


def test_gaps_separate_notes_but_not_adjacent_bullets() -> None:
    gaps = [
        gap
        for _, gap, _ in _layout("Lead", "- a", "- b", "1. c", "2. d", "", "", "- e")
    ]
    # Steps are often whole paragraphs, so unlike bullets they get a blank row.
    assert gaps == [0, 1, 0, 1, 1, 2]


def test_authored_blank_lines_survive_in_lists_and_prose() -> None:
    assert [gap for _, gap, _ in _layout("- a\n\n\n- b\n \nc")] == [0, 2, 1]
    # A blank line at a note's edge already separates it from its neighbor.
    assert [gap for _, gap, _ in _layout("a\n", "b", "\n\nc")] == [0, 1, 2]


def test_fence_spanning_notes_is_one_literal_block() -> None:
    notes = ("Run:\n```sh\n- a: b\n", f"**x** {_SHA}\n```", "after")
    parsed = parse_gate_notes(notes)

    assert _layout(*notes) == [
        ("text", 0, [(None, "Run:")]),
        ("code", 0, [(None, f"```sh\n- a: b\n\n**x** {_SHA}\n```")]),
        ("text", 1, [(None, "after")]),
    ]
    assert _marked(parsed, "marker", "strong", "delimiter", "hash") == []
    assert _marked(parsed, "label") == ["Run:"]
    assert _marked(parsed, "fence") == ["```sh", "```"]


def test_unclosed_fence_is_ordinary_text() -> None:
    assert _layout("```sh\n- item") == [
        ("text", 0, [(None, "```sh")]),
        ("item", 0, [("-", "item")]),
    ]


def test_fence_ends_a_list_item() -> None:
    assert [kind for kind, _, _ in _layout("1. Run\n```\nx\n```\nthen")] == [
        "item",
        "code",
        "text",
    ]


@pytest.mark.parametrize(
    ("note", "label"),
    [
        ("Safety: nothing is deleted.", "Safety:"),
        ("If you decline (or wait): nothing.", "If you decline (or wait):"),
        ("Checks that passed:\n- all", "Checks that passed:"),
        ("- Rollback: revert it", "Rollback:"),
        ("警告: 注意", "警告:"),
        (f"{'x' * 48}: y", f"{'x' * 48}:"),
    ],
)
def test_labels_open_prose_and_items(note: str, label: str) -> None:
    assert _labels(note) == [label]


@pytest.mark.parametrize(
    "note",
    [
        "Starts at 22:34 EST",
        "At 22:34 EST: go",
        "https://example.com/a: b",
        "Ends here:",
        "Ends here:\n \n",
        ": no name",
        "Done (see: below)",
        "Closed) early: x",
        "Run `x`: y",
        "It is ready. Next: ship",
        f"{'x' * 49}: y",
        "Wrapped prose\nLabel: too late",
    ],
)
def test_other_colons_are_not_labels(note: str) -> None:
    assert _labels(note) == []


def test_labels_are_tried_again_after_a_blank_line_only() -> None:
    assert _labels("Intro\n\nRisk: low\nand more\nCost: none") == ["Risk:"]


def test_emphasis_and_hashes_stay_out_of_code() -> None:
    parsed = parse_gate_notes(
        (
            f"**Really** `f(**kw)` and `g(**kw)` at {_SHA} or `{_SHA}`",
            "** a ** b",
            "**x\ny**",
        )
    )
    assert _marked(parsed, "strong") == ["Really"]
    assert _marked(parsed, "delimiter") == ["**", "**"]
    assert _marked(parsed, "hash") == [_SHA]
    assert _marked(parsed, "code") == ["f(**kw)", "g(**kw)", _SHA]


def test_only_long_hex_words_are_hashes() -> None:
    parsed = parse_gate_notes((f"{'a' * 19} {'b' * 20} {'c' * 20}z",))
    assert _marked(parsed, "hash") == ["b" * 20]


def test_copy_marks_skip_word_fragments() -> None:
    parsed = parse_gate_notes(("Press y to copy, `y` or key_y.",), declared=("y",))
    starts = [start for start, _, role in parsed.spans if role == "declared"]
    assert starts == [6, 18]


def test_declared_values_beat_found_ones_and_longest_beats_shorter() -> None:
    text = "Run make deploy now, then make deploy --all"
    parsed = parse_gate_notes(
        (text,),
        declared=("make", "make deploy"),
        found=("make deploy now", "make deploy --all", "then"),
    )
    assert _marked(parsed, "declared") == ["make deploy", "make deploy"]
    # A found value that lost part of itself shows no leftover fragment.
    assert _marked(parsed, "found") == ["then"]


def test_copied_state_changes_only_the_role() -> None:
    notes, values = ("Use a-1 or b-2.",), {"declared": ("a-1",), "found": ("b-2",)}
    before = parse_gate_notes(notes, **values)
    after = parse_gate_notes(notes, **values, copied={"a-1", "b-2"})

    assert _marked(before, "declared", "found") == ["a-1", "b-2"]
    assert _marked(after, "copied") == ["a-1", "b-2"]
    assert after.blocks == before.blocks
    assert [span[:2] for span in after.spans] == [span[:2] for span in before.spans]


def test_a_value_is_projected_into_every_cell_it_crosses() -> None:
    parsed = parse_gate_notes(("- one\n- two",), declared=("one\n- two",))
    shown = {
        parsed.source(cell): [
            (start, end)
            for start, end, role in parsed.shown_spans(cell, parsed.source(cell))
            if role == "declared"
        ]
        for cell in parsed.cells()
    }
    assert shown == {"one": [(0, 3)], "-": [(0, 1)], "two": [(0, 3)]}


def test_shown_spans_account_for_filtered_characters() -> None:
    parsed = parse_gate_notes(("a\x07b\r\nrun `x`\r\n",), declared=("x",))
    (cell,) = parsed.cells()
    shown = Content(parsed.source(cell)).plain

    assert shown == "ab\nrun `x`"
    assert [
        shown[start:end]
        for start, end, role in parsed.shown_spans(cell, shown)
        if role == "declared"
    ] == ["x"]


_NOTE_TEXT = st.lists(
    st.sampled_from(
        [
            "- ",
            "1. ",
            "A: ",
            "b",
            "`",
            "**",
            "```",
            "~~~",
            " ",
            ":",
            "\n",
            "\r\n",
            "\t",
            "語",
        ]
    ),
    max_size=24,
).map("".join)


@given(st.lists(_NOTE_TEXT | st.text(max_size=20), max_size=6))
def test_cells_and_separators_rebuild_the_exact_notes(notes: list[str]) -> None:
    parsed = parse_gate_notes(notes)
    assert parsed.text == join_gate_notes(notes)

    rebuilt, position = "", 0
    for cell in parsed.cells():
        separator = parsed.text[position : cell.start]
        assert position <= cell.start <= cell.end
        # Whatever no cell shows is whitespace, so nothing visible is lost.
        assert not separator.strip()
        rebuilt += separator + parsed.source(cell)
        position = cell.end
    tail = parsed.text[position:]
    assert not tail.strip()
    assert rebuilt + tail == parsed.text
    assert all(0 <= start < end <= len(parsed.text) for start, end, _ in parsed.spans)
