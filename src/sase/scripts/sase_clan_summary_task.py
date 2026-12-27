"""Render one task bead as a launch-time-stable card for its agent clan."""

from __future__ import annotations

from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass
import os
import re
import sys
import traceback
from urllib.parse import quote

from rich.text import Text

from sase.assigned_bead import SASE_BEAD_ID_ENV
from sase.bead.attachment_presentation import (
    attachment_summary_parts,
    prose_with_chips,
)
from sase.bead.cli_common import get_read_view
from sase.bead.model import BeadNoteAttachment, Issue, IssueType
from sase.bead.note_presentation import NOTE_RICH_STYLE, NOTE_SECTION_LABEL
from sase.bead.plus_one_presentation import (
    PLUS_ONE_RICH_STYLE,
    PLUS_ONE_SECTION_LABEL,
    plus_one_badge,
)
from sase.bead.section_presentation import (
    BeadSectionLine,
    bead_section_lines,
    normalize_bead_notes,
    railed_section_rows,
    resolve_bead_sections,
    tinted_section_lines,
    wrap_section_line,
)
from sase.bead.sync import bead_refresh_mode, refresh_current_bead_store
from sase.bead_pages.links import resolve_bead_page_url_from_cwd
from sase.bead_time_presentation import (
    BEAD_CREATED_GLYPH,
    BEAD_TIME_RICH_STYLE,
    bead_date_label,
)
from sase.bead_type_presentation import bead_type_presentation
from sase.phase_size_presentation import phase_size_chip
from sase.scripts._clan_summary_fallback import finish_failed_summary
from sase.scripts._rich_summary import (
    serialize_literal_lines,
    shorten_text,
    summary_console,
    visible_width,
)
from sase.sdd.plan_display import bead_page_url_text
from sase.task_type_presentation import task_type_chip, task_type_presentation
from sase.task_types import render_task_type_display_block, task_type_is_installed

_SUMMARY_WIDTH = 76
_SUMMARY_MAX_UTF8_BYTES = 30 * 1024
_REQUEST_MAX_LINES = 60
#: How much of each request stays while an oversized title is being shortened.
_REQUEST_EXCERPT_LINES = 5
_NOTES_SHOWN = 3
_NOTE_MAX_LINES = 6
_REPORTS_SHOWN = 3
_REPORT_MAX_LINES = 4
_ATTACHMENTS_SHOWN = 3
_SWARM_MAX_LINES = 8
_ENTRY_INDENT = "   "
_FOOTER_LABELS = ("Swarm", "Description", "Page")
_FOOTER_LABEL_WIDTH = max(map(len, _FOOTER_LABELS))
_FOOTER_VALUE_WIDTH = _SUMMARY_WIDTH - _FOOTER_LABEL_WIDTH - len(": ")
_UNKNOWN_TASK_ID = "?"

_MUTED_STYLE = "dim #A8A8A8"

#: Optional parts in the order the byte budget gives them up.
_OPTIONAL_PARTS = ("Description", "Swarm", "+1 evidence", "notes")


class _MissingTaskError(KeyError):
    """Identify a missing bead without catching later read errors."""


@dataclass(frozen=True)
class _Request:
    """One railed block of the request, wrapped once and cut to fit later."""

    label: str
    rows: tuple[Text, ...]
    accent_color: str

    def lines(self, limit: int, *, where: str) -> list[Text]:
        heading = Text(self.label.upper(), style=f"bold {self.accent_color}")
        lines = [shorten_text(heading, width=_SUMMARY_WIDTH), *self.rows[:limit]]
        if hidden := max(0, len(self.rows) - limit):
            lines.append(_more_line(hidden, "more line", where))
        return lines


@dataclass(frozen=True)
class _Card:
    """Every part of the card, ready to lay out within the byte budget."""

    banner: Text
    title: str
    chips: Text
    requests: tuple[_Request, ...]
    optional: dict[str, tuple[Text, ...]]
    page_url: str | None
    where: str


