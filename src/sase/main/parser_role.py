"""Argument parser definition for the ``sase role`` CLI subcommand."""

from __future__ import annotations

import argparse


def register_role_parser(subparsers: argparse._SubParsersAction) -> None:
    """Register the ``sase role`` subcommand parser."""
    role_parser = subparsers.add_parser(
        "role",
        help="Show agent roles, or ask for one before heavy work",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        description=(
            "Show the roles that agents of a project can have. A role sets how "
            "many capacity units an agent holds (its weight) and the limit it "
            "must fit under to start (its capacity). An agent that is about to run "
            "something heavy asks for a role with `sase role request`.\n"
            "\n"
            "With no subcommand, `sase role` defaults to `sase role list`."
        ),
        epilog=(
            "examples:\n"
            "  sase role                     # same as `sase role list`\n"
            "  sase role list -p sase        # another project's roles\n"
            "  sase role list -j             # machine-readable JSON\n"
            "  sase role request worker 'Run cargo test to confirm the claim race'"
        ),
    )
    role_sub = role_parser.add_subparsers(
        dest="role_subcommand",
        help="Role subcommands",
        metavar="{list,request}",
    )
    list_parser = role_sub.add_parser(
        "list",
        help="List each role's weight and capacity, and where they are set",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        description=(
            "List each role's description, weight and capacity, with the file "
            "that sets each value. Capacity also shows the units it comes to on "
            "this machine.\n"
            "\n"
            "Each value comes from your config, then the project's own, then "
            "what the project inherits from its parent, then the built-in role. A value set nowhere comes from the `default` role."
        ),
        epilog=(
            "examples:\n"
            "  sase role list\n"
            "  sase role list -p sase\n"
            "  sase role list -p sase -j"
        ),
    )
    list_parser.add_argument(
        "-j", "--json", action="store_true", help="Emit machine-readable JSON"
    )
    list_parser.add_argument(
        "-p",
        "--project",
        metavar="PROJECT",
        help="Project name or alias (default: the project of this directory)",
    )
    request_parser = role_sub.add_parser(
        "request",
        help="Ask for a role's units for the rest of this turn",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        description=(
            "Run this from inside an agent, right before a build, a test suite, or "
            "another long CPU-heavy command, and follow the reply."
        ),
        epilog=(
            "replies:\n"
            "  Granted         you hold the units until this turn ends, so keep going\n"
            "  Staged          no room yet; finish this turn without the command, and\n"
            "                  the next turn starts by itself when the units are free\n"
            "  Already enough  you hold that much already, so keep going\n"
            "  Refused         the reason; carry on, and keep the command small\n"
            "\n"
            "Only Refused exits with an error. A request may use the whole machine,\n"
            "whatever limit the role has when it starts on its own.\n"
            "\n"
            "example:\n"
            "  sase role request worker 'Run cargo test to confirm the claim race, "
            "then finish the plan'"
        ),
    )
    request_parser.add_argument(
        "role", metavar="ROLE", help="Role to ask for, such as worker"
    )
    request_parser.add_argument(
        "reason",
        metavar="REASON",
        help=(
            "What you will run and why. People see it, and it is the next turn's "
            "instruction if there is no room yet"
        ),
    )
    request_parser.add_argument(
        "-j", "--json", action="store_true", help="Print the reply as JSON"
    )


__all__ = ["register_role_parser"]
