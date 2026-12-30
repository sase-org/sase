"""Pure Rich presentation helpers for immutable plan-display values."""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
import os
import re
from typing import Any

from rich.cells import cell_len
from rich.console import Console
from rich.text import Text

from sase.phase_size_presentation import (
    PHASE_SIZE_CHIP_WIDTH,
    PHASE_SIZE_DEFAULT_MARKER,
    phase_size_chip,
)
from sase.sdd.plan_header_block import PlanHeaderSectionKind
from sase.sdd.plan_refs import PLAN_REFERENCE_PREFIX
from sase.sdd.plan_research import PlanResearchEntry
from sase.sdd.plan_tiers import is_multi_phase_tier
from sase.sdd.plan_waves import plan_phase_waves

from ._plan_display_models import (
    PlanDisplay,
    PlanDisplayPhase,
    PlanProvenanceSection,
)

PLAN_SECTION_LABEL = "PLAN"
PLAN_SECTION_MAX_WIDTH = 80
PLAN_FIELD_LABEL_WIDTH = cell_len("  Title: ")
PLAN_RESEARCH_ROW_LABEL = "Research: "
PLAN_SIZE_ROW_LABEL = "   Size: "
PLAN_MODEL_ROW_LABEL = "  Model: "
BEAD_PAGE_ROW_LABEL = "   Page: "

COLOR_PLAN_SUBHEADER = "bold #AF87FF"
COLOR_PLAN_PRIMARY = "bold #D7AFFF"
COLOR_PLAN_PATH = "#87AFFF"
COLOR_PLAN_PATH_BASENAME = "bold #87AFFF"
COLOR_PLAN_REASON = "#D7D7AF"
COLOR_PLAN_RESEARCH = "#87D7FF"
COLOR_PLAN_SUMMARY = "dim"
COLOR_PLAN_EMPTY = "dim italic"
PLAN_MISSING_SUFFIX_STYLE = "dim italic #FF8787"
PLAN_PHASE_ID_STYLE = "#AF87FF"
PLAN_PHASE_MODEL_STYLE = "italic #AF87FF"
PLAN_PROVENANCE_AGENT_STYLE = "#87D7AF"
PLAN_PROVENANCE_COMMIT_STYLE = "#D7AF87"
PLAN_PROVENANCE_ENTRY_LIMIT = 6
_MONTH_SHARDED_PLAN_LABEL_RE = re.compile(r"^\d{6}/\S+\.md$")

_PROVENANCE_ROW_LABELS: dict[PlanHeaderSectionKind, str] = {
    PlanHeaderSectionKind.PLAN: "   Plan: ",
    PlanHeaderSectionKind.PROMPT: " Prompt: ",
    PlanHeaderSectionKind.PARENT: " Parent: ",
    PlanHeaderSectionKind.BEAD: "   Bead: ",
    PlanHeaderSectionKind.AGENTS: " Agents: ",
    PlanHeaderSectionKind.COMMITS: "Commits: ",
}
_PROVENANCE_ENTRY_STYLES: dict[PlanHeaderSectionKind, str] = {
    PlanHeaderSectionKind.PLAN: COLOR_PLAN_PATH,
    PlanHeaderSectionKind.PROMPT: COLOR_PLAN_PATH,
    PlanHeaderSectionKind.PARENT: COLOR_PLAN_PATH,
    PlanHeaderSectionKind.BEAD: COLOR_PLAN_PATH,
    PlanHeaderSectionKind.AGENTS: PLAN_PROVENANCE_AGENT_STYLE,
    PlanHeaderSectionKind.COMMITS: PLAN_PROVENANCE_COMMIT_STYLE,
}


@dataclass(frozen=True, slots=True)
class _RenderedPlanDocument:
    """Width-aware leading lines and independently omittable phase blocks."""

    intro_lines: tuple[Text, ...]
    phase_blocks: tuple[tuple[Text, ...], ...]

    @property
    def lines(self) -> tuple[Text, ...]:
        return self.intro_lines + tuple(
            line for block in self.phase_blocks for line in block
        )