def main(argv: Sequence[str] | None = None) -> int:
    """Print the card for the task bead named by argv or ``SASE_BEAD_ID``.

    An explicit ID wins, because a later clan generation can rerun the saved
    command from an agent that owns another bead or none.
    """
    args = list(sys.argv[1:] if argv is None else argv)
    bead_id = (args[0] if args else "").strip()
    bead_id = bead_id or os.environ.get(SASE_BEAD_ID_ENV, "").strip()
    tribe = os.environ.get("SASE_CLAN_TRIBE", "").strip()
    try:
        issue = _load_task_with_refresh(bead_id)
        rendered = _render_task_summary(
            issue,
            tribe=tribe,
            page_url=resolve_bead_page_url_from_cwd(issue.id),
        )
    except Exception:
        print(
            f"Unable to load task clan summary for {bead_id or _UNKNOWN_TASK_ID!r}.",
            file=sys.stderr,
        )
        traceback.print_exc(file=sys.stderr)
        return finish_failed_summary(lambda: _fallback_summary(bead_id, tribe))

    print(rendered)
    return 0


def _load_task_with_refresh(bead_id: str) -> Issue:
    try:
        return _load_task(bead_id)
    except _MissingTaskError:
        if bead_refresh_mode() == "off":
            raise
        refresh_current_bead_store()
        return _load_task(bead_id)


def _load_task(bead_id: str) -> Issue:
    """Read the bead for display only; this is not the worker's audited read."""
    if not bead_id:
        raise ValueError(
            f"no task bead ID was supplied and {SASE_BEAD_ID_ENV} is unset"
        )
    with get_read_view() as project:
        try:
            issue = project.show(bead_id)
        except KeyError as exc:
            raise _MissingTaskError(bead_id) from exc
    if issue.issue_type is not IssueType.TASK:
        raise ValueError(f"Bead {issue.id!r} is not a task")
    return issue


def _render_task_summary(issue: Issue, *, tribe: str, page_url: str | None) -> str:
    where = "on the bead page" if page_url else f"in bead {issue.id}"
    sections = resolve_bead_sections(issue)
    if sections:
        requests = tuple(
            _request(
                section.label,
                section.lines,
                section.accent_color,
                headings=section.headings,
            )
            for section in sections
        )
        shows_swarm = False
    else:
        requests, shows_swarm = _sectionless_requests(issue)
    optional = {
        "notes": _notes_lines(issue, where),
        "+1 evidence": _evidence_lines(issue, where),
        "Swarm": () if shows_swarm else _swarm_lines(issue, where),
        "Description": _description_lines(issue, where) if sections else (),
    }
    return _fit_card(
        _Card(
            banner=_banner(issue.id, tribe),
            title=" ".join(issue.title.split()),
            chips=_chips(issue),
            requests=requests,
            optional={name: lines for name, lines in optional.items() if lines},
            page_url=page_url,
            where=where,
        )
    )


def _fallback_summary(bead_id: str, tribe: str) -> str:
    """Return the task banner plus its page link, when one can be named."""
    lines = [_banner(bead_id or _UNKNOWN_TASK_ID, tribe)]
    if page_url := resolve_bead_page_url_from_cwd(bead_id):
        lines.extend((Text(), *_footer_lines({}, page_url)))
    return serialize_literal_lines(lines)


def _banner(bead_id: str, tribe: str) -> Text:
    task = bead_type_presentation(IssueType.TASK)
    words = (task.glyph, tribe.upper(), "TASK", bead_id)
    return Text(" ".join(filter(None, words)), style=task.rich_style)


