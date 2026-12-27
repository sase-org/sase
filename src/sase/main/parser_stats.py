"""Argument parser definition for the ``sase stats`` command group."""

from __future__ import annotations

import argparse

from sase.completion.kinds import ValueKind, set_completion_kind
from sase.stats.registry import (
    PROJECT_REPORT_GROUPINGS,
    PROJECT_REPORT_LEGENDS,
    USAGE_REPORT_GROUPINGS,
    USAGE_REPORT_LEGENDS,
)

from ._help_format import StableInvocationHelpFormatter

_STATS_SUMMARY = "Show Admin Center Statistics views from the command line."
_PROJECT_HELP = (
    "Show the Admin Center Statistics → Projects view: what each project "
    "produced, how big its code is, and this machine's agent runs"
)
_PROJECT_DESCRIPTION = (
    "Show the Admin Center Statistics → Projects view: what each project "
    "produced (commits and committed plans, and which provider/model produced "
    "them), how big and how old its code is, and this machine's agent runs. "
    "Each run first checks every code repo's origin and fetches only the default "
    "branches that are behind; it never touches files, local branches, or the "
    "checkout. A repo that cannot be confirmed is named in the closing status "
    "line, and every commit total that includes it is marked ≥; the exit status "
    "stays 0. The last line is the runtime. "
    "Output and code facts come from each code repo's default branch and match "
    "on every machine; run facts come from this machine's run log and say so. "
    "Same loader and definitions as the TUI tab, which reads local copies "
    "without checking origin. Ranges longer than 25 hours "
    "also report commits per elapsed 24-hour day, clamped to the first commit's "
    "local day and using a one-day minimum denominator; shorter ranges hide pace. "
    "Its zero-based sparkline maps quiet days to the baseline and rising activity "
    "to taller glyphs; long ranges average into ISO weeks, months, quarters, then years, grouping years into N-year averages past the cell cap. "
    "JSON exposes pace at .data.projects[].output.pace, "
    ".data.portfolio.output.pace, and .data.projects[].repos[].output.pace; "
    "the origin check is at .freshness and the runtime at .timing."
)
_FORMAT_CHOICES = ("json", "markdown", "rich")
_GROUP_CHOICES = tuple(sorted(PROJECT_REPORT_GROUPINGS))
_USAGE_GROUP_CHOICES = tuple(sorted(USAGE_REPORT_GROUPINGS))


def register_stats_parser(subparsers: argparse._SubParsersAction) -> None:
    """Register the ``sase stats`` group and its implemented views."""
    stats_parser = subparsers.add_parser(
        "stats",
        help=_STATS_SUMMARY,
        description=(
            f"{_STATS_SUMMARY} Bare `sase stats` lists implemented views. "
            "There are no stubs."
        ),
        formatter_class=StableInvocationHelpFormatter,
        epilog=(
            "examples:\n"
            "  sase stats\n"
            "  sase stats project\n"
            "  sase stats project -p sase -r all\n"
            "  sase stats usage\n"
            "  sase stats usage -p claude -w weekly -r 30d\n"
            "  sase stats project -p sase -j | jq '.data.projects[0].models'"
        ),
    )
    stats_sub = stats_parser.add_subparsers(
        dest="stats_subcommand",
        help="Statistics views",
        metavar="{project,usage}",
    )
    _register_project_parser(stats_sub)
    _register_usage_parser(stats_sub)


def _register_project_parser(stats_sub: argparse._SubParsersAction) -> None:
    project_parser = stats_sub.add_parser(
        "project",
        help=_PROJECT_HELP,
        description=_PROJECT_DESCRIPTION,
        formatter_class=StableInvocationHelpFormatter,
        epilog=_project_epilog(),
    )
    project_parser.add_argument(
        "-D",
        "--include-disabled",
        action="store_true",
        help="Also include disabled projects when no -p is given",
    )
    fetch_group = project_parser.add_mutually_exclusive_group()
    fetch_group.add_argument(
        "-F",
        "--fetch",
        action="store_true",
        help=(
            "Fetch every code repo's default branch, even one that looks "
            "current, and wait up to 30s for each origin (default: wait up to "
            "5s, and fetch only what is behind)"
        ),
    )
    fetch_group.add_argument(
        "-N",
        "--no-fetch",
        action="store_true",
        help="Skip the origin check; count from local copies, however old",
    )
    project_parser.add_argument(
        "-f",
        "--format",
        choices=_FORMAT_CHOICES,
        default=None,
        help="Output format (default: rich)",
    )
    project_parser.add_argument(
        "-g",
        "--group-by",
        choices=_GROUP_CHOICES,
        default=None,
        help=(
            "Breakdown table, like the TUI's g key (default: project for "
            "several projects, model for one)"
        ),
    )
    project_parser.add_argument(
        "-j",
        "--json",
        action="store_true",
        help="Shorthand for --format json",
    )
    project_action = project_parser.add_argument(
        "-p",
        "--project",
        action="append",
        default=None,
        metavar="PROJECT",
        help=(
            "Project name, alias, key, or +tag; repeatable "
            "(default: every enabled project)"
        ),
    )
    set_completion_kind(project_action, ValueKind.PROJECT)
    project_parser.add_argument(
        "-r",
        "--range",
        default=None,
        metavar="RANGE",
        help=(
            "today, 24h, 7d, 30d, 90d, all, Nh/Nd/Nw, YYYY-MM, YYYY-MM-DD, "
            "or START..END (default: 7d, the TUI default)"
        ),
    )