def plan_lane_header(summary: PlanDisplay) -> Text:
    """Build the styled PLAN lane header, including its trailing newline."""
    text = Text(end="")
    text.append(f"▸ {PLAN_SECTION_LABEL}", style=COLOR_PLAN_SUBHEADER)
    text.append(" · ", style=COLOR_PLAN_SUMMARY)
    text.append_text(plan_lane_details(summary))
    text.append("\n")
    return text


def plan_lane_details(summary: PlanDisplay) -> Text:
    """Build the tier and phase-count detail displayed beside PLAN."""
    text = Text()
    tier = summary.effective_tier
    if tier is None:
        text.append("tier unavailable", style=COLOR_PLAN_EMPTY)
        return text

    text.append(tier, style=COLOR_PLAN_SUMMARY)
    if summary.phase_availability == "available":
        text.append(" · ", style=COLOR_PLAN_SUMMARY)
        text.append(
            _count_phrase(len(summary.phases), "phase"),
            style=COLOR_PLAN_SUMMARY,
        )
    elif summary.phase_availability != "not-applicable":
        text.append(" · ", style=COLOR_PLAN_SUMMARY)
        text.append("phases unavailable", style=COLOR_PLAN_EMPTY)
    return text


def plan_field_rows(
    summary: PlanDisplay,
    *,
    hint_number: int | None = None,
    include_counts: bool = False,
) -> tuple[tuple[str, Text], ...]:
    """Build the canonical Title/Goal/[Size/][Counts/]Path rows in order.

    ``include_counts`` is opt-in: it exists for callers that replace the PLAN
    lane header (and its "N phases" detail) with their own header, so the
    phase count stays visible somewhere. Callers that keep the real lane
    header leave it at the default so the count is not shown twice.
    """
    rows: list[tuple[str, Text]] = [
        ("  Title: ", _title_value(summary)),
        ("   Goal: ", _goal_value(summary)),
    ]
    if summary.research_entries:
        rows.append(
            (PLAN_RESEARCH_ROW_LABEL, plan_research_text(summary.research_entries))
        )
    if summary.authored_tier == "tale":
        rows.append((PLAN_SIZE_ROW_LABEL, _size_value(summary)))
    if is_multi_phase_tier(summary.authored_tier) and summary.model:
        rows.append(
            (PLAN_MODEL_ROW_LABEL, Text(summary.model, style=PLAN_PHASE_MODEL_STYLE))
        )
    if (
        include_counts
        and summary.authored_tier != "tale"
        and summary.phase_availability != "not-applicable"
    ):
        rows.append((" Counts: ", _counts_value(summary)))
    rows.append(("   Path: ", _path_value(summary, hint_number=hint_number)))
    return tuple(rows)


def plan_label_width(rows: Iterable[tuple[str, Text]]) -> int:
    """Return the label column width that keeps every row's value aligned."""
    return max(PLAN_FIELD_LABEL_WIDTH, *(cell_len(label) for label, _value in rows))


def plan_research_text(entries: Iterable[PlanResearchEntry]) -> Text:
    """Build one line per report, each followed by a line with its reason."""
    lines: list[Text] = []
    for entry in entries:
        lines.append(Text(entry.ref, style=COLOR_PLAN_RESEARCH))
        if entry.why:
            lines.append(Text(entry.why, style=COLOR_PLAN_REASON))
    return Text("\n").join(lines)


def plan_provenance_rows(summary: PlanDisplay) -> tuple[tuple[str, Text], ...]:
    """Build the compact provenance rows shown under the canonical fields."""
    return tuple(
        (_PROVENANCE_ROW_LABELS[section.kind], _provenance_value(section))
        for section in summary.provenance
        if section.kind in _PROVENANCE_ROW_LABELS
    )