def _chips(issue: Issue) -> Text:
    """Return the facts that cannot change after launch, in one row."""
    chips = []
    if issue.size is not None:
        chips.append(phase_size_chip(issue.size))
    if issue.task_type:
        chips.append(task_type_chip(issue.task_type))
    if badge := plus_one_badge(issue.plus_one_count):
        chips.append(Text(f" {badge} ", style=PLUS_ONE_RICH_STYLE))
    if created := bead_date_label(issue.created_at, default=""):
        chips.append(
            Text(f" {BEAD_CREATED_GLYPH} {created}", style=BEAD_TIME_RICH_STYLE)
        )
    return shorten_text(Text(" ").join(chips), width=_SUMMARY_WIDTH)


def _sectionless_requests(issue: Issue) -> tuple[tuple[_Request, ...], bool]:
    """Return the request blocks and whether they already show ``sase_block``."""
    accent = task_type_presentation(issue.task_type).accent_color
    requests = []
    if description := bead_section_lines(issue.description, title=issue.title):
        requests.append(_request("Description", description, accent))
    shows_swarm = False
    if issue.task_type and not task_type_is_installed(issue.task_type):
        # Nothing says which stored field holds the request, so show them all.
        fields = render_task_type_display_block(issue)
        requests.append(
            _request(f"{issue.task_type} fields", tuple(fields.split("\n")), accent)
        )
        block = _sase_block(issue)
        before, found, _ = fields.partition(block)
        if block and found:
            shown = _request("", tuple(f"{before}{block}".split("\n")), accent)
            shows_swarm = len(shown.rows) <= _REQUEST_MAX_LINES
    return tuple(requests), shows_swarm


def _request(
    label: str,
    lines: tuple[str, ...],
    accent_color: str,
    *,
    headings: tuple[int, ...] | None = None,
) -> _Request:
    rows = railed_section_rows(
        tinted_section_lines(lines, accent_color=accent_color, headings=headings),
        accent_color=accent_color,
        console=summary_console(_SUMMARY_WIDTH),
        width=_SUMMARY_WIDTH,
    )
    return _Request(label, tuple(rows), accent_color)


def _notes_lines(issue: Issue, where: str) -> tuple[Text, ...]:
    """Show the newest notes under their original numbers."""
    if not issue.notes:
        return ()
    earlier = max(0, len(issue.notes) - _NOTES_SHOWN)
    lines = [_heading(NOTE_SECTION_LABEL, len(issue.notes), NOTE_RICH_STYLE)]
    for ordinal, note in enumerate(issue.notes[earlier:], start=earlier + 1):
        label = Text().append(f"#{ordinal}", style=NOTE_RICH_STYLE)
        label.append(f" {bead_date_label(note.timestamp)}", style="dim")
        if note.author.strip() != issue.owner.strip():
            label.append(f" · {note.author}", style="dim")
        lines.append(shorten_text(label, width=_SUMMARY_WIDTH))
        lines.extend(
            _entry_lines(note.text, note.attachments, _NOTE_MAX_LINES, where=where)
        )
    if earlier:
        lines.append(_more_line(earlier, "earlier note", where))
    return tuple(lines)


def _evidence_lines(issue: Issue, where: str) -> tuple[Text, ...]:
    evidence = issue.plus_one_evidence
    if not evidence:
        return ()
    earlier = max(0, len(evidence) - _REPORTS_SHOWN)
    lines = [_heading(PLUS_ONE_SECTION_LABEL, len(evidence), PLUS_ONE_RICH_STYLE)]
    for report in evidence[earlier:]:
        label = Text().append(f"+1 {report.reporter}", style=PLUS_ONE_RICH_STYLE)
        label.append(f" · {bead_date_label(report.timestamp)}", style="dim")
        lines.append(shorten_text(label, width=_SUMMARY_WIDTH))
        lines.extend(
            _entry_lines(
                report.note, report.attachments, _REPORT_MAX_LINES, where=where
            )
        )
    if earlier:
        lines.append(_more_line(earlier, "earlier report", where))
    return tuple(lines)


