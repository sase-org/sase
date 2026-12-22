"""Plan-document bead page row and URL rendering tests."""

from __future__ import annotations

from pathlib import Path

from rich.cells import cell_len
from rich.console import Console

from sase.sdd.plan_display import (
    BEAD_PAGE_ROW_LABEL,
    COLOR_PLAN_PATH,
    COLOR_PLAN_PATH_BASENAME,
    bead_page_url_text,
    load_plan_display,
    render_plan_document,
    render_plan_lines,
)
from tests._plan_display_helpers import PROVENANCE_HEADER, plan_with_header


def test_render_plan_document_omits_page_row_by_default(tmp_path: Path) -> None:
    plan = tmp_path / "tale.md"
    plan.write_text(plan_with_header(PROVENANCE_HEADER), encoding="utf-8")
    loaded = load_plan_display(plan, display_path="plan:202607/tale.md")

    rendered = render_plan_document(loaded, width=76)

    assert rendered.lines == render_plan_lines(loaded, width=76)
    assert all(BEAD_PAGE_ROW_LABEL not in line.plain for line in rendered.lines)


def test_render_plan_document_places_page_after_bead_row(tmp_path: Path) -> None:
    plan = tmp_path / "tale.md"
    plan.write_text(plan_with_header(PROVENANCE_HEADER), encoding="utf-8")
    loaded = load_plan_display(plan, display_path="plan:202607/tale.md")
    page_url = (
        "https://github.com/sase-org/sase--beads/blob/main/pages/sase-ai/sase-ai.8.md"
    )

    lines = render_plan_document(
        loaded,
        width=48,
        bead_page_url=page_url,
    ).lines
    bead_index = next(
        index for index, line in enumerate(lines) if line.plain.startswith("   Bead: ")
    )
    page_line = lines[bead_index + 1]

    assert page_line.plain == BEAD_PAGE_ROW_LABEL + page_url
    assert page_line.plain.startswith("   Page: https://")
    assert sum(line.plain.count(page_url) for line in lines) == 1
    assert cell_len(page_line.plain) > 48
    assert all(cell_len(line.plain) <= 48 for line in lines if line is not page_line)


def test_render_plan_document_places_page_after_final_non_bead_provenance(
    tmp_path: Path,
) -> None:
    plan = tmp_path / "tale.md"
    plan.write_text(
        plan_with_header(
            "- **PROMPT:** [202607/prompts/tale.md](prompts/tale.md)\n"
            "- **AGENTS:**\n"
            "  - user.host.sase-1a.1\n"
        ),
        encoding="utf-8",
    )
    loaded = load_plan_display(plan, display_path="plan:202607/tale.md")
    page_url = "https://example.invalid/pages/sase-ai/README.md"

    lines = render_plan_document(
        loaded,
        width=76,
        bead_page_url=page_url,
    ).lines

    assert lines[-2].plain.startswith(" Agents: ")
    assert lines[-1].plain == BEAD_PAGE_ROW_LABEL + page_url


def test_bead_page_line_reflows_without_inserting_url_whitespace(
    tmp_path: Path,
) -> None:
    plan = tmp_path / "tale.md"
    plan.write_text(plan_with_header(PROVENANCE_HEADER), encoding="utf-8")
    loaded = load_plan_display(plan, display_path="plan:202607/tale.md")
    page_url = (
        "https://github.com/sase-org/sase--beads/blob/main/pages/sase-ar/README.md"
    )
    page_line = next(
        line
        for line in render_plan_document(
            loaded,
            width=48,
            bead_page_url=page_url,
        ).lines
        if page_url in line.plain
    )

    for width in (96, 82, 81, 52):
        console = Console(
            width=width,
            color_system=None,
            force_terminal=False,
            force_interactive=False,
            highlight=False,
            markup=False,
            emoji=False,
        )
        fragments = [
            line.plain
            for line in page_line.wrap(
                console,
                width,
                overflow="fold",
                no_wrap=False,
            )
        ]

        if width >= 82:
            assert len(fragments) == 1
        else:
            assert fragments[0] == BEAD_PAGE_ROW_LABEL
            assert all(
                fragment and not fragment[0].isspace() for fragment in fragments[1:]
            )
        assert "".join(fragments).removeprefix(BEAD_PAGE_ROW_LABEL) == page_url


def test_bead_page_url_text_handles_url_shapes() -> None:
    trailing = "https://example.invalid/pages/sase-ai/"
    bare = "README.md"
    multibyte = "https://example.invalid/pages/sase-ai/界.md"

    trailing_text = bead_page_url_text(trailing)
    bare_text = bead_page_url_text(bare)
    multibyte_text = bead_page_url_text(multibyte)

    assert trailing_text.plain == trailing
    assert len(trailing_text.spans) == 1
    assert (
        trailing_text.spans[0].start,
        trailing_text.spans[0].end,
        str(trailing_text.spans[0].style),
    ) == (0, len(trailing), COLOR_PLAN_PATH)

    assert bare_text.plain == bare
    assert str(bare_text.spans[0].style) == COLOR_PLAN_PATH_BASENAME

    assert multibyte_text.plain == multibyte
    assert [str(span.style) for span in multibyte_text.spans] == [
        COLOR_PLAN_PATH,
        COLOR_PLAN_PATH_BASENAME,
    ]
    assert all(
        text.overflow is None and text.no_wrap is None
        for text in (trailing_text, bare_text, multibyte_text)
    )
