"""Arguments for inspecting a restart and continuing paused agents."""

from __future__ import annotations

import argparse


def register_reboot_parser(subparsers: argparse._SubParsersAction) -> None:
    parser = subparsers.add_parser(
        "reboot",
        help="Preview a restart, inspect recovery or resume paused agents",
        description=(
            "Preview a planned Linux restart or inspect recovery. Running sase reboot "
            "by itself only prints this help."
        ),
        allow_abbrev=False,
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=(
            "  sase reboot --dry-run\n"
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