def _register_usage_parser(stats_sub: argparse._SubParsersAction) -> None:
    usage_parser = stats_sub.add_parser(
        "usage",
        help="Show subscription allowance history and current windows",
        description=(
            "Show offline provider subscription allowance history. One -p selects "
            "a provider Drilldown; repeated -p values filter the Overview. This "
            "report never probes providers or applies the Project filter."
        ),
        formatter_class=StableInvocationHelpFormatter,
        epilog=_usage_epilog(),
    )
    usage_parser.add_argument(
        "-D",
        "--include-disabled",
        action="store_true",
        help="Also include history for providers outside current eligibility",
    )
    usage_parser.add_argument(
        "-f",
        "--format",
        choices=_FORMAT_CHOICES,
        default=None,
        help="Output format (default: rich)",
    )
    usage_parser.add_argument(
        "-g",
        "--group-by",
        choices=_USAGE_GROUP_CHOICES,
        default=None,
        help="Overview lens: weekly, session, or all windows",
    )
    usage_parser.add_argument(
        "-j",
        "--json",
        action="store_true",
        help="Shorthand for --format json",
    )
    provider_action = usage_parser.add_argument(
        "-p",
        "--provider",
        action="append",
        default=None,
        metavar="PROVIDER",
        help="Provider id; repeat to filter several providers",
    )
    set_completion_kind(provider_action, ValueKind.PROVIDER)
    usage_parser.add_argument(
        "-r",
        "--range",
        default=None,
        metavar="RANGE",
        help=(
            "today, 24h, 7d, 30d, 90d, all, Nh/Nd/Nw, YYYY-MM, YYYY-MM-DD, "
            "or START..END (default: 7d)"
        ),
    )
    usage_parser.add_argument(
        "-w",
        "--window",
        action="append",
        default=None,
        metavar="WINDOW",
        help="Window key; repeatable",
    )


def _usage_epilog() -> str:
    lines = ["definitions:"]
    lines.extend(f"  {entry.term}: {entry.meaning}" for entry in USAGE_REPORT_LEGENDS)
    lines.extend(
        [
            "",
            "examples:",
            "  sase stats usage",
            "  sase stats usage -p claude -r 30d",
            "  sase stats usage -p claude -w weekly -f markdown > usage.md",
            "  sase stats usage -j | jq '.data.providers[].windows[] | {key, current, range_stats}'",
        ]
    )
    return "\n".join(lines)


def _project_epilog() -> str:
    lines = ["definitions:"]
    lines.extend(f"  {entry.term}: {entry.meaning}" for entry in PROJECT_REPORT_LEGENDS)
    lines.extend(
        [
            "",
            "examples:",
            "  sase stats project",
            "  sase stats project -p sase -r all",
            "  sase stats project -p sase -g model -r 30d",
            "  sase stats project -p sase -g language",
            "  sase stats project -p sase -N",
            "  sase stats project -p +sase -F -f markdown > sase-stats.md",
            "  sase stats project -p sase -j | jq "
            "'.data.projects[0].models[] | {provider, model, commits, plans}'",
            "  sase stats project -p sase -j | jq "
            "'.data.projects[0].repos[] | select(.tier == \"code\") | {name, commits: .output.commits}'",
            "  sase stats project -p sase -j | jq "
            "'.data.projects[0].code.languages | sort_by(-.lines)'",
            "  sase stats project -p sase -r 30d -j | jq "
            "'.data.projects[0].output.pace | {commits_per_day, window_days}'",
            "  sase stats project -j | jq "
            "'.freshness.repos[] | select(.status == \"unconfirmed\") | {repo, reason}'",
        ]
    )
    return "\n".join(lines)


__all__ = ["register_stats_parser"]