def _provenance_value(section: PlanProvenanceSection) -> Text:
    style = _PROVENANCE_ENTRY_STYLES[section.kind]
    shown = section.entries[:PLAN_PROVENANCE_ENTRY_LIMIT]
    hidden = len(section.entries) - len(shown) + section.omitted
    text = Text()
    for index, entry in enumerate(shown):
        if index:
            text.append(", ", style=COLOR_PLAN_SUMMARY)
        text.append(_provenance_display_entry(section, entry), style=style)
    if hidden > 0:
        if shown:
            text.append(", ", style=COLOR_PLAN_SUMMARY)
        text.append(f"+{hidden} more", style=COLOR_PLAN_EMPTY)
    return text


def _provenance_display_entry(section: PlanProvenanceSection, entry: str) -> str:
    if section.kind != PlanHeaderSectionKind.PARENT:
        return entry
    if entry.startswith(PLAN_REFERENCE_PREFIX):
        return entry
    if _MONTH_SHARDED_PLAN_LABEL_RE.fullmatch(entry):
        return f"{PLAN_REFERENCE_PREFIX}{entry}"
    return entry


def bead_page_url_text(url: str) -> Text:
    """Style a hosted bead-page URL like the canonical plan path row."""
    dirname, separator, basename = url.rpartition("/")
    text = Text()
    if separator:
        text.append(dirname + separator, style=COLOR_PLAN_PATH)
        text.append(basename, style=COLOR_PLAN_PATH_BASENAME)
    else:
        text.append(url, style=COLOR_PLAN_PATH_BASENAME)
    return text


def _bead_page_line(url: str, *, label_width: int) -> Text:
    """Compose the page label and complete URL as one reflowable line."""
    line = Text()
    line.append(BEAD_PAGE_ROW_LABEL.rjust(label_width), style=COLOR_PLAN_SUMMARY)
    line.append_text(bead_page_url_text(url))
    return line


def plan_phase_metadata(phase: PlanDisplayPhase) -> Text:
    """Build one phase's id/dependency/model metadata."""
    text = Text(phase.id, style=PLAN_PHASE_ID_STYLE)
    text.append(" · ", style=COLOR_PLAN_SUMMARY)
    if phase.depends_on:
        text.append(
            f"after {', '.join(phase.depends_on)}",
            style=COLOR_PLAN_SUMMARY,
        )
    else:
        text.append("no dependencies", style=COLOR_PLAN_SUMMARY)
    if phase.model:
        text.append(" · model ", style=COLOR_PLAN_SUMMARY)
        text.append(phase.model, style=PLAN_PHASE_MODEL_STYLE)
    text.overflow = "fold"
    text.no_wrap = False
    return text


def plan_phase_logical_text(
    ordinal: int,
    phase: PlanDisplayPhase,
    *,
    authored_tier: str | None = None,
) -> Text:
    """Build one complete, unwrapped logical phase block."""
    glyph, glyph_style = _phase_glyph(phase, authored_tier=authored_tier)
    text = Text()
    text.append(f"  {ordinal} ", style=COLOR_PLAN_SUMMARY)
    text.append(glyph, style=glyph_style)
    text.append(phase.title, style=COLOR_PLAN_PRIMARY)
    text.append_text(phase_size_chip(phase.size, width=PHASE_SIZE_CHIP_WIDTH))
    text.append("\n")
    text.append("    ")
    text.append_text(plan_phase_metadata(phase))
    text.append("\n")
    if phase.description:
        text.append("    ")
        text.append(phase.description, style=COLOR_PLAN_REASON)
        text.append("\n")
    return text


def plan_logical_text(
    summary: PlanDisplay,
    *,
    hint_number: int | None = None,
    sheet: dict[str, Any] | None = None,
    decided_by: str | None = None,
    decided_via: str | None = None,
) -> Text:
    """Return the canonical unwrapped PLAN document used for search/copy."""
    text = plan_lane_header(summary)
    rows = (
        *plan_field_rows(summary, hint_number=hint_number),
        *plan_provenance_rows(summary),
    )
    label_width = plan_label_width(rows)
    for label, value in rows:
        text.append(label.rjust(label_width), style=COLOR_PLAN_SUMMARY)
        if label == PLAN_RESEARCH_ROW_LABEL:
            value = Text("\n" + " " * label_width).join(value.split("\n"))
        text.append_text(value)
        text.append("\n")
    if sheet is not None:
        decisions = _plan_decisions_logical_text(sheet, decided_by, decided_via)
        if decisions.plain and not decisions.plain.endswith("\n"):
            decisions.append("\n")
        text.append_text(decisions)
    if summary.phase_availability == "available":
        for ordinal, phase in enumerate(summary.phases, start=1):
            text.append_text(
                plan_phase_logical_text(
                    ordinal, phase, authored_tier=summary.authored_tier
                )
            )
    return text


