"""The change lines the read, the reminder and the refusals share."""

from __future__ import annotations

import pytest

from sase.bead.changes.render import (
    render_change_lines,
    render_change_notice,
    render_short_change_notice,
)
from sase.core.bead_changes_facade import BeadChange


def _change(kind: str, *fields: str, **overrides: str) -> BeadChange:
    values = {
        "event_id": "e1",
        "origin": "human",
        "actor": "owner@example.com",
        "timestamp": "2026-08-01T10:12:00",
        **overrides,
    }
    return BeadChange(kind=kind, fields=fields, **values)  # type: ignore[arg-type]


def test_lines_are_aligned_and_date_only_older_days() -> None:
    lines = render_change_lines(
        [
            _change("note_added"),
            _change("fields_edited", "description", timestamp="2026-07-31T09:00:00"),
        ]
    )

    assert lines == [
        "  + note from the user   10:12",
        "  ~ description edited   2026-07-31 09:00",
    ]


@pytest.mark.parametrize(
    ("change", "text"),
    [
        (_change("note_edited"), "~ note edited"),
        (_change("note_removed"), "- note removed"),
        (
            _change("fields_edited", "title", "task_type_fields"),
            "~ title, task type fields edited",
        ),
        (_change("closed"), "✓ closed by the user"),
        (_change("canceled"), "✗ canceled by the user"),
        (_change("reopened", "design"), "○ reopened by the user, design edited"),
        (_change("note_added", origin="bridge", actor="bob"), "+ note from the user"),
        (
            _change("note_added", origin="agent", actor="reviewer"),
            "+ note from reviewer",
        ),
        (
            _change("note_edited", origin="agent", actor="reviewer"),
            "~ note edited by reviewer",
        ),
        (_change("closed", origin="agent", actor=""), "✓ closed by another agent"),
        (_change("moved_away"), "~ moved away"),
    ],
)
def test_each_kind_says_what_happened_and_who_did_it(
    change: BeadChange, text: str
) -> None:
    assert render_change_lines([change], indent="") == [f"{text}   10:12"]


def test_a_stored_name_cannot_restyle_the_terminal() -> None:
    change = _change("note_added", origin="agent", actor="\x1b[31mred\x1b[0m\n")

    assert render_change_lines([change], indent="") == [
        "+ note from [31mred[0m   10:12"
    ]


def test_an_unreadable_time_is_left_out() -> None:
    assert render_change_lines([_change("note_added", timestamp="soon")]) == [
        "  + note from the user"
    ]


def test_the_notice_lists_the_changes_and_how_to_read_them() -> None:
    changes = [_change("note_added"), _change("fields_edited", "description")]

    assert render_change_notice("demo-1", changes) == [
        "◈ BEAD CHANGED · demo-1 · 2 unread changes",
        "  + note from the user   10:12",
        "  ~ description edited   10:12",
        "  Read them before you continue:",
        '    sase bead read demo-1 -r "Review bead changes"',
    ]
    assert render_short_change_notice("demo-1", changes) == (
        "◈ BEAD CHANGED · demo-1 · 2 unread changes · "
        'sase bead read demo-1 -r "Review bead changes"'
    )


def test_the_notice_for_one_change_is_singular() -> None:
    lines = render_change_notice("demo-1", [_change("note_added")])

    assert lines[0] == "◈ BEAD CHANGED · demo-1 · 1 unread change"
    assert lines[2] == "  Read it before you continue:"


@pytest.mark.parametrize(
    ("kinds", "heading"),
    [
        (("canceled",), "◈ BEAD CANCELED · "),
        (("note_added", "canceled", "note_added"), "◈ BEAD CANCELED · "),
        (("canceled", "reopened"), "◈ BEAD CHANGED · "),
        (("closed",), "◈ BEAD CHANGED · "),
    ],
)
def test_the_heading_says_whether_the_bead_is_canceled(
    kinds: tuple[str, ...], heading: str
) -> None:
    changes = [_change(kind) for kind in kinds]

    assert render_change_notice("demo-1", changes)[0].startswith(heading)
    assert render_short_change_notice("demo-1", changes).startswith(heading)
