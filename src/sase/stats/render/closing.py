"""Status and runtime lines that close one ``sase stats project`` run.

Only the CLI prints these. The TUI shares ``render_project_stats``, which says
how old its local copies are instead.
"""

from __future__ import annotations

from collections.abc import Sequence

from rich.console import Group, RenderableType
from rich.text import Text

from sase.stats.project.models import (
    TIMED_OUT_REASON,
    ProjectStatsFreshness,
    ProjectStatsRepoFreshness,
    ProjectStatsTiming,
)
from sase.stats.project.view import ProjectStatsView
from sase.stats.render._text import DIM, GREEN, last_checked
from sase.stats.render.context import RenderContext
from sase.stats.render.primitives import format_count, format_duration

_AMBER = "#FFAF5F"
_MAX_NAMES = 3
_NARROW_WIDTH = 80
_HINT = "Run again, or use -F to wait longer"


def render_closing(
    view: ProjectStatsView, timing: ProjectStatsTiming | None, ctx: RenderContext
) -> RenderableType:
    """Render the closing lines for a terminal, wrapping but never cutting."""
    lines: list[RenderableType] = []
    if view.freshness is not None:
        glyph, lead, details, style = _status_parts(view.freshness, ctx)
        text = Text(style=DIM if style == DIM else "")
        text.append(f"{glyph} {lead}" if glyph else lead, style=style)
        for detail in details:
            text.append(f" · {detail}")
        lines.append(text)
        if _wants_hint(view.freshness):
            lines.append(Text(f"  {_HINT}", style=DIM))
    if timing is not None:
        lines.append(
            Text(_timing_line(timing, brief=ctx.width < _NARROW_WIDTH), style=DIM)
        )
    return Group(*lines)


def closing_lines(
    view: ProjectStatsView, timing: ProjectStatsTiming | None, ctx: RenderContext
) -> list[str]:
    """Return the same lines as plain text, one string per line."""
    lines: list[str] = []
    if view.freshness is not None:
        glyph, lead, details, _style = _status_parts(view.freshness, ctx)
        lead = f"{glyph} {lead}" if glyph else lead
        lines.append(" · ".join([lead, *details]))
        if _wants_hint(view.freshness):
            lines.append(_HINT)
    if timing is not None:
        # A document has no terminal width, so every part stays.
        lines.append(_timing_line(timing, brief=False))
    return lines


def _status_parts(
    freshness: ProjectStatsFreshness, ctx: RenderContext
) -> tuple[str, str, list[str], str]:
    """Return the glyph, the lead words, the details, and the lead's style."""
    ok, warning = ("✓", "⚠") if ctx.unicode else ("OK", "!")
    if freshness.status == "skipped":
        return "", "Not checked (-N)", [_local_copies(freshness.repos, ctx)], DIM
    if freshness.status == "offline":
        details = [_local_copies(freshness.unconfirmed, ctx)]
        return warning, "Offline", details, _AMBER
    if freshness.status == "partial":
        failed = freshness.unconfirmed
        details = [_failures(failed)]
        age = last_checked((repo.last_checked_at for repo in failed), ctx)
        if age:
            details.append(age)
        return warning, "Commit counts may be low", details, _AMBER
    checked = [
        repo for repo in freshness.repos if repo.status in {"current", "updated"}
    ]
    if not checked:
        return ok, "No repos to check against origin", [], GREEN
    noun = "repo" if len(checked) == 1 else "repos"
    details = [f"{format_count(len(checked))} {noun} checked"]
    updated = [repo.repo for repo in checked if repo.status == "updated"]
    if updated:
        details.append(f"new commits in {_names(updated)}")
    return ok, "Commits match origin", details, GREEN


def _local_copies(
    repos: Sequence[ProjectStatsRepoFreshness], ctx: RenderContext
) -> str:
    age = last_checked((repo.last_checked_at for repo in repos), ctx)
    text = "counts come from local copies"
    return f"{text}, {age}" if age else text


def _failures(failed: Sequence[ProjectStatsRepoFreshness]) -> str:
    if len(failed) == 1:
        return f"{failed[0].repo} not checked ({failed[0].reason})"
    names = _names([f"{repo.repo} ({repo.reason})" for repo in failed])
    return f"{format_count(len(failed))} repos not checked: {names}"


def _names(names: Sequence[str]) -> str:
    shown = list(names[:_MAX_NAMES])
    if len(names) > _MAX_NAMES:
        shown.append(f"+{len(names) - _MAX_NAMES} more")
    return ", ".join(shown)


def _wants_hint(freshness: ProjectStatsFreshness) -> bool:
    """Only a slow answer is helped by the longer wait that ``-F`` allows."""
    return (
        freshness.status == "partial"
        and freshness.mode != "fetch"
        and any(repo.reason == TIMED_OUT_REASON for repo in freshness.unconfirmed)
    )


def _timing_line(timing: ProjectStatsTiming, *, brief: bool) -> str:
    parts = [f"Took {_duration(timing.total_tenths)}"]
    if not brief:
        parts.append(f"setup {_duration(timing.setup_tenths)}")
        if timing.check_tenths is not None:
            parts.append(f"check {_duration(timing.check_tenths)}")
        parts.append(f"measure {_duration(timing.measure_tenths)}")
    return " · ".join(parts)


def _duration(tenths: int) -> str:
    """Keep one decimal below a minute, where ``format_duration`` drops it."""
    seconds = tenths / 10
    return f"{seconds:.1f}s" if seconds < 60 else format_duration(seconds)


__all__ = ["closing_lines", "render_closing"]
