"""The FOLLOWERS section of human-readable bead details."""

from __future__ import annotations

from collections import Counter
from collections.abc import Iterable, Sequence

from rich.cells import cell_len

from sase.ansi_style import xterm256_foreground_style
from sase.bead.cli_detail_style import DetailPalette
from sase.bead.contribution_draft import contribute_command
from sase.bead.followers import BeadFollower, BeadFollowerView, FollowerState
from sase.core import time as core_time

_SHOWN_REFS = 4
_HIDDEN = "(hidden while you work)"

_GREEN = xterm256_foreground_style("#5FAF5F")
_RED = xterm256_foreground_style("#FF5F5F")
_YELLOW = xterm256_foreground_style("#FFAF00")
_BLUE = xterm256_foreground_style("#5FAFFF")
_GRAY = xterm256_foreground_style("#878787")

#: Glyph, color, and word in the heading's count, in the order they are counted.
_STATES: dict[FollowerState, tuple[str, str, str]] = {
    "done": ("✓", _GREEN, "done"),
    "failed": ("✗", _RED, "failed"),
    "stopped": ("■", _RED, "stopped"),
    "working": ("●", _YELLOW, "working"),
    "asking": ("?", _YELLOW, "waiting for you"),
    "elsewhere": ("●", _BLUE, "on another machine"),
    "waiting": ("○", _GRAY, "waiting"),
    "unknown": ("-", _GRAY, "unknown"),
}


def render_follower_lines(
    view: BeadFollowerView | None, *, palette: DetailPalette
) -> list[str]:
    """Render one row per follower, in launch order, and who missed a change."""
    if view is None or not view.followers:
        return []
    rows = view.followers
    counts = Counter(row.state for row in rows)
    counted = f" {palette.separator('·')} ".join(
        f"{counts[state]} {word}"
        for state, (_, _, word) in _STATES.items()
        if counts[state]
    )
    names = [_short_name(row.name, view.bead_id) for row in rows]
    # A waiting agent has no run to describe yet.
    models = [
        printable(row.model or "") if row.state != "waiting" else "" for row in rows
    ]
    times = [_elapsed(row) for row in rows]
    name_width, model_width, time_width = (
        max(map(cell_len, column)) for column in (names, models, times)
    )
    indent = " " * (4 + name_width + 3 + model_width + 2 + time_width + 3)
    lines = [
        "",
        f"{palette.section('FOLLOWERS')} ({len(rows)})   {counted}",
    ]
    for row, name, model, time in zip(rows, names, models, times, strict=True):
        glyph, color, _ = _STATES[row.state]
        lines.append(
            f"  {palette.accent(glyph, color)} "
            f"{palette.title(name)}{pad_cells(name, name_width)}   "
            f"{model}{pad_cells(model, model_width)}  "
            f"{pad_cells(time, time_width)}{time}   "
            f"{_status(row, view, palette)}".rstrip()
        )
        lines.extend(
            f"{indent}{palette.path(printable(ref))}" for ref in row.refs[:_SHOWN_REFS]
        )
        if more := len(row.refs[_SHOWN_REFS:]) + row.more_refs:
            lines.append(f"{indent}{palette.placeholder(f'+{more} more')}")
    lines.extend(_missed_lines(view, palette))
    return lines


def follower_intro(view: BeadFollowerView | None) -> str:
    """Tell a follower that it is one, who returns the bead, and what it can add."""
    if view is None or not view.viewer_follows:
        return ""
    intro = f"You follow {view.bead_id}."
    if view.owner:
        intro = f"{intro} {printable(view.owner)} returns it."
    return (
        f"{intro}\nTo say in one sentence what you did: "
        f"{contribute_command(view.bead_id)}"
    )


def _status(row: BeadFollower, view: BeadFollowerView, palette: DetailPalette) -> str:
    """Return the last column: the result, or what the agent is doing."""
    facts = []
    match row.state:
        case "done" | "failed" | "stopped" if row.results_hidden:
            facts.append(palette.placeholder(_HIDDEN))
        case "done":
            facts.append(
                printable(row.summary)
                if row.summary
                else palette.placeholder("(no summary)")
            )
        case "failed" | "stopped":
            facts.append(printable(row.reason or row.summary or row.state))
        case "waiting" if row.pending_waits:
            names = (_short_name(name, view.bead_id) for name in row.pending_waits)
            facts.append(f"waits for {', '.join(names)}")
        case "waiting":
            facts.append("waiting to start")
        case "unknown":
            facts.append(palette.placeholder("(its run record is gone)"))
        case "asking":
            facts.append("waits for your answer")
        case "working" if row.results_hidden:
            facts.append(palette.placeholder(_HIDDEN))
    if row.state in {"working", "asking"} and row.unread:
        # A waiting agent gets the changes when it starts, so it misses nothing.
        facts.append(f"has not read {_labels(row.unread, view)}")
    if row.tries > 1:
        facts.append(f"{row.tries} tries")
    return f" {palette.separator('·')} ".join(facts)


def _missed_lines(view: BeadFollowerView, palette: DetailPalette) -> list[str]:
    """Name the followers that ended without seeing a change."""
    before: dict[str, list[str]] = {}
    without: dict[str, list[str]] = {}
    for row in view.followers:
        name = _short_name(row.name, view.bead_id)
        if row.finished_before:
            before.setdefault(_labels(row.finished_before, view), []).append(name)
        if row.ended and row.unread:
            without.setdefault(_labels(row.unread, view), []).append(name)
    return [
        f"  {palette.label(f'{heading} {labels}:')} {', '.join(names)}"
        for heading, found in (
            ("Finished before", before),
            ("Finished without reading", without),
        )
        for labels, names in found.items()
    ]


def _labels(change_ids: Iterable[str], view: BeadFollowerView) -> str:
    """Join the names of changes, such as ``note 2 and the title edit``."""
    labels: Sequence[str] = list(
        dict.fromkeys(
            view.change_labels.get(change_id, "a change") for change_id in change_ids
        )
    )
    *others, last = labels
    return f"{', '.join(others)} and {last}" if others else last


def _elapsed(row: BeadFollower) -> str:
    """Return how long the agent worked, or has worked so far."""
    started = core_time.parse_local(row.started_at)
    if started is None:
        return ""
    ended = core_time.parse_local(row.finished_at)
    if ended is None and row.state not in {"working", "asking"}:
        return ""
    until = core_time.local_now() if ended is None else core_time.to_local(ended)
    elapsed = (until - core_time.to_local(started)).total_seconds()
    minutes = max(0, int(elapsed)) // 60
    if minutes < 1:
        return "<1m"
    hours, minutes = divmod(minutes, 60)
    return f"{hours}h {minutes}m" if hours else f"{minutes}m"


def _short_name(name: str, bead_id: str) -> str:
    return printable(name.removeprefix(f"{bead_id}.") or name)


def pad_cells(value: str, width: int) -> str:
    """Return the spaces that fill *value* up to *width* cells."""
    return " " * (width - cell_len(value))


def printable(text: str) -> str:
    """Keep stored text from restyling the terminal it is printed on."""
    return "".join(char for char in text if char.isprintable())


__all__ = ["follower_intro", "pad_cells", "printable", "render_follower_lines"]
