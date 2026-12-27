"""Agents-tab BEAD lane tests for promoted task-type sections."""

from __future__ import annotations

from dataclasses import replace

import pytest
from rich.cells import cell_len

from sase.ace.tui.models.agent_associated_plan import (
    BeadSectionSummary,
    BeadSummary,
    _plan_free_bead_summary,
)
from sase.ace.tui.models.fold_state import FoldLevel
from sase.ace.tui.widgets.prompt_panel._agent_bead_section import (
    BEAD_FIELD_LABEL_WIDTH,
    BEAD_SECTION_MAX_WIDTH,
    bead_summary_has_foldable_rows,
)
from sase.ace.tui.widgets.prompt_panel._agent_context_common import COLOR_TRUNCATION
from sase.ace.tui.widgets.prompt_panel._agent_display_header import AgentHeader
from tests.ace.tui._bead_section_fixtures import (
    BOB_ACCENT,
    REDO_FEEDBACK,
    REDO_TASK_BODY,
    WORKER_RULES,
    bob_issue,
    install_bob_task_type,
)
from tests.ace.tui.widgets._agent_display_bead_section_helpers import (
    bead_field_lines,
    bead_header,
    pin_bead_created_clock,  # noqa: F401 (registers the autouse fixture)
    render_bead_header,
)
from tests.ace.tui.widgets._agent_display_metadata_helpers import assert_span_covers


@pytest.fixture(autouse=True)
def _bob_task_type(monkeypatch: pytest.MonkeyPatch) -> None:
    install_bob_task_type(monkeypatch)


def _redo_summary() -> BeadSummary:
    return _plan_free_bead_summary(bob_issue())


def _sections(*sections: tuple[str, str]) -> BeadSummary:
    return replace(
        _redo_summary(),
        sections=tuple(
            BeadSectionSummary(label, tuple(text.split("\n")), BOB_ACCENT)
            for label, text in sections
        ),
    )


def _full(summary: BeadSummary) -> AgentHeader:
    return bead_header(summary, lane_fold_level=FoldLevel.EXPANDED)


def _styles_at(header: AgentHeader, needle: str) -> set[str]:
    start = header.plain.index(needle)
    return {
        str(span.style)
        for span in header.spans
        if span.start <= start and span.end >= start + len(needle)
    }


def test_sections_lead_the_lane_and_description_folds_at_rest() -> None:
    plain = bead_header(_redo_summary()).plain

    labels = ("Task Title:", "Bob Task:", "Feedback:", "Description:", "Size:")
    assert [plain.index(label) for label in labels] == sorted(
        plain.index(label) for label in labels
    )
    assert "Description: ▸ 4 lines (zz to show)\n" in plain
    assert "Never edit vault files" not in plain


def test_resting_section_shows_twelve_authored_lines_then_the_remainder() -> None:
    lines = REDO_TASK_BODY.split("\n")
    plain = bead_header(_redo_summary()).plain

    assert "\n".join(lines[:12]) in plain
    assert lines[14] not in plain
    assert f"+{len(lines) - 12} more lines (zz to show)\n" in plain


@pytest.mark.parametrize(
    ("count", "more"),
    [(12, None), (13, "+1 more line (zz to show)")],
)
def test_section_digest_boundary(count: int, more: str | None) -> None:
    summary = replace(
        _sections(("Bob Task", "\n".join(f"line {n}" for n in range(count)))),
        description=None,
    )
    plain = bead_header(summary).plain

    assert ("more line" in plain) is (more is not None)
    if more is not None:
        assert more in plain
    assert bead_summary_has_foldable_rows(summary) is (more is not None)


def test_expanded_lane_text_is_lossless_and_has_no_rail() -> None:
    plain = _full(_redo_summary()).plain

    assert REDO_TASK_BODY in plain
    assert REDO_FEEDBACK in plain
    assert WORKER_RULES in plain
    assert "zz to show" not in plain
    assert "│" not in plain