def _entry_lines(
    text: str,
    attachments: Sequence[BeadNoteAttachment],
    limit: int,
    *,
    where: str,
) -> list[Text]:
    """Fit one note's text and attachments into ``limit`` indented lines.

    Attachments count toward the limit, and the text always keeps a line.
    """
    width = _SUMMARY_WIDTH - len(_ENTRY_INDENT)
    shown = attachments[: min(_ATTACHMENTS_SHOWN, limit - 1)]
    prose = _entry_prose(text, attachments)
    rows = _wrapped_rows(prose, width=width)
    room = limit - len(shown)
    lines = rows[:room]
    if hidden := len(rows) - len(lines):
        lines.append(_more_line(hidden, "more line", where))
    for attachment in shown:
        name, details = attachment_summary_parts(attachment)
        detail = Text(f" · {details}", style="dim")
        line = shorten_text(Text(name), width=width - visible_width(detail))
        lines.append(line.append_text(detail))
    if hidden := len(attachments) - len(shown):
        lines.append(_more_line(hidden, "more attachment", where))
    return [Text(_ENTRY_INDENT).append_text(line) for line in lines]


def _entry_prose(text: str, attachments: Sequence[BeadNoteAttachment]) -> str:
    """Name attachments in prose and drop lines that only repeat the list."""
    names = sorted({item.name for item in attachments}, key=len, reverse=True)
    kept: list[str] = []
    for line in (normalize_bead_notes(text) or "").split("\n"):
        rest = line
        for name in names:
            rest = rest.replace(f"@attachment:{name}", "")
        if rest.strip() or not line.strip():
            kept.append(line)
    return prose_with_chips("\n".join(kept).strip(), names)


def _swarm_lines(issue: Issue, where: str) -> tuple[Text, ...]:
    """Show the stored launch block as literal text."""
    block = _sase_block(issue)
    if not block:
        return ()
    rows = _wrapped_rows(block, width=_FOOTER_VALUE_WIDTH, literal=True)
    lines = rows[:_SWARM_MAX_LINES]
    if hidden := len(rows) - len(lines):
        lines.append(_more_line(hidden, "more line", where))
    return tuple(lines)


def _sase_block(issue: Issue) -> str:
    return normalize_bead_notes(issue.task_type_fields.get("sase_block")) or ""


def _description_lines(issue: Issue, where: str) -> tuple[Text, ...]:
    """Mention a Description that sits below a promoted request section."""
    description = normalize_bead_notes(issue.description)
    if description is None:
        return ()
    count = _count(len(description.split("\n")), "line")
    return (Text(f"{count} of worker rules, {where}", style=_MUTED_STYLE),)


def _wrapped_rows(text: str, *, width: int, literal: bool = False) -> list[Text]:
    if not text:
        return []
    console = summary_console(width)
    return [
        row
        for line in text.split("\n")
        for row in wrap_section_line(
            BeadSectionLine(Text(line), literal=literal), console, width
        )
    ]


def _heading(label: str, count: int, style: str) -> Text:
    return Text(f"{label} · {count}", style=style)


def _more_line(count: int, noun: str, where: str) -> Text:
    return Text(f"+{_count(count, noun)}, {where}", style=_MUTED_STYLE)


def _count(count: int, noun: str) -> str:
    return f"{count} {noun}{'' if count == 1 else 's'}"


def _footer_lines(
    optional: dict[str, tuple[Text, ...]], page_url: str | None
) -> list[Text]:
    """Align the footer's labels to the widest one that is present."""
    values = {
        "Swarm": optional.get("Swarm", ()),
        "Description": optional.get("Description", ()),
        "Page": () if page_url is None else (_page_link(page_url),),
    }
    present = [label for label in _FOOTER_LABELS if values[label]]
    label_width = max(map(len, present), default=0)
    lines = []
    for label in present:
        for index, value in enumerate(values[label]):
            heading = f"{label}: " if index == 0 else ""
            line = Text().append(heading.rjust(label_width + len(": ")), style="dim")
            lines.append(line.append_text(value))
    return lines


