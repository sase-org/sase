"""Width-aware layout rules for one SASE variable."""

from __future__ import annotations

from copy import deepcopy

import pytest
from rich.cells import cell_len
from rich.console import Console
from rich.text import Text

from sase.ace.tui.widgets.prompt_panel._agent_context_common import format_role_column
from sase.ace.tui.widgets.prompt_panel._output_variable_layout import (
    VariableBlock,
    build_variable_block,
)
from sase.core.output_variable_values import VarValue

_LONG_PROSE = (
    "Corrected the evidence to describe the installed Bob dry runs and editor "
    "checks, since no build, test or committed capture verified the checkout."
)
_LONG_PATH = "research:202612/" + "athena_root_disk_" * 6 + "forecast.md"
_ROLE_LABEL = Text(format_role_column("coder"), style="italic #AF87FF")


def _render(block: VariableBlock, width: int) -> list[str]:
    console = Console(width=width, color_system=None)
    text = "".join(segment.text for segment in console.render(block))
    assert text.endswith("\n")
    return text[:-1].split("\n")


def _rows(value: VarValue, width: int = 110, *, name: str = "notes") -> list[str]:
    return [
        row.rstrip() for row in _render(build_variable_block(value, name=name), width)
    ]


def _style_at(text: Text, needle: str) -> list[str]:
    position = text.plain.index(needle)
    return [str(span.style) for span in text.spans if span.start <= position < span.end]


def test_prose_stops_at_eighty_cells_and_literals_use_the_whole_panel() -> None:
    prose = _rows(_LONG_PROSE, 160)
    literal = _rows(_LONG_PATH, 160)

    assert prose == [
        "notes:",
        "  Corrected the evidence to describe the installed Bob dry runs and editor",
        "  checks, since no build, test or committed capture verified the checkout.",
    ]
    assert literal == [f"notes: {_LONG_PATH}"]
    assert cell_len(literal[0]) > 80


def test_prose_limit_counts_indentation_and_the_role_column() -> None:
    value: VarValue = {"deep": [{"note": "word " * 60 + "end"}]}
    block = build_variable_block(value, name="cfg", label=_ROLE_LABEL)

    widths = [cell_len(row.rstrip()) for row in _render(block, 200)]

    assert max(widths) in range(76, 81)


def test_literal_folds_by_cells_rather_than_at_punctuation_or_spaces() -> None:
    rows = _rows("a" * 25 + "-" + "b" * 30, 30)

    assert rows == ["notes:", "  " + "a" * 25 + "-" + "bb", "  " + "b" * 28]


def test_literal_that_fits_the_panel_moves_left_instead_of_folding() -> None:
    path = "/workspace/sase/plans/family.md"
    block = build_variable_block(path, name="plan_path", label=_ROLE_LABEL)

    assert _render(block, 40) == ["coder  plan_path:", " " * 9 + path]
    assert _render(block, 35) == ["coder  plan_path:", "  " + path]
    assert _render(block, 31) == ["coder  plan_path:", path]
    assert _render(block, 30)[1:] == ["      " + path[:24], "      " + path[24:]]


def test_value_sits_beside_its_key_only_when_it_fits() -> None:
    assert _rows("x" * 13, 20) == ["notes: " + "x" * 13]
    assert _rows("x" * 14, 20)[0] == "notes:"
    fits = "word " * 14 + "end"
    assert cell_len(f"notes: {fits}") == 80
    assert _rows(fits, 120) == [f"notes: {fits}"]
    assert _rows(fits + "s", 120)[0] == "notes:"


def test_list_text_continues_under_its_own_first_character() -> None:
    rows = _rows([_LONG_PROSE, "Clarified no-op edits."])

    assert rows == [
        "notes · 2 items",
        "  • Corrected the evidence to describe the installed Bob dry runs and editor",
        "    checks, since no build, test or committed capture verified the checkout.",
        "  • Clarified no-op edits.",
    ]


def test_multi_line_text_goes_beneath_its_key_and_keeps_blank_lines() -> None:
    assert _rows("one line\n\nlast line\n") == [
        "notes:",
        "  one line",
        "",
        "  last line",
        "",
    ]
    assert _rows([{"body": "a b\nc"}, "d e\nf"]) == [
        "notes · 2 items",
        "  • body:",
        "      a b",
        "      c",
        "  • d e",
        "    f",
    ]


def test_multi_line_list_markers_hang_and_fenced_code_is_literal() -> None:
    item = "1. " + "word " * 18 + "end"
    code = "$ run " + "--flag value " * 8 + "last"
    value = f"Steps to take:\n{item}\n```\n{code}\n```"
    block = build_variable_block(value, name="notes")

    rows = [row.rstrip() for row in _render(block, 90)]

    assert rows[2].startswith("  1. word")
    assert rows[3].startswith("     word")
    assert cell_len(rows[2]) <= 80
    fence = rows.index("  ```")
    # Cut at the panel edge, not at the last space that fits.
    assert rows[fence + 1] == "  " + code[:88]
    assert rows[fence + 2] == "  " + code[88:]
    assert _style_at(block.logical_text, "$ run") == ["#5FD75F"]


