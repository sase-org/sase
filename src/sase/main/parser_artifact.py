"""Argument parser definition for the ``sase artifact`` command group.

The subcommand parsers live in ``parser_artifact_link.py`` (typed links),
``parser_artifact_query.py`` (lookup and inspection),
``parser_artifact_retention.py`` (pruning, reclaim, and trash), and
``parser_artifact_store.py`` (creation, index health, and statistics). This
module owns the group parser and registers every subcommand in help order.
"""

from __future__ import annotations

import argparse

from sase.completion.compat import set_completion_compat_aliases
from sase.main.parser_artifact_link import register_artifact_link_parser
from sase.main.parser_artifact_query import (
    register_artifact_list_parser,
    register_artifact_open_parser,
    register_artifact_pane_parser,
    register_artifact_path_parser,
    register_artifact_read_parser,
    register_artifact_resolve_parser,
    register_artifact_show_parser,
)
from sase.main.parser_artifact_retention import (
    register_artifact_prune_parser,
    register_artifact_prune_runs_parser,
    register_artifact_reclaim_parser,
    register_artifact_trash_parser,
)
from sase.main.parser_artifact_store import (
    register_artifact_create_parser,
    register_artifact_doctor_parser,
    register_artifact_stats_parser,
)

__all__ = ["register_artifact_parser"]


def register_artifact_parser(subparsers: argparse._SubParsersAction) -> None:
    """Register canonical ``artifact`` and compatibility ``artifact-file``."""

    artifact_parser = subparsers.add_parser(
        "artifact",
        aliases=["artifact-file"],
        help="Create, discover, inspect, resolve, open, and repair artifacts",
        description=(
            "Create, discover, inspect, resolve, open, and repair indexed "
            "artifacts.\n\n"
            "Bare `sase artifact` defaults to `sase artifact list`. "
            "`sase artifact link` writes typed edges; `sase artifact read` "
            "prints an artifact and records the read. Canonical prompt "
            "archives live in the agents sidecar and are inspected with "
            "`sase agent prompts`."
        ),
        epilog=(
            "examples:\n"
            "  sase artifact\n"
            "  sase artifact list --kind image --project sase\n"
            "  sase artifact link add plan:a.md related plan:b.md "
            '"shares a root cause"\n'
            "  sase artifact link list plan:a.md\n"
            '  sase artifact read plan:a.md "Need the design of record"\n'
            "  sase artifact prune --keep-generations 3\n"
            "  sase artifact prune-runs --keep-recent-months 2\n"
            "  sase artifact reclaim\n"
            "  sase artifact pane show stitches\n"
            "  sase artifact pane show ref:plan --json\n"
            "  sase artifact show file:explicit:0123456789abcdef01234567\n"
            "  sase artifact trash\n"
            "  sase artifact path plan:202607/example.md\n"
            "  sase agent prompts validate\n"
            "  sase artifact-file create --path report.md"
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    set_completion_compat_aliases(artifact_parser, "artifact-file")
    artifact_subparsers = artifact_parser.add_subparsers(
        dest="artifact_subcommand",
        help="Artifact subcommands",
    )

    register_artifact_create_parser(artifact_subparsers)
    register_artifact_doctor_parser(artifact_subparsers)
    register_artifact_link_parser(artifact_subparsers)
    register_artifact_list_parser(artifact_subparsers)
    register_artifact_open_parser(artifact_subparsers)
    register_artifact_pane_parser(artifact_subparsers)
    register_artifact_path_parser(artifact_subparsers)
    register_artifact_prune_parser(artifact_subparsers)
    register_artifact_prune_runs_parser(artifact_subparsers)
    register_artifact_read_parser(artifact_subparsers)
    register_artifact_reclaim_parser(artifact_subparsers)
    register_artifact_resolve_parser(artifact_subparsers)
    register_artifact_show_parser(artifact_subparsers)
    register_artifact_stats_parser(artifact_subparsers)
    register_artifact_trash_parser(artifact_subparsers)