def _plan_decisions_logical_text(
    sheet: dict[str, Any],
    decided_by: str | None,
    decided_via: str | None,
) -> Text:
    from sase.sdd._plan_display_decisions import (
        accepted_decisions_text,
        pending_decisions_text,
    )

    if decided_by:
        return accepted_decisions_text(sheet, decided_by, decided_via)
    return pending_decisions_text(sheet)


def render_plan_document(
    summary: PlanDisplay,
    *,
    width: int,
    hint_number: int | None = None,
    bead_page_url: str | None = None,
    include_counts: bool = False,
) -> _RenderedPlanDocument:
    """Render complete Rich lines at ``width`` without filesystem access.

    The optional page line may exceed ``width`` and is emitted unwrapped so the
    viewport can reflow it without inserting whitespace inside the URL.
    """
    width = max(width, PLAN_FIELD_LABEL_WIDTH + 1)
    header = plan_lane_header(summary)
    header.rstrip()
    intro: list[Text] = [header]
    field_rows = plan_field_rows(
        summary,
        hint_number=hint_number,
        include_counts=include_counts,
    )
    label_width = plan_label_width(field_rows)
    for index, (label, value) in enumerate(field_rows):
        preferred_break_before: int | None = None
        preferred_segment_width: int | None = None
        if index == len(field_rows) - 1:
            preferred_break_before, preferred_segment_width = _path_basename_wrap_hint(
                summary, hint_number=hint_number
            )
        intro.extend(
            _render_field_lines(
                label,
                value,
                width=width,
                label_width=label_width,
                preferred_break_before=preferred_break_before,
                preferred_segment_width=preferred_segment_width,
            )
        )
    page_rendered = False
    for section in summary.provenance:
        if section.kind not in _PROVENANCE_ROW_LABELS:
            continue
        label = _PROVENANCE_ROW_LABELS[section.kind]
        value = _provenance_value(section)
        intro.extend(
            _render_field_lines(label, value, width=width, label_width=label_width)
        )
        if bead_page_url is not None and section.kind is PlanHeaderSectionKind.BEAD:
            intro.append(_bead_page_line(bead_page_url, label_width=label_width))
            page_rendered = True
    if bead_page_url is not None and not page_rendered:
        intro.append(_bead_page_line(bead_page_url, label_width=label_width))

    phase_blocks: list[tuple[Text, ...]] = []
    if summary.phase_availability == "available":
        for ordinal, phase in enumerate(summary.phases, start=1):
            phase_blocks.append(
                _render_phase_block(
                    ordinal,
                    phase,
                    width=width,
                    authored_tier=summary.authored_tier,
                )
            )
    return _RenderedPlanDocument(tuple(intro), tuple(phase_blocks))


def render_plan_lines(
    summary: PlanDisplay,
    *,
    width: int,
    hint_number: int | None = None,
) -> tuple[Text, ...]:
    """Return all width-aware PLAN lines in canonical order."""
    return render_plan_document(
        summary,
        width=width,
        hint_number=hint_number,
    ).lines


def _title_value(summary: PlanDisplay) -> Text:
    if summary.title:
        text = Text()
        text.append(summary.title, style=COLOR_PLAN_PRIMARY)
        return text
    return Text("unavailable", style=COLOR_PLAN_EMPTY)


def _goal_value(summary: PlanDisplay) -> Text:
    if summary.goal:
        return Text(summary.goal, style=COLOR_PLAN_REASON)
    return Text("unavailable", style=COLOR_PLAN_EMPTY)


