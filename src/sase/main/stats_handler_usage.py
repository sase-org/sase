"""Handler for the offline ``sase stats usage`` report."""

from __future__ import annotations

import argparse
import json
import shlex
import sys
from collections.abc import Sequence
from datetime import datetime

from rich.console import Console

from sase.stats.envelope import stats_runtime_versions, usage_stats_envelope
from sase.stats.ranges import DEFAULT_PRESET, PRESET_ORDER, parse_stats_range
from sase.stats.registry import DEFAULT_USAGE_GROUP_BY, UsageGroupBy
from sase.stats.render import (
    RenderContext,
    render_usage_stats,
    render_usage_stats_markdown,
)
from sase.stats.usage.loader import load_usage_stats
from sase.stats.usage.models import (
    UsageStatsQuery,
    UsageStatsUnavailableError,
    UsageStatsUsageError,
)

_USAGE_PREFIX = "sase stats usage"


def handle_stats_usage(
    args: argparse.Namespace,
    *,
    argv: Sequence[str] | None = None,
) -> int:
    """Load and render a strictly offline provider allowance report."""
    try:
        output_format = _resolve_format(args)
    except UsageStatsUsageError as exc:
        return _usage_error(str(exc))
    range_text = args.range or DEFAULT_PRESET
    try:
        stats_range = parse_stats_range(range_text)
    except ValueError as exc:
        return _usage_error(str(exc))

    providers = tuple(args.provider or ())
    group_by = args.group_by or DEFAULT_USAGE_GROUP_BY
    query = UsageStatsQuery(
        range=stats_range,
        preset=range_text if range_text in PRESET_ORDER else None,
        providers=providers,
        windows=tuple(args.window or ()),
        group_by=group_by,
        include_disabled=bool(args.include_disabled),
        drilldown_provider=providers[0] if len(providers) == 1 else None,
    )
    try:
        view = load_usage_stats(query)
    except UsageStatsUsageError as exc:
        return _usage_error(str(exc))
    except UsageStatsUnavailableError as exc:
        print(f"{_USAGE_PREFIX}: {exc}", file=sys.stderr)
        return 1
    except Exception as exc:
        # Bindings and local stores are an availability boundary for this
        # strictly offline command; keep diagnostics on stderr and exit 1.
        print(f"{_USAGE_PREFIX}: {exc}", file=sys.stderr)
        return 1
    return _render(view, output_format, argv=argv)


def _resolve_format(args: argparse.Namespace) -> str:
    json_flag = bool(args.json)
    output_format = args.format
    if json_flag and output_format is not None and output_format != "json":
        raise UsageStatsUsageError(
            "-j/--json cannot be combined with a non-JSON --format"
        )
    if json_flag or output_format == "json":
        return "json"
    return str(output_format or "rich")


def _render(view: object, output_format: str, *, argv: Sequence[str] | None) -> int:
    if output_format == "json":
        print(json.dumps(usage_stats_envelope(view), indent=2))
        return 0
    from sase.stats.usage.models import UsageStatsView

    assert isinstance(view, UsageStatsView)
    console = Console()
    try:
        generated = datetime.fromisoformat(view.generated_at)
    except ValueError:
        generated = None
    ctx = RenderContext.from_console(
        console,
        now=generated,
        machine=view.machine,
    )
    if output_format == "markdown":
        command_line = "sase " + shlex.join(
            list(argv if argv is not None else sys.argv[1:])
        )
        versions = stats_runtime_versions()
        markdown = render_usage_stats_markdown(
            view,
            command_line=command_line,
            versions={
                "sase": str(versions["sase"]),
                "sase_core": str(versions["sase_core"]),
            },
            ctx=ctx,
        )
        sys.stdout.write(markdown)
        return 0
    console.print(render_usage_stats(view, ctx))
    return 0


def _usage_error(message: str) -> int:
    print(f"{_USAGE_PREFIX}: {message}", file=sys.stderr)
    return 2


__all__ = ["handle_stats_usage"]
