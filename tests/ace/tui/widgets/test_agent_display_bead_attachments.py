"""The BEAD lane's Attachments row and the ``v`` markers beside file names."""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path

import pytest
from rich.text import Text

from sase.ace.tui.models.agent_associated_plan import (
    BeadSummary,
    _plan_free_bead_summary,
)
from sase.ace.tui.models.fold_state import FoldLevel
from sase.ace.tui.widgets.prompt_panel._agent_bead_attachments import (
    mark_attachment_names,
)
from sase.ace.tui.widgets.prompt_panel._agent_bead_section import (
    BEAD_FIELD_LABEL_WIDTH,
    bead_summary_has_foldable_rows,
)
from sase.ace.tui.widgets.prompt_panel._agent_display_header import (
    AgentHeader,
    build_header_text,
)
from sase.ace.tui.widgets.prompt_panel._agent_display_state import (
    DetailHeaderSummary,
    HeaderHintState,
)
from sase.bead.model import TaskPlusOneEvidence
from tests._bead_attachment_fixtures import attachment
from tests.ace.tui._bead_section_fixtures import bob_issue, install_bob_task_type
from tests.ace.tui.widgets._agent_display_bead_section_helpers import (
    bead_field_lines,
    bead_header,
    bead_summary,
    pin_bead_created_clock,  # noqa: F401 (registers the autouse fixture)
)
from tests.ace.tui.widgets._agent_display_helpers import make_agent
from tests.ace.tui.widgets._agent_display_metadata_helpers import assert_span_covers


@pytest.fixture(autouse=True)
def _bob_task_type(monkeypatch: pytest.MonkeyPatch) -> None:
    install_bob_task_type(monkeypatch)


def _task(
    *names: str, text: str = "Title\nNotes:\n- None", **changes: object
) -> BeadSummary:
    summary = _plan_free_bead_summary(bob_issue(fields={"bob_task": text}))
    files = tuple(attachment(name) for name in names)
    return replace(summary, attachments=files, **changes)  # type: ignore[arg-type]


def _with_hints(
    summary: BeadSummary, level: FoldLevel | None = None
) -> tuple[AgentHeader, dict[int, str]]:
    state = HeaderHintState(
        hint_counter=1, hint_mappings={}, workspace_dir=None, tool_call_reports={}
    )
    header, _ = build_header_text(
        make_agent(agent_name="worker", phase_bead_id=summary.id),
        summary=DetailHeaderSummary(phase_bead=summary),
        hint_state=state,
        lane_fold_level=level,
    )
    return header, state.hint_mappings


def _labels(header: AgentHeader) -> list[str]:
    return [
        label.removesuffix(":")
        for line in header.plain.splitlines()
        if (label := line[:BEAD_FIELD_LABEL_WIDTH].strip()).endswith(":")
    ]


@pytest.mark.parametrize(
    ("summary", "following"),
    [
        (_task, "Size"),
        (lambda *names: _task(*names, task_type="flag"), "Created"),
        (
            lambda *names: replace(
                bead_summary(), attachments=tuple(map(attachment, names))
            ),
            "Size",
        ),
    ],
    ids=["task", "flag", "phase"],
)
def test_attachments_follow_notes(summary, following: str) -> None:
    labels = _labels(bead_header(replace(summary("a.txt"), notes="One note.")))

    index = labels.index("Attachments")
    assert labels[index - 1] == "Notes"
    assert labels[index + 1] == following
    assert "Attachments" not in _labels(bead_header(summary()))


def test_rows_show_audience_dimensions_and_size_without_markers() -> None:
    files = (
        attachment("shot.png", b"x" * 2048, image=(20, 10), visibility="public"),
        attachment("trace.zip", b"x" * 10),
    )
    header = bead_header(replace(_task(), attachments=files))

    rows = bead_field_lines(header, "Attachments", width=80)
    assert [row[BEAD_FIELD_LABEL_WIDTH:].rstrip() for row in rows] == [
        "🌐 shot.png · 20×10 · 2 KiB",
        "🔒 trace.zip · 10 bytes",
    ]


def test_resting_list_folds_after_five() -> None:
    names = [f"f{n}.txt" for n in range(1, 8)]

    resting = bead_header(_task(*names)).plain
    expanded = bead_header(_task(*names), lane_fold_level=FoldLevel.EXPANDED).plain

    assert "f5.txt" in resting and "f6.txt" not in resting
    assert "+2 more attachments (zz to show)" in resting
    assert "f7.txt" in expanded and "more attachment" not in expanded
    plain = replace(_task(*names[:5]), description=None)
    assert not bead_summary_has_foldable_rows(plain)
    assert bead_summary_has_foldable_rows(
        replace(plain, attachments=(*plain.attachments, attachment("f6.txt")))
    )


