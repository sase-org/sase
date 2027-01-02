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
            "`sase standing log` shows the runs: what each one worked on, which "
            "agents did it, how it ended and why. "
            "Only a person can create, pause or resume a task. An agent's start "
            "becomes a request that a person approves."
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=(
            "examples:\n"
            "  sase standing check sase-s1\n"
            "  sase standing list -f json\n"
            "  sase standing log\n"
            "  sase standing log sase-s1\n"
            '  sase standing new refresh_docs -P sase -t "Docs match the code"\n'
            '  sase standing pause sase-s1 -r "Waiting for the release"\n'
            "  sase standing resume sase-s1\n"
            '  sase standing start sase-s1 -w "The big refactoring just landed"'
        ),
    )
    commands = parser.add_subparsers(dest="standing_subcommand")
    check = commands.add_parser(
        "check",
        help="Run the check now and print what is false",
        description=(
            "Run the job's check now, as a scheduled tick would, and print what is "
            "false. This starts no agent and changes nothing. With --observed, print "
            "what a job with runs.observe recorded instead."
        ),
    )
    _add_target(check)
    check.add_argument(
        "-o",
        "--observed",
        action="store_true",
        help="Print the comparison records of an observing job and the differences",
    )
    _add_project(check)
    listing = commands.add_parser(
        "list",
        help="Show what each standing task is doing, and which ones need you",
        description=(
            "Show one line per standing task, what needs you first. The marks are "
            "its last ten runs, newest last. Jobs without a task are listed, too. "
            "See sase standing log for the runs."
        ),
    )
    listing.add_argument(
        "-f",
        "--format",
        choices=("json", "text"),
        default="text",
        help="Output format (default: text)",
    )
    log = commands.add_parser(
        "log",
        help="Show the runs of one standing task, or what ran since yesterday",
        description=(
            "Show the runs of a standing task: what each one worked on, its agents, "
            "how it ended, and why if it wasn't fixed. Runs of today and yesterday "
            "and the newest three have all detail, other runs of the last week have "
            "one line, and older ones are counted by month. A failed run whose "
            "problem is still there never folds. Without an ID, show today and "
            "yesterday for every standing task."
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=(
            "examples:\n"
            "  sase standing log\n"
            "  sase standing log sase-s1\n"
            "  sase standing log refresh_docs -P sase -f json\n"
            "  sase standing log sase-s1 -b sase-s9\n"
            "\n"
            "See sase bead show RUN for everything about one run."
        ),
    )
    log.add_argument(
        "id",
        nargs="?",
        help="Standing task bead ID, or the job's name (default: every task)",
    )
    log.add_argument(
        "-b", "--before", metavar="RUN", help="Show only runs older than this run"
    )
    log.add_argument(
        "-f",
        "--format",
        choices=("json", "text"),
        default="text",
        help="Output format (default: text)",
    )
    log.add_argument(
        "-n",
        "--limit",
        type=int,
        default=40,
        help="The most runs to list one by one (default: 40)",
    )
    _add_project(log)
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
    start = commands.add_parser(
        "start",
        help="Start a run now, or request one from inside an agent",
        description=(
            "Check the statement and start a run if it is false. This skips the "
            "schedule, the trigger's threshold and the daily limit, but never starts "
            "a second run while one is open. Inside an agent it records a request "
            "that a person approves, and returns at once."
        ),
    )
    _add_target(start)
    _add_project(start)
    start.add_argument(
        "-w", "--why", required=True, help="Why the run should start now"
    )


def _add_target(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("id", help="Standing task bead ID, or the job's name")


def _add_project(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "-P", "--project", help="Project to use when a job checks several"
    )
