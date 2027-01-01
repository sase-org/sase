"""Responsive type-aware BEAD lane for the Agents metadata header."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from enum import IntEnum
from typing import NamedTuple

from rich.cells import cell_len
from rich.console import Console, ConsoleOptions, RenderResult
from rich.table import Table
from rich.text import Text

from sase.bead.flag_fields import FLAG_TASK_TYPE
from sase.bead.plus_one_presentation import (
    PLUS_ONE_RICH_STYLE,
    plus_one_badge,
    plus_one_evidence_label,
    plus_one_reports_label,
)
from sase.bead_flag_presentation import flag_key_chip
from sase.bead_time_presentation import BEAD_TIME_RICH_STYLE, bead_created_label
from sase.bead_type_presentation import bead_type_presentation
from sase.phase_size_presentation import phase_size_chip
from sase.task_type_presentation import task_type_chip, task_type_presentation

from ...models.agent_associated_plan import BeadSummary
from ...models.fold_scale import FoldScale, fold_scale_position
from ...models.fold_state import FoldLevel
from ._artifact_files import append_artifact_file_path
from ._agent_bead_section_value import (
    BeadSectionValue,
    bead_section_is_foldable,
)
from ._agent_context_common import (
    COLOR_BEAD_PRIMARY,
    COLOR_BEAD_SUBHEADER,
    COLOR_EMPTY,
    COLOR_REASON,
    COLOR_SUMMARY,
    COLOR_TRUNCATION,
    FOLD_HINT,
    append_context_lane_header,
    count_phrase,
)
from ._fold_language import append_fold_glyph

BEAD_SECTION_ID = "bead"
BEAD_SECTION_LABEL = "BEAD"
BEAD_SECTION_MAX_WIDTH = 80
_ATTACHMENT_DIGEST_COUNT = 5
_ATTACHMENTS_LABEL = "Attachments"
_BEAD_FIELD_LABELS = (
    "Phase Title",
    "Flag Title",
    "Description",
    "Notes",
    _ATTACHMENTS_LABEL,
    "Epic Plan",
    "Epic Title",
    "Flag Key",
    "Remove By",
    "Size",
    "Task Type",
    "+1 Reports",
    "+1 Evidence",
    "Created",
)
_LABEL_CHROME_WIDTH = cell_len("  : ")
BEAD_FIELD_LABEL_WIDTH = _LABEL_CHROME_WIDTH + max(map(cell_len, _BEAD_FIELD_LABELS))
BEAD_PLAN_STATE_STYLE = "dim italic #FF8787"


class _BeadRow(NamedTuple):
    """One labeled value of the lane, before any hint markers go in."""

    label: str
    value: Text | BeadSectionValue
    #: Shown prose, where a file name may be mentioned.
    prose: bool = False


class _BeadDetail(IntEnum):
    """Positional detail tiers owned by the BEAD lane."""

    DIGEST = 1
    FULL = 2


def bead_detail_level(level: FoldLevel, scale: FoldScale) -> _BeadDetail:
    """Resolve a sase-agent fold level to the positional BEAD detail tier."""
    position, _size = fold_scale_position(level, scale)
    return _BeadDetail.DIGEST if position == 1 else _BeadDetail.FULL


def bead_summary_has_foldable_rows(summary: BeadSummary) -> bool:
    """Return whether ``summary`` has BEAD rows that the resting level folds."""
    if any(map(bead_section_is_foldable, summary.sections)):
        return True
    if len(summary.attachments) > _ATTACHMENT_DIGEST_COUNT:
        return True
    return any(
        _value_is_foldable(value)
        for value in ResponsiveBeadSection(summary)._foldable_values()
    )


def _value_is_foldable(value: Text) -> bool:
    return len(value.plain.splitlines()) > 1


def _padded_label(label: str, width: int) -> str:
    """Right-align ``label`` in a column of ``width`` cells."""
    padding = max(0, width - _LABEL_CHROME_WIDTH - cell_len(label))
    return f"  {' ' * padding}{label}: "


@dataclass(slots=True)
class ResponsiveBeadSection:
    """One selected-bead lane that reflows complete values at render time."""

    summary: BeadSummary
    hint_number: int | None = None
    detail: _BeadDetail = _BeadDetail.FULL
    include_header: bool = True
    #: Hint number per attachment name. Empty outside ``v`` mode.
    attachment_hints: Mapping[str, int] = field(default_factory=dict)

    @property
    def logical_text(self) -> Text:
        """Return the unwrapped styled lane used by header inspection."""
        text = self._lane_header()
        for label, value in self._rows(self._longest_label_width()):
            text.append(label, style=COLOR_SUMMARY)
            text.append_text(
                value.logical_text if isinstance(value, BeadSectionValue) else value
            )
            text.append("\n")
        return text

    def __rich_console__(
        self,
        console: Console,
        options: ConsoleOptions,
    ) -> RenderResult:
        if self.include_header:
            yield self._lane_header()
        width = min(options.max_width, BEAD_SECTION_MAX_WIDTH)
        # A plugin label may be longer than every built-in one. Widen for it, but
        # fold it rather than let it squeeze the values out of a narrow panel.
        longest_label = self._longest_label_width()
        label_width = min(longest_label, max(BEAD_FIELD_LABEL_WIDTH, width // 2))
        table = Table.grid(padding=0)
        table.add_column(
            width=label_width,
            no_wrap=label_width == longest_label,
            overflow="fold",
        )
        table.add_column(overflow="fold")
        for label, value in self._rows(label_width):
            if isinstance(value, Text):
                value.overflow = "fold"
                value.no_wrap = False
            table.add_row(Text(label, style=COLOR_SUMMARY), value)
        yield from console.render(table, options.update_width(width))

    def _is_flag_summary(self) -> bool:
        return self.summary.task_type == FLAG_TASK_TYPE

    def _lane_header(self) -> Text:
        text = Text(end="")
        if self._is_flag_summary():
            flag_presentation = task_type_presentation(self.summary.task_type)
            glyph = flag_presentation.glyph
            type_style = flag_presentation.rich_style
            type_label = self.summary.task_type
        else:
            bead_presentation = bead_type_presentation(self.summary.bead_type)
            glyph = bead_presentation.glyph
            type_style = bead_presentation.rich_style
            type_label = self.summary.bead_type
        details = Text()
        details.append(f"{glyph} ", style=type_style)
        details.append(type_label, style=COLOR_SUMMARY)
        details.append(" ", style=COLOR_SUMMARY)
        details.append(self.summary.id, style=COLOR_BEAD_PRIMARY)
        if badge := plus_one_badge(self.summary.plus_one_count):
            details.append(f"  [{badge}]", style=PLUS_ONE_RICH_STYLE)
        append_context_lane_header(
            text,
            BEAD_SECTION_LABEL,
            label_style=COLOR_BEAD_SUBHEADER,
            details=details,
        )
        return text

    def visible_attachment_names(self) -> tuple[str, ...]:
        """Return the files this detail level names, in the order it does."""
        # Loaded at its use sites: this module is on the TUI's startup import
        # path, and most beads have no files.
        from ._agent_bead_attachments import attachment_names_in

        names = [attachment.name for attachment in self.summary.attachments]
        visible: dict[str, None] = {}
        for label, value, prose in self._fields():
            if isinstance(value, BeadSectionValue):
                shown = "\n".join(value.shown_source_lines())
                visible.update(dict.fromkeys(attachment_names_in(shown, names)))
            elif prose:
                visible.update(dict.fromkeys(attachment_names_in(value.plain, names)))
            elif label == _ATTACHMENTS_LABEL:
                visible.update(dict.fromkeys(names[: self._listed_attachment_count()]))
        return tuple(visible)

    def _rows(
        self, label_width: int
    ) -> tuple[tuple[str, Text | BeadSectionValue], ...]:
        return tuple(
            (
                _padded_label(label, label_width),
                self._marked(value) if prose and isinstance(value, Text) else value,
            )
            for label, value, prose in self._fields()
        )

    def _marked(self, value: Text) -> Text:
        if not self.attachment_hints:
            return value
        from ._agent_bead_attachments import mark_attachment_names

        return mark_attachment_names(value, self.attachment_hints)

    def _fields(self) -> tuple[_BeadRow, ...]:
        if self._is_flag_summary():
            return (
                _BeadRow("Flag Title", self._bead_title_value()),
                *self._section_fields(),
                *self._description_fields(),
                _BeadRow("Flag Key", self._flag_key_value()),
                _BeadRow("Remove By", self._flag_removal_value()),
                _BeadRow("Task Type", self._task_type_value()),
                *self._notes_fields(),
                *self._attachment_fields(),
                _BeadRow("Created", self._created_value()),
            )
        if self.summary.bead_type == "task":
            fields: list[_BeadRow] = [
                _BeadRow("Task Title", self._bead_title_value()),
                *self._section_fields(),
                *self._description_fields(),
                *self._notes_fields(),
                *self._attachment_fields(),
            ]
            if self.summary.size is not None:
                fields.append(_BeadRow("Size", self._size_value()))
            fields.append(_BeadRow("Task Type", self._task_type_value()))
            if self.summary.plus_one_count:
                fields.append(_BeadRow("+1 Reports", self._plus_one_count_value()))
                fields.append(
                    self._foldable_row("+1 Evidence", self._plus_one_evidence_value())
                )
            fields.append(_BeadRow("Created", self._created_value()))
            return tuple(fields)
        return (
            _BeadRow("Phase Title", self._bead_title_value()),
            *self._description_fields(),
            *self._notes_fields(),
            *self._attachment_fields(),
            _BeadRow("Size", self._size_value()),
            _BeadRow("Epic Plan", self._plan_value()),
            _BeadRow("Epic Title", self._title_value()),
            _BeadRow("Created", self._created_value()),
        )

    def _section_fields(self) -> tuple[_BeadRow, ...]:
        """Return the promoted request rows that lead the lane."""
        digest = self.detail is _BeadDetail.DIGEST
        return tuple(
            _BeadRow(
                section.label,
                BeadSectionValue(
                    section, digest=digest, attachment_hints=self.attachment_hints
                ),
            )
            for section in self.summary.sections
        )

    def _description_fields(self) -> tuple[_BeadRow, ...]:
        """Return the Description row, demoted when a section holds the request."""
        value = self._description_value()
        if not self.summary.sections:
            authored = bool(self.summary.description)
            return (_BeadRow("Description", value, prose=authored),)
        if not self.summary.description:
            return ()
        return (self._foldable_row("Description", value),)

    def _notes_fields(self) -> tuple[_BeadRow, ...]:
        if not self._has_notes():
            return ()
        return (self._foldable_row("Notes", self._notes_value()),)

    def _attachment_fields(self) -> tuple[_BeadRow, ...]:
        attachments = self.summary.attachments
        if not attachments:
            return ()
        from ._agent_bead_attachments import attachment_list_text

        listed = self._listed_attachment_count()
        value = attachment_list_text(
            attachments[:listed],
            hidden=len(attachments) - listed,
            hints=self.attachment_hints,
        )
        return (_BeadRow(_ATTACHMENTS_LABEL, value),)

    def _listed_attachment_count(self) -> int:
        count = len(self.summary.attachments)
        if self.detail is _BeadDetail.DIGEST:
            return min(count, _ATTACHMENT_DIGEST_COUNT)
        return count

    def _has_notes(self) -> bool:
        return bool(self.summary.notes and self.summary.notes.strip())

    def _longest_label_width(self) -> int:
        longest_section = max(
            (
                _LABEL_CHROME_WIDTH + cell_len(item.label)
                for item in self.summary.sections
            ),
            default=0,
        )
        return max(BEAD_FIELD_LABEL_WIDTH, longest_section)

    def _foldable_values(self) -> tuple[Text, ...]:
        values: list[Text] = []
        if self.summary.sections and self.summary.description:
            values.append(self._description_value())
        if self._has_notes():
            values.append(self._notes_value())
        if self.summary.bead_type == "task" and self.summary.plus_one_count:
            values.append(self._plus_one_evidence_value())
        return tuple(values)

    def _foldable_row(self, label: str, value: Text) -> _BeadRow:
        """Return ``value``, or its one-line folded digest for this detail tier."""
        if self.detail is not _BeadDetail.DIGEST:
            return _BeadRow(label, value, prose=True)

        lines = value.plain.splitlines()
        # Fold the unbounded append-only logs, and a Description that sits below a
        # promoted section, never identity fields. Single authored lines stay inline
        # even when they wrap visually, preserving lossless content.
        if len(lines) <= 1:
            return _BeadRow(label, value, prose=True)

        text = Text()
        append_fold_glyph(text, FoldLevel.COLLAPSED)
        text.append(
            f"{count_phrase(len(lines), 'line')} ({FOLD_HINT})",
            style=COLOR_TRUNCATION,
        )
        return _BeadRow(label, text)

    def _description_value(self) -> Text:
        if self.summary.description:
            return Text(self.summary.description, style=COLOR_REASON)
        return Text("unavailable", style=COLOR_EMPTY)

    def _notes_value(self) -> Text:
        return Text(self.summary.notes or "", style=COLOR_REASON)

    def _bead_title_value(self) -> Text:
        if self.summary.title:
            return Text(self.summary.title, style=COLOR_BEAD_PRIMARY)
        return Text("unavailable", style=COLOR_EMPTY)

    def _plan_value(self) -> Text:
        if not self.summary.display_plan_path:
            return Text("unavailable", style=COLOR_EMPTY)

        text = Text()
        if self.hint_number is not None:
            text.append(f"[{self.hint_number}] ", style="bold #FFFF00")
        append_artifact_file_path(
            text,
            self.summary.display_plan_path,
            exists=self.summary.plan_exists,
        )
        if not self.summary.plan_exists:
            text.append(" (missing)", style=BEAD_PLAN_STATE_STYLE)
        elif not self.summary.plan_readable:
            text.append(" (unreadable)", style=BEAD_PLAN_STATE_STYLE)
        return text

    def _title_value(self) -> Text:
        if self.summary.epic_title:
            return Text(self.summary.epic_title, style=COLOR_BEAD_PRIMARY)
        return Text("unavailable", style=COLOR_EMPTY)

    def _size_value(self) -> Text:
        return phase_size_chip(
            self.summary.size,
            unavailable_style=COLOR_EMPTY,
        )

    def _task_type_value(self) -> Text:
        return task_type_chip(self.summary.task_type)

    def _created_value(self) -> Text:
        return Text(
            bead_created_label(self.summary.created_at),
            style=BEAD_TIME_RICH_STYLE,
        )

    def _plus_one_count_value(self) -> Text:
        return Text(
            plus_one_reports_label(self.summary.plus_one_count),
            style=PLUS_ONE_RICH_STYLE,
        )

    def _plus_one_evidence_value(self) -> Text:
        text = Text()
        for index, evidence in enumerate(self.summary.plus_one_evidence):
            if index:
                text.append("\n\n")
            text.append(plus_one_evidence_label(evidence), style=PLUS_ONE_RICH_STYLE)
            text.append(f"\n{evidence.note}", style=COLOR_REASON)
            if evidence.refs:
                text.append(f"\nRefs: {', '.join(evidence.refs)}", style="dim #87AFFF")
        return text

    def _flag_key_value(self) -> Text:
        if self.summary.flag_key:
            return flag_key_chip(self.summary.flag_key)
        return Text("unavailable", style=COLOR_EMPTY)

    def _flag_removal_value(self) -> Text:
        parts = []
        if self.summary.flag_remove_by_date:
            parts.append(self.summary.flag_remove_by_date)
        if self.summary.flag_remove_by_release:
            parts.append(f"v{self.summary.flag_remove_by_release}")
        if parts:
            return Text(" · ".join(parts), style=COLOR_REASON)
        return Text("unavailable", style=COLOR_EMPTY)
