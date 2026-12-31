"""Argument parser definition for the ``sase role`` CLI subcommand."""

from __future__ import annotations

import argparse


def register_role_parser(subparsers: argparse._SubParsersAction) -> None:
    """Register the ``sase role`` subcommand parser."""
    role_parser = subparsers.add_parser(
        "role",
        help="Show the agent roles of a project",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        description=(
            "Show the roles that agents of a project can have. A role sets how "
            "many capacity units an agent holds (its weight) and the limit it "
            "must fit under to start (its capacity).\n"
            "\n"
            "With no subcommand, `sase role` defaults to `sase role list`."
        ),
        epilog=(
            "examples:\n"
            "  sase role                     # same as `sase role list`\n"
            "  sase role list -p sase        # another project's roles\n"
            "  sase role list -j             # machine-readable JSON"
        ),
    )
    role_sub = role_parser.add_subparsers(
        dest="role_subcommand",
        help="Role subcommands",
        metavar="{list}",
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
            "Each value comes from your config, then the project's, then the "
            "built-in role. A value set nowhere comes from the `default` role."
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


__all__ = ["register_role_parser"]
