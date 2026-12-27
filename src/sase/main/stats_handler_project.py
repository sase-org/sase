"""Handler for ``sase stats project``."""

from __future__ import annotations

import argparse
import json
import shlex
import sys
import threading
import time
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from datetime import datetime
from typing import Any

from rich.console import Console

from sase.stats.envelope import project_stats_envelope, stats_runtime_versions
from sase.stats.project import (
    ProjectStatsQuery,
    ProjectStatsUnavailableError,
    ProjectStatsUsageError,
    load_project_stats,
    prepare_project_stats,
)
from sase.stats.project.models import ProjectStatsRefreshMode, ProjectStatsTiming
from sase.stats.project.query import ProjectStatsGrouping
from sase.stats.project.refresh import (
    confirm_project_refresh,
    refresh_project_repos,
)
from sase.stats.project.view import ProjectStatsView
from sase.stats.ranges import DEFAULT_PRESET, PRESET_ORDER, parse_stats_range
from sase.stats.render import (
    RenderContext,
    render_project_stats,
    render_project_stats_markdown,
)
from sase.stats.render.closing import render_closing

_SPINNER_DELAY_SECONDS = 1.5
_USAGE_PREFIX = "sase stats project"


class _RunClock:
    """Split one run into setup, check, and measure on a single clock."""

    def __init__(self, started_ns: int | None) -> None:
        now = time.perf_counter_ns()
        self._started_ns = now if started_ns is None else started_ns
        self._setup_end = 0.0
        self._check_end: float | None = None

    def end_setup(self) -> None:
        self._setup_end = self._elapsed()

    def end_check(self) -> None:
        self._check_end = self._elapsed()

    def timing(self) -> ProjectStatsTiming:
        """Close the run now; everything after the check counts as measuring."""
        return ProjectStatsTiming.from_offsets(
            setup_end=self._setup_end,
            check_end=self._check_end,
            total=self._elapsed(),
        )

    def _elapsed(self) -> float:
        return (time.perf_counter_ns() - self._started_ns) / 1e9


def handle_stats_project(
    args: argparse.Namespace,
    *,
    argv: Sequence[str] | None = None,
    started_ns: int | None = None,
) -> int:
    """Check origin, load, and render the Projects report.

    ``started_ns`` is the launch stamp on the ``perf_counter_ns`` clock, so the
    printed runtime includes the startup the user also waited for.
    """
    clock = _RunClock(started_ns)
    try:
        output_format = _resolve_format(args)
    except ProjectStatsUsageError as exc:
        return _usage_error(str(exc))
    range_text = args.range or DEFAULT_PRESET
    try:
        stats_range = parse_stats_range(range_text)
    except ValueError as exc:
        return _usage_error(str(exc))
    grouping = args.group_by
    query = ProjectStatsQuery(
        range=stats_range,
        project_refs=tuple(args.project or ()),
        preset=range_text if range_text in PRESET_ORDER else None,
        include_disabled=bool(args.include_disabled),
        group_by=grouping,
    )
    mode: ProjectStatsRefreshMode = (
        "fetch" if args.fetch else "skip" if args.no_fetch else "check"
    )
    try:
        with _spinner() as spinner:
            view = _load_view(query, mode, clock, spinner)
    except ProjectStatsUsageError as exc:
        return _usage_error(str(exc))
    except ProjectStatsUnavailableError as exc:
        print(f"{_USAGE_PREFIX}: {exc}", file=sys.stderr)
        return 1
    return _render(view, output_format, grouping, clock, argv=argv)


def _resolve_format(args: argparse.Namespace) -> str:
    json_flag = bool(args.json)
    fmt = args.format
    if json_flag and fmt is not None and fmt != "json":
        raise ProjectStatsUsageError(
            "-j/--json cannot be combined with a non-JSON --format"
        )
    if json_flag or fmt == "json":
        return "json"
    if fmt is None:
        return "rich"
    return str(fmt)


def _load_view(
    query: ProjectStatsQuery,
    mode: ProjectStatsRefreshMode,
    clock: _RunClock,
    spinner: _Spinner,
) -> ProjectStatsView:
    """Resolve repos once, bring them level with origin, then measure them."""
    spinner.update("Finding projects and repos")
    request = prepare_project_stats(query)
    clock.end_setup()
    refresh = refresh_project_repos(
        request,
        mode,
        on_progress=lambda total, done: spinner.update(
            f"Checking {_counted(total, 'repo')} · {done} done"
        ),
    )
    if mode != "skip":
        clock.end_check()
    # Disabled projects are measured only if core finds runs for them.
    projects = [
        project
        for project in request.data["projects"]
        if project["selection"] == "always"
    ]
    spinner.update(f"Measuring {_counted(len(projects), 'project')}")
    view = load_project_stats(query, request=refresh.request)
    return confirm_project_refresh(view, refresh)


def _counted(count: int, noun: str) -> str:
    return f"{count} {noun}" if count == 1 else f"{count} {noun}s"


class _Spinner:
    """A delayed stderr status line; silent when stderr is not a terminal."""

    def __init__(self, console: Console) -> None:
        self._console = console
        self._lock = threading.Lock()
        self._text = ""
        self._status: Any = None
        self._done = False

    def update(self, text: str) -> None:
        with self._lock:
            self._text = text
            if self._status is not None:
                self._status.update(text)

    def start(self) -> None:
        with self._lock:
            if self._done:
                return
            self._status = self._console.status(self._text, spinner="dots")
            self._status.start()

    def stop(self) -> None:
        with self._lock:
            self._done = True
            if self._status is not None:
                self._status.stop()
                self._status = None


@contextmanager
def _spinner() -> Iterator[_Spinner]:
    console = Console(file=sys.stderr, stderr=True, highlight=False)
    spinner = _Spinner(console)
    if not console.is_terminal:
        yield spinner
        return
    timer = threading.Timer(_SPINNER_DELAY_SECONDS, spinner.start)
    timer.daemon = True
    timer.start()
    try:
        yield spinner
    finally:
        timer.cancel()
        spinner.stop()


def _render(
    view: ProjectStatsView,
    output_format: str,
    grouping: ProjectStatsGrouping | None,
    clock: _RunClock,
    *,
    argv: Sequence[str] | None,
) -> int:
    if output_format == "json":
        print(json.dumps(project_stats_envelope(view, clock.timing()), indent=2))
        return 0
    console = Console()
    generated = datetime.fromisoformat(view.generated_at)
    ctx = RenderContext.from_console(console, now=generated, machine=view.machine)
    if output_format == "markdown":
        command_line = "sase " + shlex.join(
            list(argv if argv is not None else sys.argv[1:])
        )
        versions = stats_runtime_versions(view)
        markdown = render_project_stats_markdown(
            view,
            grouping,
            command_line=command_line,
            versions={
                "sase": str(versions["sase"]),
                "sase_core": str(versions["sase_core"]),
            },
            ctx=ctx,
            timing=clock.timing(),
        )
        sys.stdout.write(markdown)
        if not markdown.endswith("\n"):
            sys.stdout.write("\n")
        return 0
    console.print(render_project_stats(view, grouping, ctx))
    # Stop the clock after the report, so the runtime includes drawing it.
    console.print()
    console.print(render_closing(view, clock.timing(), ctx))
    return 0


def _usage_error(message: str) -> int:
    print(f"{_USAGE_PREFIX}: {message}", file=sys.stderr)
    return 2


__all__ = ["handle_stats_project"]
