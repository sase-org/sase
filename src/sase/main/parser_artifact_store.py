"""Store and index argument parser definitions for ``sase artifact``."""

from __future__ import annotations

import argparse

from sase.core.artifact_file_types import ARTIFACT_FILE_KINDS
from sase.main.parser_bead import nonnegative_int

__all__ = [
    "register_artifact_create_parser",
    "register_artifact_doctor_parser",
    "register_artifact_stats_parser",
]


def register_artifact_create_parser(
    artifact_subparsers: argparse._SubParsersAction,
) -> None:
    """Register ``sase artifact create``."""
    create_parser = artifact_subparsers.add_parser(
        "create",
        help="Store a file as an explicit artifact for the current agent",
        description=(
            "Store a file as an explicit artifact for the current agent.\n\n"
            "On success prints:\n"
            "  id: <explicit id>\n"
            "  source: <absolute source path>\n"
            "  path: <stored snapshot path>\n"
            "  ref: file:<explicit id>\n"
            "  var: artifacts[<index>]\n"
            "  bead: <id> (only with --bead)\n\n"
            "The artifact is also recorded in the agent's `artifacts` output\n"
            "variable (shown in the Agents tab OUTPUT VARIABLES section,\n"
            "readable with `sase var get` from inside the agent and by later\n"
            'agents as `{{ agents["<name>"].artifacts }}`). Re-registering\n'
            "the same label and source replaces that entry with the newer\n"
            "snapshot.\n\n"
            "When the source sits in a checkout the host will not commit,\n"
            "the artifact still registers and one stderr warning names the fix."
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    create_parser.add_argument(
        "-b",
        "--bead",
        nargs="?",
        const="",
        default=None,
        metavar="ID",
        help=(
            "Attach the new file: reference to a bead "
            "(default when bare: the agent's SASE_BEAD_ID bead)"
        ),
    )
    create_parser.add_argument(
        "-k",
        "--kind",
        choices=ARTIFACT_FILE_KINDS,
        default=None,
        help="Artifact kind (default: infer from the file extension)",
    )
    create_parser.add_argument(
        "-l",
        "--label",
        default=None,
        help="Display label (default: source file name)",
    )
    create_parser.add_argument(
        "-m",
        "--move",
        action="store_true",
        help="Remove the source file after storing it (default: copy)",
    )
    create_parser.add_argument(
        "-p",
        "--path",
        required=True,
        help="Source file to copy into durable artifact storage",
    )


def register_artifact_doctor_parser(
    artifact_subparsers: argparse._SubParsersAction,
) -> None:
    """Register ``sase artifact doctor``."""
    doctor_parser = artifact_subparsers.add_parser(
        "doctor",
        help="Inspect, repair, and verify the artifact index",
        description=(
            "Inspect, repair, and verify the artifact index. Exits 1 when the\n"
            "index is unhealthy.\n\n"
            "Byte-free version-control-backed rows are healthy, not missing:\n"
            "  VCS reference rows          how many rows carry provenance\n"
            "                              instead of stored bytes\n"
            "  Incomplete VCS provenance   rows with a partial vcs_repo /\n"
            "                              vcs_sha / vcs_relpath triple\n"
            "  Unresolvable VCS references rows --verify could not\n"
            "                              materialize from any checkout\n\n"
            "Also reports dangling link rows, stale Links tables, missing\n"
            "companions, and rendered blocks whose links/ JSON is not in\n"
            "HEAD. --fix rebuilds the aggregate and re-renders existing Links\n"
            "tables, hyperlinks included, from durable rows; it never parses\n"
            "Markdown for state."
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    doctor_parser.add_argument(
        "-f",
        "--fix",
        action="store_true",
        help=(
            "Backfill missing enrichment fields, then re-render existing Links "
            "tables and their hyperlinks from durable rows"
        ),
    )
    doctor_parser.add_argument(
        "-v",
        "--verify",
        action="store_true",
        help=(
            "Re-hash live stored files and materialize VCS-backed rows to "
            "verify recorded digests"
        ),
    )


def register_artifact_stats_parser(
    artifact_subparsers: argparse._SubParsersAction,
) -> None:
    """Register ``sase artifact stats``."""
    stats_parser = artifact_subparsers.add_parser(
        "stats",
        help="Report artifact-store economics and default retention selection",
        description=(
            "Report artifact-store economics, durable-reference and "
            "consumption protections, trash occupancy, and what the default "
            "retention policy would select. This command is read-only."
        ),
    )
    stats_parser.add_argument(
        "-j",
        "--json",
        action="store_true",
        help="Emit one machine-readable statistics envelope",
    )
    stats_parser.add_argument(
        "-p",
        "--project",
        default=None,
        help="Only report a project by display name, alias, or canonical key",
    )
    stats_parser.add_argument(
        "-t",
        "--top",
        type=nonnegative_int,
        default=10,
        metavar="N",
        help="Maximum agent groups to show (default: 10)",
    )
