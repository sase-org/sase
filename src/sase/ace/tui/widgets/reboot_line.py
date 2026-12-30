"""The single, responsive restart notice above the Agents panels."""

from __future__ import annotations

from typing import Any

from rich.cells import cell_len
from rich.text import Text
from textual.widget import Widget

from sase.core.time import local_now, parse_local
from sase.reboot.summary import RestartSummary

from .._app_watchers_footprint import note_picker_command
from ..keymaps.display import leader_key_display


def restart_time(booted_at: float | None) -> str:
    """The clock time today, with the date on any other day."""
    boot = parse_local(booted_at)
    if boot is None:
        return ""
    fmt = "%H:%M" if boot.date() == local_now().date() else "%Y-%m-%d %H:%M"
    return boot.strftime(fmt)


def restart_headline(summary: RestartSummary) -> str:
    match summary.kind:
        case "error":
            return "Cannot read the restart record · sase reboot status"
        case "none":
            return "No restart recorded on this machine."
        case "planned":
            return f"{summary.host} is about to restart"
        case "called_off":
            return f"Reboot of {summary.host} was called off"
    return f"{summary.host} restarted {restart_time(summary.booted_at)}".rstrip()


def _restart_line(summary: RestartSummary, key: str, width: int) -> Text:
    """Reserve the action and urgent count first, then fit progress between."""
    if not summary.visible:
        return Text()
    headline = restart_headline(summary)
    middle = []
    urgent = ""
    if summary.kind in {"returning", "called_off"}:
        called_off = summary.kind == "called_off"
        if summary.total or not called_off:
            verb = "continued" if called_off else "back"
            middle.append(f"{summary.back} of {summary.total} {verb}")
        if summary.starting and not called_off:
            middle.append(f"{summary.starting} starting")
        if summary.paused:
            middle.append(f"{summary.paused} paused")
        if summary.looking:
            middle.append("still looking")
        if summary.needs_you:
            urgent = f" · {summary.needs_you} needs you"
    hint = f"{key} Details"
    if cell_len(f"⏻ {summary.host}{urgent}  {hint}") > width:
        hint = key
    available = width - cell_len(f"⏻ {urgent}  {hint}")
    if summary.kind == "called_off" and cell_len(headline) > available:
        headline = f"{summary.host} · called off"
    title = Text(headline, style="bold")
    # Rich needs a cell for the ellipsis. The width is 0 before the first layout.
    title.truncate(max(1, available), overflow="ellipsis")
    result = Text("⏻ ", no_wrap=True)
    result.append(title)
    remaining = available - title.cell_len
    # Once a cancellation is settled its reason matters more than totals.
    reason = Text()
    if (
        summary.kind == "called_off"
        and summary.finished
        and summary.note
        and remaining > 6
    ):
        reason.append(f" · {summary.note}")
        reason.truncate(remaining, overflow="ellipsis")
        remaining -= reason.cell_len
    progress = ""
    for part in reversed(middle):
        if cell_len(part) + 3 <= remaining:
            progress = f" · {part}" + progress
            remaining -= cell_len(part) + 3
    result.append(progress)
    result.append(reason)
    result.append(urgent, style="bold yellow")
    result.append(" " * max(2, width - result.cell_len - cell_len(hint)))
    result.append(hint, style="bold underline")
    return result


class RebootLine(Widget):
    DEFAULT_CSS = """
    RebootLine {
        display: none;
        height: 1;
        width: 100%;
        background: $primary 20%;
        color: $text;
    }
    RebootLine:hover { background: $primary 35%; }
    """

    summary = RestartSummary("none")

    def show_summary(self, summary: RestartSummary) -> None:
        self.summary = summary
        self.display = summary.visible
        self.refresh()

    def render(self) -> Text:
        app: Any = self.app
        key = leader_key_display(app._keymap_registry, "reboot_details")
        return _restart_line(self.summary, key, self.content_size.width)

    def on_click(self) -> None:
        app: Any = self.app
        note_picker_command(app, "leader.reboot_details")
        app.action_show_reboot_details()
