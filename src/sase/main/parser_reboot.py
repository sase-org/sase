"""Arguments for planned Linux restarts and post-reboot recovery."""

from __future__ import annotations

import argparse


def register_reboot_parser(subparsers: argparse._SubParsersAction) -> None:
    parser = subparsers.add_parser(
        "reboot",
        help="Restart this machine safely, check status or resume pauses",
        description=(
            "Preview live work on this Linux machine, pause working agents in "
            "place after sudo authentication, and restart once they are saved. "
            "Press Esc or Ctrl-C before the final order to call off the restart "
            "and continue paused agents."
        ),
        allow_abbrev=False,
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=(
            "exit codes:\n"
            "  0    restarted, or --dry-run preview has no blockers\n"
            "  1    refused, failed cleanly, or --dry-run found blockers\n"
            "  2    invalid arguments\n"
            "  3    canceled or failed with recovery still in progress\n"
            "  130  declined or canceled cleanly\n\n"
            "examples:\n"
            "  sase reboot\n"
            "  sase reboot --dry-run\n"
            "  sase reboot --wait 30m\n"
            "  sase reboot --yes\n"
            "  sase reboot status [-j]\n"
            "  sase reboot resume NAME\n"
            "  sase reboot resume --all"
        ),
    )
    parser.set_defaults(_reboot_parser=parser)
    parser.add_argument(
        "-n",
        "--dry-run",
        action="store_true",
        help=(
            "Check startup at boot and show which local agents would return or "
            "need attention, without pausing work or restarting the machine"
        ),
    )
    parser.add_argument(
        "-w",
        "--wait",
        default=None,
        metavar="DURATION",
        help="Give working agents DURATION to finish first, e.g. 30m",
    )
    parser.add_argument(
        "-y",
        "--yes",
        action="store_true",
        help="Skip only the initial preview confirmation",
    )
    commands = parser.add_subparsers(dest="reboot_subcommand")
    resume = commands.add_parser(
        "resume",
        help="Continue one paused agent or all eligible agents in place",
        description=(
            "Request a new turn in each paused agent's existing workspace. "
            "Check sase reboot status for unsaved work and interrupted commits "
            "first. Recovery retries deferred requests when the machine is ready."
        ),
        allow_abbrev=False,
    )
    target = resume.add_mutually_exclusive_group(required=True)
    target.add_argument(
        "name",
        nargs="?",
        metavar="NAME",
        help="Exact local name from sase reboot status",
    )
    target.add_argument(
        "-a",
        "--all",
        action="store_true",
        help="Request each eligible reboot pause once",
    )
    status = commands.add_parser(
        "status",
        help="Show the latest restart and outstanding pauses",
        description=(
            "Read the last recorded restart, including settled and carried pauses, "
            "without starting agents or changing recovery state."
        ),
    )
    status.add_argument(
        "-j", "--json", action="store_true", help="Print machine-readable JSON"
    )