def test_rail_is_continuous_across_wrapped_and_blank_lines() -> None:
    header = _full(_redo_summary())

    for width in (120, 80, 44, 28):
        rows = bead_field_lines(header, "Bob Task", width=width)
        assert all(cell_len(row) <= min(width, BEAD_SECTION_MAX_WIDTH) for row in rows)
        assert {row[BEAD_FIELD_LABEL_WIDTH:][:1] for row in rows} == {"│"}
        assert "…" not in "".join(rows)
        shown = "".join(row[BEAD_FIELD_LABEL_WIDTH + 1 :] for row in rows)
        assert "".join(shown.split()) == "".join(REDO_TASK_BODY.split())


def test_wrapped_requirements_align_under_their_own_text() -> None:
    rows = bead_field_lines(_full(_redo_summary()), "Bob Task", width=80)
    values = [row[BEAD_FIELD_LABEL_WIDTH + 2 :].rstrip() for row in rows]
    index = next(i for i, value in enumerate(values) if value.startswith("  1.2."))

    assert values[index + 1].startswith(" " * len("  1.2. [ ] "))
    assert values[index + 1].strip()


def test_section_tint_is_quiet_and_keeps_task_text_at_full_contrast() -> None:
    header = _full(_redo_summary())

    assert_span_covers(header, "bob.md#^no-clean-chore-type-expand", BOB_ACCENT)
    assert_span_covers(header, "Task:", "dim")
    assert_span_covers(header, "Priority:", "dim")
    assert_span_covers(header, "Requirements:", "bold")
    assert_span_covers(header, "Retired requirements:", "bold dim")
    assert_span_covers(header, "3. [-] Keep a compatibility alias", "dim")
    assert _styles_at(header, "1. [ ] Delete the expansion rule") == set()
    assert _styles_at(header, "the rule was added by accident") == set()
    assert _styles_at(header, "The alias is still there.") == set()
    # The type says where these are; neither has to look like a heading.
    assert_span_covers(header, "The Goal:", "bold")
    assert _styles_at(header, "what's next, once this lands?:") == {"bold"}
    assert _styles_at(header, "- Every commit title stays exactly") == set()
    # Prose past the opening block and code are never mistaken for structure.
    assert _styles_at(header, "Note:") == set()
    assert _styles_at(header, "Requirements:\nlead_types") == set()


def _headed(text: str) -> AgentHeader:
    return _full(_plan_free_bead_summary(bob_issue(fields={"bob_task": text})))


def test_headed_section_styles_only_its_real_headings() -> None:
    header = _headed("Title\nRequirements:\n- One\n\n Indented:\n\nReal one:\n- Two")

    assert _styles_at(header, "Requirements:") == set()
    assert _styles_at(header, " Indented:") == set()
    assert _styles_at(header, "Real one:") == {"bold"}


def test_headed_section_without_headings_ignores_lines_that_look_like_one() -> None:
    header = _headed("Title\nRequirements:\n- One")

    assert _styles_at(header, "Requirements:") == set()


def test_only_the_built_in_retired_section_is_dim() -> None:
    header = _headed(
        "Title\n\nRetired requirements:\n1. [-] Old\n\nRetired ideas:\n- Kept"
    )

    assert _styles_at(header, "Retired requirements:") == {"bold dim"}
    assert _styles_at(header, "1. [-] Old") == {"dim"}
    assert _styles_at(header, "Retired ideas:") == {"bold"}
    assert _styles_at(header, "- Kept") == set()


def test_a_heading_ends_code_that_was_never_closed() -> None:
    summary = _plan_free_bead_summary(
        bob_issue(
            fields={
                "bob_task": f"Title\n\nNotes:\n```\n- a\n\nThe Goal:\n- {'b ' * 60}"
            }
        )
    )
    header = _full(summary)

    assert _styles_at(header, "The Goal:") == {"bold"}
    rows = bead_field_lines(header, "Bob Task", width=80)
    values = [row[BEAD_FIELD_LABEL_WIDTH + 2 :].rstrip() for row in rows]
    # Code never takes a hanging indent, so this one shows the line is prose again.
    assert values[-1].startswith("  b")