def test_containers_show_counts_and_nest_two_cells_past_their_text() -> None:
    value: VarValue = {
        "empty_list": [],
        "empty_map": {},
        "matrix": [[1, 2], [3]],
        "targets": [{"file": "a.py", "tags": ["x"]}],
    }

    assert _rows(value, name="cfg") == [
        "cfg:",
        "  empty_list: []",
        "  empty_map: {}",
        "  matrix · 2 items",
        "    • 2 items",
        "        • 1",
        "        • 2",
        "    • 1 item",
        "        • 3",
        "  targets · 1 item",
        "    • file: a.py",
        "      tags · 1 item",
        "        • x",
    ]


def test_block_without_a_name_starts_at_its_items() -> None:
    assert _render(build_variable_block(["a", {"b": 1}]), 40) == ["• a", "• b: 1"]


@pytest.mark.parametrize(
    "value",
    [
        "`--clip` now changes kind",
        '"quoted" words first',
        "- dash first item",
        "[ ] box then text",
        " leading space kept",
    ],
)
def test_prose_is_shown_as_written(value: str) -> None:
    assert _rows(value) == [f"notes: {value}"]


@pytest.mark.parametrize(
    ("value", "shown"),
    [
        ("true", '"true"'),
        (True, "true"),
        ("42", '"42"'),
        (42, "42"),
        ("", '""'),
        (None, "null"),
        ("null", '"null"'),
        ("-x", '"-x"'),
        ("  ", '"  "'),
        ("ok", "ok"),
    ],
)
def test_literals_keep_their_quoting(value: VarValue, shown: str) -> None:
    assert _rows(value) == [f"notes: {shown}"]


def test_unquoted_literals_and_display_names_are_left_alone() -> None:
    block = build_variable_block("True", name="Result #1", quote_literals=False)

    assert _render(block, 40) == ["Result #1: True"]


def test_narrow_panel_gives_up_indentation_before_text_and_keeps_markers() -> None:
    value: VarValue = {"a": {"b": {"c": [_LONG_PROSE]}}}
    block = build_variable_block(value, name="cfg", label=_ROLE_LABEL)

    wide, middle, narrow = (_render(block, width) for width in (60, 32, 14))

    assert wide[0] == middle[0] == "coder  cfg:"
    assert wide[4] == " " * 15 + "• Corrected the evidence to describe the "
    # 32 cells leave 24 for text, so every deeper level stops at column 8.
    assert middle[1:4] == ["        a:", "        b:", "        c · 1 item"]
    assert middle[4].startswith("      • Corrected the evidence")
    assert narrow[0] == "coder  cfg:"
    assert narrow[1:4] == ["a:", "b:", "c · 1 item"]
    assert narrow[4].startswith("• Corrected")
    assert narrow[5].startswith("  the")


def test_tabs_become_spaces_before_measuring() -> None:
    rows = _render(build_variable_block("a b\n\tindented text", name="notes"), 40)

    assert rows == ["notes:", "  a b", "      indented text"]


def test_styles_separate_names_keys_prose_literals_and_code() -> None:
    value: VarValue = {
        "items": ["run `just check` first", "src/a.py"],
        "count": 3,
        "flag": True,
    }
    text = build_variable_block(value, name="cfg").logical_text

    assert _style_at(text, "cfg") == ["bold #87D7FF"]
    assert _style_at(text, "items") == ["#87D7FF"]
    assert _style_at(text, "· 2 items") == ["dim"]
    assert _style_at(text, "• run") == ["#5FAFD7"]
    assert _style_at(text, "run") == ["#D7D7AF"]
    assert _style_at(text, "`just") == ["#D7D7AF", "#87D7D7", "dim"]
    assert _style_at(text, "just check") == ["#D7D7AF", "#87D7D7"]
    assert _style_at(text, "src/a.py") == ["#5FD75F"]
    assert _style_at(text, "3") == ["#FFAF5F"]
    assert _style_at(text, "true") == ["italic #AFAFAF"]


_EVERYTHING: VarValue = {
    "k" * 300: "short",
    "a key with spaces and a\ttab": "x" * 500,
    "wide": "漢字かな " * 30 + "終わり",
    "wide_literal": "漢" * 90,
    "deep": [[[["leaf value here", {"n": [1.5, None, "false"]}]]]],
    "notes": [_LONG_PROSE, "`code` " * 30 + "end", _LONG_PATH],
    "text": f"Intro:\n\n1. {_LONG_PROSE}\n\t- nested {_LONG_PROSE}\n"
    f"```sh\nrun  --with   spaces {'y' * 120}\n```\n",
}


@pytest.mark.parametrize("label", [None, _ROLE_LABEL])
def test_no_text_is_lost_and_no_row_is_too_wide(label: Text | None) -> None:
    block = build_variable_block(_EVERYTHING, name="v" * 90, label=label)
    expected = "".join(block.logical_text.plain.split())

    for width in range(12, 201):
        rows = _render(block, width)
        assert "".join("".join(rows).split()) == expected, width
        assert max(cell_len(row) for row in rows) <= width, width


def test_tiny_panels_still_show_every_character() -> None:
    block = build_variable_block(
        {"key": ["some words", 12]}, name="cfg", label=_ROLE_LABEL
    )
    expected = "".join(block.logical_text.plain.split())

    for width in range(1, 12):
        rows = _render(block, width)
        assert "".join("".join(rows).split()) == expected, width
        assert max(cell_len(row) for row in rows) <= width, width


def test_building_and_rendering_leave_the_value_untouched() -> None:
    value = deepcopy(_EVERYTHING)
    block = build_variable_block(value, name="cfg", label=_ROLE_LABEL)
    first = _render(block, 70)

    _render(block, 30)

    assert value == _EVERYTHING
    assert _render(block, 70) == first