def _page_link(page_url: str) -> Text:
    link = bead_page_url_text(page_url)
    target = re.sub(r"[\s\[\]]", lambda match: quote(match[0]), page_url)
    link.stylize(f"link {target}")
    return link


def _fit_card(card: _Card) -> str:
    """Return the fullest card under the byte budget.

    Optional parts go first, whole. Then every request shrinks alike, so one
    long block cannot crowd out another, and only then is the title cut.
    """
    dropped: list[str] = []
    full = _card_markup(card, dropped)
    if _fits(full):
        return full
    for part in _OPTIONAL_PARTS:
        if part not in card.optional:
            continue
        dropped.append(part)
        if _fits(markup := _card_markup(card, dropped)):
            return markup

    # A character is at least one byte, so a longer title cannot fit whole.
    title_chars = min(len(card.title), _SUMMARY_MAX_UTF8_BYTES)
    fitted = (
        _largest_fitting(
            lambda limit: _card_markup(card, dropped, request_limit=limit),
            _REQUEST_EXCERPT_LINES,
            _REQUEST_MAX_LINES,
        )
        or _largest_fitting(
            lambda chars: _card_markup(
                card,
                dropped,
                request_limit=_REQUEST_EXCERPT_LINES,
                title_chars=chars,
            ),
            1,
            title_chars,
        )
        or _largest_fitting(
            lambda limit: _card_markup(
                card, dropped, request_limit=limit, title_chars=1
            ),
            0,
            _REQUEST_EXCERPT_LINES,
        )
    )
    if fitted is None:
        raise ValueError("the task card exceeds the summary byte budget")
    return fitted


def _largest_fitting(render: Callable[[int], str], low: int, high: int) -> str | None:
    """Return the render for the largest size in range that fits, if any."""
    best = None
    while low <= high:
        middle = (low + high) // 2
        candidate = render(middle)
        if _fits(candidate):
            best = candidate
            low = middle + 1
        else:
            high = middle - 1
    return best


def _fits(markup: str) -> bool:
    return len(markup.encode("utf-8")) < _SUMMARY_MAX_UTF8_BYTES


def _card_markup(
    card: _Card,
    dropped: Sequence[str],
    *,
    request_limit: int = _REQUEST_MAX_LINES,
    title_chars: int | None = None,
) -> str:
    title = card.title
    omitted = list(dropped)
    if title_chars is not None and title_chars < len(title):
        title = f"{title[:title_chars].rstrip()}…"
        omitted.append("the rest of the title")
    optional = {
        name: lines for name, lines in card.optional.items() if name not in dropped
    }
    blocks: list[Iterable[Text]] = [
        (card.banner, *_title_lines(title)),
        (card.chips,) if card.chips else (),
        *(request.lines(request_limit, where=card.where) for request in card.requests),
        optional.get("notes", ()),
        optional.get("+1 evidence", ()),
        _omission_lines(omitted, card.where),
        _footer_lines(optional, card.page_url),
    ]
    lines: list[Text] = []
    for block in blocks:
        rows = [row.copy() for row in block]
        if rows and lines:
            lines.append(Text())
        lines.extend(rows)
    for line in lines:
        line.rstrip()
    return serialize_literal_lines(lines)


def _title_lines(title: str) -> list[Text]:
    if not title:
        return []
    console = summary_console(_SUMMARY_WIDTH)
    return list(
        Text(title, style="bold").wrap(console, _SUMMARY_WIDTH, overflow="fold")
    )


def _omission_lines(omitted: Sequence[str], where: str) -> list[Text]:
    if not omitted:
        return []
    *rest, last = omitted
    parts = f"{', '.join(rest)} and {last}" if rest else last
    text = Text(
        f"… {parts} omitted to fit the summary size; all {where}", style=_MUTED_STYLE
    )
    return list(text.wrap(summary_console(_SUMMARY_WIDTH), _SUMMARY_WIDTH))


if __name__ == "__main__":  # pragma: no cover - console-script convenience
    raise SystemExit(main())
