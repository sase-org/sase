"""Argument parser definition for the 'sase agent url' subcommand."""

from __future__ import annotations

import argparse


def register_agent_url_parser(agents_sub: argparse._SubParsersAction) -> None:
    """Register the 'sase agent url' subcommand."""
    url_parser = agents_sub.add_parser(
        "url",
        help="Print one agent's hosted page URL",
        description=(
            "Print one HTTPS URL for the agent in the project that owns the "
            "directory. Uses local metadata without checking publication. "
            "Exits nonzero with no output if the URL is unavailable."
        ),
        epilog=(
            "examples:\n"
            "  sase agent url research.9n.final\n"
            "  sase agent url research.9n.final --cwd ~/work/sase_3"
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    url_parser.add_argument(
        "-C",
        "--cwd",
        default=".",
        metavar="DIR",
        help="Resolve ownership from this directory (default: current directory)",
    )
    url_parser.add_argument(
        "name",
        metavar="NAME",
        help="Agent, session or member name (for example research.9n.final)",
    )
