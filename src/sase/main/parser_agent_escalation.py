"""Argument parser for ``sase agent escalation``."""

from __future__ import annotations

import argparse


def register_agent_escalation_parser(
    agents_sub: argparse._SubParsersAction,
) -> None:
    """Register the read-only escalation outcomes report."""
    parser = agents_sub.add_parser(
        "escalation",
        help="Report escalation outcomes from the incident ledger",
        description=(
            "Read escalation incident outcomes grouped by trigger. Running "
            "`sase agent escalation` with no subcommand lists outcomes. "
            "The report never changes the incident ledger."
        ),
    )
    sub = parser.add_subparsers(dest="agent_escalation_subcommand")
    list_parser = sub.add_parser(
        "list",
        help="List escalation outcomes by trigger (the default)",
        description=(
            "Summarize eligible incident records by trigger within the selected "
            "time window. A bare `sase agent escalation` delegates here."
        ),
    )
    list_parser.add_argument(
        "-j", "--json", action="store_true", help="Emit a stable JSON report"
    )
    list_parser.add_argument(
        "-s",
        "--since",
        default="30d",
        metavar="DURATION",
        help=(
            "Include incidents created within DURATION: seconds or 90s / 45m / "
            "2h / 7d / 2w (default: 30d)"
        ),
    )
