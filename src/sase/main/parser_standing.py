"""Command-line arguments for standing tasks."""

from __future__ import annotations

import argparse


def register_standing_parser(subparsers: argparse._SubParsersAction) -> None:
    parser = subparsers.add_parser(
        "standing",
        help="Inspect and manage standing tasks across enabled projects",
        description=(
            "A standing task names a statement a scheduled job checks. "
            "With no subcommand, `sase standing` defaults to `sase standing list`. "
            "Only a person can create, pause or resume a task."
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=(
            "examples:\n"
            "  sase standing list -f json\n"
            '  sase standing new refresh_docs -P sase -t "Docs match the code"\n'
            '  sase standing pause sase-s1 -r "Waiting for the release"\n'
            "  sase standing resume sase-s1"
        ),
    )
    commands = parser.add_subparsers(dest="standing_subcommand")
    listing = commands.add_parser(
        "list", help="Show standing tasks, missing tasks and local check results"
    )
    listing.add_argument(
        "-f",
        "--format",
        choices=("json", "text"),
        default="text",
        help="Output format (default: text)",
    )
    new = commands.add_parser(
        "new",
        help="Create or reopen a configured job's standing task",
        description=(
            "Pick an enabled job with a standing key, review its last local check, "
            "then confirm. If that key was closed, reopen the same task."
        ),
    )
    new.add_argument(
        "job", nargs="?", help="Job name or routine/job (prompt if omitted)"
    )
    new.add_argument("-P", "--project", help="Limit choices to this enabled project")
    new.add_argument("-t", "--title", help="Statement to keep true (prompt if omitted)")
    new.add_argument(
        "-y",
        "--yes",
        action="store_true",
        help="Confirm creation or reopening without prompting",
    )
    pause = commands.add_parser("pause", help="Pause new runs and record why")
    pause.add_argument("id", help="Standing task bead ID")
    pause.add_argument(
        "-r", "--reason", default="Paused by user", help="Reason shown while paused"
    )
    resume = commands.add_parser(
        "resume", help="Resume checks and reset accumulated misses"
    )
    resume.add_argument("id", help="Standing task bead ID")
