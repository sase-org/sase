"""Plan-display size and model row tests."""

from __future__ import annotations

from pathlib import Path

from rich.cells import cell_len
from rich.text import Text

from sase.phase_size_presentation import PHASE_SIZE_DEFAULT_MARKER, PHASE_SIZE_STYLES
from sase.sdd.plan_display import (
    COLOR_PLAN_EMPTY,
    PLAN_FIELD_LABEL_WIDTH,
    PLAN_MODEL_ROW_LABEL,
    PLAN_PHASE_MODEL_STYLE,
    PLAN_SIZE_ROW_LABEL,
    load_plan_display,
    plan_field_rows,
)
from tests.plan_validation_helpers import VALID_EPIC_PLAN, VALID_TALE_PLAN


def _size_value(rows: tuple[tuple[str, Text], ...]) -> Text:
    return next(value for label, value in rows if label == PLAN_SIZE_ROW_LABEL)


def test_plan_field_rows_render_authored_tale_size_chip(tmp_path: Path) -> None:
    tale = tmp_path / "tale.md"
    tale.write_text(VALID_TALE_PLAN, encoding="utf-8")
    loaded = load_plan_display(tale, display_path="plans/tale.md")

    rows = plan_field_rows(loaded)
    size_value = _size_value(rows)

    assert loaded.size == "small"
    assert not loaded.size_defaulted
    assert [label for label, _value in rows] == [
        "  Title: ",
        "   Goal: ",
        PLAN_SIZE_ROW_LABEL,
        "   Path: ",
    ]
    assert cell_len(PLAN_SIZE_ROW_LABEL) == PLAN_FIELD_LABEL_WIDTH
    assert size_value.plain == " small "
    assert str(size_value.style) == PHASE_SIZE_STYLES["small"]


def test_plan_field_rows_append_tale_model_to_size_chip(tmp_path: Path) -> None:
    tale = tmp_path / "tale.md"
    tale.write_text(
        VALID_TALE_PLAN.replace(
            "size: small\n",
            "size: small\nmodel: claude/opus@xhigh\n",
        ),
        encoding="utf-8",
    )
    loaded = load_plan_display(tale, display_path="plans/tale.md")

    size_value = _size_value(plan_field_rows(loaded))

    assert loaded.model == "claude/opus@xhigh"
    assert size_value.plain == " small  · model claude/opus@xhigh"
    model_span = next(
        span
        for span in size_value.spans
        if size_value.plain[span.start : span.end] == "claude/opus@xhigh"
    )
    assert str(model_span.style) == PLAN_PHASE_MODEL_STYLE


def test_plan_field_rows_render_epic_land_model(tmp_path: Path) -> None:
    epic = tmp_path / "epic.md"
    epic.write_text(
        VALID_EPIC_PLAN.replace(
            "title: Approved implementation\n",
            'title: Approved implementation\nmodel: "@xlarge"\n',
        ),
        encoding="utf-8",
    )
    loaded = load_plan_display(epic, display_path="plans/epic.md")

    rows = plan_field_rows(loaded)
    model_value = next(value for label, value in rows if label == PLAN_MODEL_ROW_LABEL)

    assert loaded.model == "@xlarge"
    assert PLAN_SIZE_ROW_LABEL not in [label for label, _value in rows]
    assert model_value.plain == "@xlarge"
    assert str(model_value.style) == PLAN_PHASE_MODEL_STYLE


def test_plan_field_rows_render_legacy_tale_size_as_defaulted(
    tmp_path: Path,
) -> None:
    tale = tmp_path / "legacy.md"
    tale.write_text(VALID_TALE_PLAN.replace("size: small\n", ""), encoding="utf-8")
    loaded = load_plan_display(tale, display_path="plans/legacy.md")

    size_value = _size_value(plan_field_rows(loaded))

    assert loaded.validation_ok
    assert loaded.size == "medium"
    assert loaded.size_defaulted
    assert size_value.plain == f" medium  {PHASE_SIZE_DEFAULT_MARKER}"
    assert str(size_value.style) == PHASE_SIZE_STYLES["medium"]
    marker_span = size_value.spans[-1]
    assert size_value.plain[marker_span.start : marker_span.end] == (
        f" {PHASE_SIZE_DEFAULT_MARKER}"
    )
    assert str(marker_span.style) == COLOR_PLAN_EMPTY


def test_plan_field_rows_render_legacy_over_sized_tale_as_defaulted(
    tmp_path: Path,
) -> None:
    tale = tmp_path / "oversized.md"
    tale.write_text(
        VALID_TALE_PLAN.replace("size: small\n", "size: large\n"), encoding="utf-8"
    )
    loaded = load_plan_display(tale, display_path="plans/oversized.md")

    size_value = _size_value(plan_field_rows(loaded))

    assert loaded.validation_ok
    assert loaded.size == "medium"
    assert loaded.size_defaulted
    assert size_value.plain == f" medium  {PHASE_SIZE_DEFAULT_MARKER}"


def test_plan_field_rows_omit_plan_level_size_for_epics(tmp_path: Path) -> None:
    epic = tmp_path / "epic.md"
    epic.write_text(VALID_EPIC_PLAN, encoding="utf-8")
    loaded = load_plan_display(epic, display_path="plans/epic.md")

    rows = plan_field_rows(loaded)

    assert loaded.size is None
    assert not loaded.size_defaulted
    assert PLAN_SIZE_ROW_LABEL not in [label for label, _value in rows]


def test_plan_field_rows_render_invalid_tale_size_as_unavailable(
    tmp_path: Path,
) -> None:
    tale = tmp_path / "invalid.md"
    tale.write_text(VALID_TALE_PLAN.replace("size: small", "size: nonsense"), "utf-8")
    loaded = load_plan_display(tale, display_path="plans/invalid.md")

    size_value = _size_value(plan_field_rows(loaded))

    assert not loaded.validation_ok
    assert loaded.size is None
    assert not loaded.size_defaulted
    assert size_value.plain == "unavailable"
    assert str(size_value.style) == COLOR_PLAN_EMPTY


def test_unavailable_plan_metadata_has_no_plan_level_size(tmp_path: Path) -> None:
    metadata = load_plan_display(tmp_path / "missing.md")

    assert metadata.size is None
    assert not metadata.size_defaulted
