"""Promoted task-type sections resolved onto the Agents bead summary."""

from __future__ import annotations

import pytest

from sase.ace.tui.models.agent_associated_plan import (
    BeadSummary,
    _AgentPlanEnrichment,
    _plan_free_bead_summary,
)
from sase.ace.tui.models.agent_session_preview_cache import _preview_from_enrichment
from tests.ace.tui._bead_section_fixtures import (
    BOB_ACCENT,
    INSTRUCTIONS,
    REDO_FEEDBACK,
    REDO_TASK_BODY,
    REDO_TITLE,
    WORKER_RULES,
    bob_issue,
    install_bob_task_type,
)


@pytest.fixture(autouse=True)
def _bob_task_type(monkeypatch: pytest.MonkeyPatch) -> None:
    install_bob_task_type(monkeypatch)


def _summary(**kwargs: object) -> BeadSummary:
    return _plan_free_bead_summary(bob_issue(**kwargs))  # type: ignore[arg-type]


def test_summary_carries_sections_in_declared_order_without_the_repeated_title() -> (
    None
):
    summary = _summary(instructions=INSTRUCTIONS)

    assert [
        (section.label, "\n".join(section.lines), section.accent_color)
        for section in summary.sections
    ] == [
        ("Bob Task", REDO_TASK_BODY, BOB_ACCENT),
        ("Feedback", REDO_FEEDBACK, BOB_ACCENT),
        ("Instructions", INSTRUCTIONS, BOB_ACCENT),
    ]


def test_shortened_title_keeps_the_full_first_line() -> None:
    summary = _summary(title=f"{REDO_TITLE[:20]}…")

    assert summary.sections[0].lines[0] == REDO_TITLE


def test_title_only_section_is_not_emptied() -> None:
    summary = _summary(fields={"bob_task": f"{REDO_TITLE}\n\n"})

    assert summary.sections[0].lines == (REDO_TITLE,)


def test_section_lines_keep_indentation_and_drop_blank_edges() -> None:
    summary = _summary(fields={"bob_task": f"{REDO_TITLE}\r\n\r\n  indented\r\n\r\n"})

    assert summary.sections[0].lines == ("  indented",)


def _headings(summary: BeadSummary) -> list[str] | None:
    section = summary.sections[0]
    if section.headings is None:
        return None
    return [section.lines[index] for index in section.headings]


def test_headings_keep_their_place_when_the_repeated_title_goes() -> None:
    expected = [
        "Requirements:",
        "Retired requirements:",
        "Notes:",
        "The Goal:",
        "what's next, once this lands?:",
    ]
    shown_whole = _summary(title="Another title")

    assert _headings(_summary()) == expected
    assert _headings(shown_whole) == expected
    assert shown_whole.sections[0].lines[0] == REDO_TITLE


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        (f"\n\n{REDO_TITLE}\n\n\nNotes:\n\n\nThe Goal:\n\n", ["Notes:", "The Goal:"]),
        (
            f"{REDO_TITLE}\n\nNotes:\n- a\rb\n- c\r\n\nThe Goal:",
            ["Notes:", "The Goal:"],
        ),
        (f"{REDO_TITLE}\nOnly prose.\nNotes:\n- One", []),
    ],
    ids=["blank-lines", "carriage-returns", "no-headings"],
)
def test_headings_are_found_in_untidy_text(value: str, expected: list[str]) -> None:
    assert _headings(_summary(fields={"bob_task": value})) == expected


def test_only_the_marked_field_knows_its_headings() -> None:
    summary = _summary(fields={"requested_changes": "Again.\n\nNotes:\n- One"})

    assert _headings(summary) is None


def test_blank_fields_and_unknown_types_have_no_sections() -> None:
    assert _summary(fields={"bob_task": " \n\t"}).sections == ()
    assert _summary(task_type="not_installed").sections == ()
    assert _summary(task_type="", fields={}).sections == ()


def test_broken_section_renderer_keeps_the_rest_of_the_bead(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def fail(*_args: object, **_kwargs: object) -> object:
        raise RuntimeError("bad plugin")

    monkeypatch.setattr(
        "sase.bead.section_presentation.render_task_type_sections",
        fail,
    )
    summary = _summary()

    assert summary.sections == ()
    assert summary.title == REDO_TITLE


def test_task_description_keeps_line_breaks() -> None:
    assert _summary(description=f"\n{WORKER_RULES}\r\n").description == WORKER_RULES
    assert _summary(description=" \n ").description is None


def test_session_preview_shows_only_the_request() -> None:
    preview = _preview_from_enrichment(
        _AgentPlanEnrichment("task", _summary(instructions=INSTRUCTIONS), None, ())
    )

    assert preview is not None
    assert preview.description == " ".join(REDO_TASK_BODY.split())


def test_session_preview_without_sections_keeps_a_one_line_description() -> None:
    preview = _preview_from_enrichment(
        _AgentPlanEnrichment("task", _summary(fields={}), None, ())
    )

    assert preview is not None
    assert preview.description == " ".join(WORKER_RULES.split())