def test_folded_lane_keeps_the_headings_it_still_shows() -> None:
    header = bead_header(_redo_summary())

    assert "The Goal:" not in header.plain
    assert_span_covers(header, "Requirements:", "bold")


@pytest.mark.parametrize(
    "heading",
    [
        "Requirements:",
        "From dev:",
        "From sase_bob:",
        "From bob-cli:",
        "From SASE:",
        "From v1.2 notes:",
    ],
)
def test_section_headings_may_name_a_note(heading: str) -> None:
    header = _full(_sections(("Instructions", f"{heading}\n- Check the tests.")))

    assert _styles_at(header, heading) == {"bold"}
    assert _styles_at(header, "- Check the tests.") == set()


@pytest.mark.parametrize(
    "line",
    [
        "From sase_bob: explore it first.",
        "From sase_bob",
        "Explore the sase, bob-cli, and sase-bob repos before this:",
        "Read bob-cli, then sase_bob:",
        "Done. Next up:",
        "Run `just check`:",
        "- From sase_bob:",
        "from sase_bob:",
    ],
)
def test_prose_that_resembles_a_heading_stays_unstyled(line: str) -> None:
    # The blank line ends the opening block, where `Key: value` is metadata.
    header = _full(_sections(("Instructions", f"Read this first.\n\n{line}")))

    assert _styles_at(header, line) == set()


def test_more_lines_row_sits_outside_the_rail() -> None:
    header = bead_header(_redo_summary())
    rows = bead_field_lines(header, "Bob Task", width=80)

    assert_span_covers(header, "+12 more lines (zz to show)", COLOR_TRUNCATION)
    assert rows[-1].strip() == "+12 more lines (zz to show)"


def test_empty_description_row_is_omitted_only_with_sections() -> None:
    summary = replace(_redo_summary(), description=None)

    assert "Description:" not in _full(summary).plain
    assert "Description: unavailable" in _full(replace(summary, sections=())).plain


def test_multiline_description_without_sections_never_folds() -> None:
    summary = replace(_redo_summary(), sections=())

    assert WORKER_RULES in bead_header(summary).plain
    assert not bead_summary_has_foldable_rows(summary)


def test_folded_description_alone_makes_the_lane_foldable() -> None:
    summary = _sections(("Bob Task", "One line."))

    assert bead_summary_has_foldable_rows(summary)
    assert not bead_summary_has_foldable_rows(replace(summary, description="One rule."))


def test_longer_plugin_label_widens_the_label_column() -> None:
    label = "Incident Timeline"
    header = _full(_sections((label, "Paged at noon.")))

    rows = render_bead_header(header, width=80)
    assert any(row.startswith(f"  {label}: │ Paged at noon.") for row in rows)
    fields = ("Task Title:", "Description:", "Size:", "Created:")
    aligned = [row for row in rows if row.lstrip().startswith(fields)]
    assert len(aligned) == len(fields)
    assert {row.index(": ") for row in aligned} == {len(f"  {label}")}


def test_oversized_plugin_label_folds_instead_of_cropping() -> None:
    label = "An unusually long plugin section label"
    rows = render_bead_header(_full(_sections((label, "Value."))), width=44)

    assert all(cell_len(row) <= 44 for row in rows)
    start = next(index for index, row in enumerate(rows) if "│ Value." in row)
    shown = " ".join(row.split("│")[0].strip() for row in rows[start : start + 2])
    assert shown == f"{label}:"


def test_section_rendering_never_resolves_the_plugin(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    summary = _redo_summary()

    def fail(*_args: object, **_kwargs: object) -> object:
        raise AssertionError("sections must be resolved before rendering")

    monkeypatch.setattr("sase.task_types.body.get_task_type_registry", fail)
    monkeypatch.setattr("sase.task_types.body.require_rust_binding", fail)

    assert "Bob Task:" in "\n".join(render_bead_header(bead_header(summary), width=80))