def test_one_number_per_file_in_order_of_first_mention() -> None:
    summary = _task(
        "a.txt", "b.png", text="Title\nNotes:\n- b.png\n- see @attachment:b.png."
    )
    header, mappings = _with_hints(summary)

    assert "- [1] b.png\n- see [1] @attachment:b.png." in header.plain
    assert "[2] 🔒 a.txt" in header.plain
    assert "[1] 🔒 b.png" in header.plain
    assert mappings == {
        1: f"attachment:{summary.id}/b.png",
        2: f"attachment:{summary.id}/a.txt",
    }
    assert_span_covers(header, "[1] ", "bold #FFFF00")


def test_a_folded_file_is_numbered_only_where_its_name_shows() -> None:
    names = [f"f{n}.txt" for n in range(1, 8)]
    summary = _task(*names, text="Title\nNotes:\n- f6.txt")

    resting, mappings = _with_hints(summary)
    _expanded, all_mappings = _with_hints(summary, FoldLevel.EXPANDED)

    assert "- [1] f6.txt" in resting.plain
    assert [target.rpartition("/")[2] for target in mappings.values()] == [
        "f6.txt",
        *names[:5],
    ]
    assert len(all_mappings) == 7


def test_every_prose_field_is_marked_and_digests_are_not() -> None:
    evidence = TaskPlusOneEvidence(
        timestamp="2026-08-01T15:00:00Z", reporter="peer", note="Saw lines too."
    )
    summary = _task(
        "lines",
        description="One: lines\nTwo",
        notes="Three: lines\nFour",
        plus_one_evidence=(evidence,),
    )

    folded, _ = _with_hints(summary)
    expanded, _ = _with_hints(summary, FoldLevel.EXPANDED)

    assert folded.plain.count("2 lines (zz to show)") == 3
    assert folded.plain.count("[1] ") == 1
    for shown in ("One: [1] lines", "Three: [1] lines", "Saw [1] lines too."):
        assert shown in expanded.plain


def test_the_epic_plan_is_numbered_after_the_attachments() -> None:
    summary = replace(bead_summary(), attachments=(attachment("a.txt"),))

    header, mappings = _with_hints(summary)

    assert mappings == {
        1: f"attachment:{summary.id}/a.txt",
        2: summary.actual_plan_path,
    }
    assert "Epic Plan: [2] " in header.plain


def test_a_name_no_ref_can_carry_is_listed_without_a_number() -> None:
    header, mappings = _with_hints(_task("two words.txt"))

    assert "Attachments: 🔒 two words.txt" in header.plain
    assert mappings == {}


@pytest.mark.parametrize(
    "text",
    [
        "/tmp/image-1.png",
        "./image-1.png",
        "my-image-1.png",
        "image-1.png.bak",
        "image-1.png/inner",
        "image-1.pngx",
    ],
)
def test_part_of_a_longer_name_or_path_is_not_marked(text: str) -> None:
    assert mark_attachment_names(Text(text), {"image-1.png": 1}).plain == text


@pytest.mark.parametrize(
    ("text", "marked"),
    [
        ("see image-1.png.", "see [1] image-1.png."),
        ("(image-1.png)", "([1] image-1.png)"),
        ("`image-1.png`, then", "`[1] image-1.png`, then"),
        ("big-image-1.png image-1.png", "[2] big-image-1.png [1] image-1.png"),
        ("@attachment:image-1.png!", "[1] @attachment:image-1.png!"),
    ],
)
def test_whole_names_are_marked(text: str, marked: str) -> None:
    hints = {"image-1.png": 1, "big-image-1.png": 2}

    assert mark_attachment_names(Text(text), hints).plain == marked


def test_marking_keeps_the_texts_own_styles() -> None:
    text = Text("see ", style="dim").append("a.txt", style="bold")

    marked = mark_attachment_names(text, {"a.txt": 3})

    covered = {
        str(span.style): marked.plain[span.start : span.end] for span in marked.spans
    }
    assert covered["bold"] == "a.txt"
    assert covered["bold #FFFF00"] == "[3] "


@pytest.mark.parametrize("width", [80, 44])
def test_marked_list_items_wrap_behind_the_rail(width: int) -> None:
    words = "wrap " * 30
    header, _ = _with_hints(
        _task("a.txt", text=f"Title\nNotes:\n- a.txt {words.strip()}")
    )

    rows = [
        row[BEAD_FIELD_LABEL_WIDTH:].rstrip()
        for row in bead_field_lines(header, "Bob Task", width=width)
    ]

    assert rows[2].startswith("│ - [1] a.txt wrap")
    assert len(rows) > 4
    assert all(row.startswith("│       wrap") for row in rows[3:])


def test_numbering_and_drawing_never_touch_the_files(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    summary = _task("a.txt", text="Title\n- a.txt")

    def fail(*_args: object, **_kwargs: object) -> object:
        raise AssertionError("drawing the lane must not look for the file")

    with monkeypatch.context() as patch:
        patch.setattr("sase.bead.attachments.store.LocalAttachmentStore.__init__", fail)
        patch.setattr(Path, "stat", fail)
        header, mappings = _with_hints(summary)

    assert "[1] a.txt" in header.plain
    assert len(mappings) == 1