def _size_value(summary: PlanDisplay) -> Text:
    text = phase_size_chip(summary.size, unavailable_style=COLOR_PLAN_EMPTY)
    if summary.size_defaulted:
        text.append(f" {PHASE_SIZE_DEFAULT_MARKER}", style=COLOR_PLAN_EMPTY)
    if summary.authored_tier == "tale" and summary.model:
        text.append(" · model ", style=COLOR_PLAN_SUMMARY)
        text.append(summary.model, style=PLAN_PHASE_MODEL_STYLE)
    return text


def _path_value(summary: PlanDisplay, *, hint_number: int | None) -> Text:
    text = Text()
    if hint_number is not None:
        text.append(f"[{hint_number}] ", style="bold #FFFF00")
    path_style = COLOR_PLAN_PATH if summary.exists else f"dim {COLOR_PLAN_PATH}"
    basename_style = (
        COLOR_PLAN_PATH_BASENAME
        if summary.exists
        else f"dim {COLOR_PLAN_PATH_BASENAME}"
    )
    dirname, basename = os.path.split(summary.display_path)
    if dirname:
        text.append(dirname + "/", style=path_style)
    text.append(basename or summary.display_path, style=basename_style)
    if not summary.exists:
        text.append(" (missing)", style=PLAN_MISSING_SUFFIX_STYLE)
    return text


def _path_basename_wrap_hint(
    summary: PlanDisplay,
    *,
    hint_number: int | None,
) -> tuple[int, int]:
    """Return the character offset and cell width of the displayed basename."""
    hint_prefix = f"[{hint_number}] " if hint_number is not None else ""
    dirname, basename = os.path.split(summary.display_path)
    directory_prefix = dirname + "/" if dirname else ""
    displayed_basename = basename or summary.display_path
    return (
        len(hint_prefix) + len(directory_prefix),
        cell_len(displayed_basename),
    )


def _render_field_lines(
    label: str,
    value: Text,
    *,
    width: int,
    label_width: int,
    preferred_break_before: int | None = None,
    preferred_segment_width: int | None = None,
) -> tuple[Text, ...]:
    value_width = max(width - label_width, 1)
    wrapped = _wrap(
        value,
        width=value_width,
        preferred_break_before=preferred_break_before,
        preferred_segment_width=preferred_segment_width,
    )
    if not wrapped:
        wrapped = [Text()]
    lines: list[Text] = []
    for index, value_line in enumerate(wrapped):
        line = Text()
        line.append(
            label.rjust(label_width) if index == 0 else " " * label_width,
            style=COLOR_PLAN_SUMMARY,
        )
        line.append_text(value_line)
        lines.append(line)
    return tuple(lines)


def _phase_glyph(
    phase: PlanDisplayPhase, *, authored_tier: str | None
) -> tuple[str, str]:
    if authored_tier == "legend" and phase.size == "xlarge":
        return "✵ ", "bold #FF8700"
    return "◆ ", COLOR_PLAN_SUBHEADER


def _render_phase_block(
    ordinal: int,
    phase: PlanDisplayPhase,
    *,
    width: int,
    authored_tier: str | None = None,
) -> tuple[Text, ...]:
    ordinal_text = f"  {ordinal} "
    glyph, glyph_style = _phase_glyph(phase, authored_tier=authored_tier)
    prefix_width = cell_len(ordinal_text) + cell_len(glyph)
    title_width = max(width - prefix_width - PHASE_SIZE_CHIP_WIDTH, 1)
    title = Text(phase.title, style=COLOR_PLAN_PRIMARY)
    title_lines = _wrap(title, width=title_width) or [Text()]
    lines: list[Text] = []
    for index, title_line in enumerate(title_lines):
        line = Text()
        if index == 0:
            line.append(ordinal_text, style=COLOR_PLAN_SUMMARY)
            line.append(glyph, style=glyph_style)
        else:
            line.append(" " * prefix_width)
        line.append_text(title_line)
        if index == 0:
            padding = max(title_width - cell_len(title_line.plain), 0)
            line.append(" " * padding)
            line.append_text(phase_size_chip(phase.size, width=PHASE_SIZE_CHIP_WIDTH))
        lines.append(line)

    lines.extend(_render_indented_line(plan_phase_metadata(phase), width=width))
    if phase.description:
        lines.extend(
            _render_indented_line(
                Text(phase.description, style=COLOR_PLAN_REASON),
                width=width,
            )
        )
    return tuple(lines)


def _render_indented_line(value: Text, *, width: int) -> tuple[Text, ...]:
    indent = "    "
    wrapped = _wrap(value, width=max(width - cell_len(indent), 1)) or [Text()]
    lines: list[Text] = []
    for value_line in wrapped:
        line = Text(indent)
        line.append_text(value_line)
        lines.append(line)
    return tuple(lines)


def _wrap(
    value: Text,
    *,
    width: int,
    preferred_break_before: int | None = None,
    preferred_segment_width: int | None = None,
) -> list[Text]:
    if (
        preferred_break_before is not None
        and preferred_segment_width is not None
        and 0 < preferred_break_before < len(value)
        and preferred_segment_width <= width
        and cell_len(value.plain) > width
    ):
        before = _wrap(value[:preferred_break_before], width=width)
        after = _wrap(value[preferred_break_before:], width=width)
        return before + after

    copied = value.copy()
    copied.overflow = "fold"
    copied.no_wrap = False
    return list(copied.wrap(_console(width), width, overflow="fold"))


def _console(width: int) -> Console:
    return Console(
        width=max(width, 1),
        color_system=None,
        force_terminal=False,
        force_interactive=False,
        highlight=False,
        markup=False,
        emoji=False,
    )


def _counts_value(summary: PlanDisplay) -> Text:
    if summary.phase_availability == "unavailable":
        return Text("unavailable", style=COLOR_PLAN_EMPTY)
    text = _count_phrase_text(len(summary.phases), "phase")
    text.append(" · ", style=COLOR_PLAN_SUMMARY)
    waves = plan_phase_waves(summary.phases)
    if waves is None:
        text.append("waves unavailable", style=COLOR_PLAN_EMPTY)
    else:
        text.append_text(_count_phrase_text(len(waves), "wave"))
    return text


def _count_phrase_text(count: int, singular: str) -> Text:
    text = Text()
    text.append(str(count), style=COLOR_PLAN_PRIMARY)
    text.append(f" {_pluralized_unit(count, singular)}", style=COLOR_PLAN_SUMMARY)
    return text


def _count_phrase(count: int, singular: str) -> str:
    return f"{count} {_pluralized_unit(count, singular)}"


def _pluralized_unit(count: int, singular: str) -> str:
    return singular if count == 1 else f"{singular}s"


__all__ = [
    "PLAN_MODEL_ROW_LABEL",
    "BEAD_PAGE_ROW_LABEL",
    "COLOR_PLAN_EMPTY",
    "COLOR_PLAN_PATH",
    "COLOR_PLAN_PATH_BASENAME",
    "COLOR_PLAN_PRIMARY",
    "COLOR_PLAN_REASON",
    "COLOR_PLAN_SUBHEADER",
    "COLOR_PLAN_SUMMARY",
    "PLAN_FIELD_LABEL_WIDTH",
    "PLAN_MISSING_SUFFIX_STYLE",
    "PLAN_PHASE_ID_STYLE",
    "PLAN_PHASE_MODEL_STYLE",
    "PLAN_PROVENANCE_AGENT_STYLE",
    "PLAN_PROVENANCE_COMMIT_STYLE",
    "PLAN_PROVENANCE_ENTRY_LIMIT",
    "PLAN_RESEARCH_ROW_LABEL",
    "PLAN_SECTION_LABEL",
    "PLAN_SECTION_MAX_WIDTH",
    "PLAN_SIZE_ROW_LABEL",
    "bead_page_url_text",
    "plan_field_rows",
    "plan_label_width",
    "plan_lane_details",
    "plan_lane_header",
    "plan_logical_text",
    "plan_phase_logical_text",
    "plan_phase_metadata",
    "plan_provenance_rows",
    "plan_research_text",
    "render_plan_document",
    "render_plan_lines",
]
