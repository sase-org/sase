"""Lookup and inspection argument parser definitions for ``sase artifact``."""

from __future__ import annotations

import argparse

from sase.core.artifact_file_types import ARTIFACT_FILE_KINDS
from sase.main._parser_artifact_shared import positive_int
from sase.main.parser_bead import nonnegative_int
from sase.main.plan_search_handler import plan_date_arg

__all__ = [
    "register_artifact_list_parser",
    "register_artifact_open_parser",
    "register_artifact_pane_parser",
    "register_artifact_path_parser",
    "register_artifact_read_parser",
    "register_artifact_resolve_parser",
    "register_artifact_show_parser",
]


def _positive_float(value: str) -> float:
    try:
        parsed = float(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError("value must be a positive number") from exc
    if parsed <= 0 or parsed == float("inf") or parsed != parsed:
        raise argparse.ArgumentTypeError("value must be a positive finite number")
    return parsed


def register_artifact_list_parser(
    artifact_subparsers: argparse._SubParsersAction,
) -> None:
    """Register ``sase artifact list``."""
    list_parser = artifact_subparsers.add_parser(
        "list",
        help="List indexed artifacts (pretty table by default, JSON with -j)",
    )
    list_parser.add_argument(
        "-a",
        "--agent",
        default=None,
        help="Only show artifacts associated with this agent name",
    )
    list_parser.add_argument(
        "-e",
        "--explicit",
        action="store_true",
        help="Only show explicitly created artifacts",
    )
    list_parser.add_argument(
        "-j",
        "--json",
        action="store_true",
        help="Emit a machine-readable JSON array (stable schema)",
    )
    list_parser.add_argument(
        "-k",
        "--kind",
        action="append",
        choices=ARTIFACT_FILE_KINDS,
        default=None,
        help="Only show this artifact kind (repeatable)",
    )
    list_parser.add_argument(
        "-l",
        "--limit",
        type=nonnegative_int,
        default=50,
        help="Maximum artifacts to return (default: 50; 0 means unlimited)",
    )
    list_parser.add_argument(
        "-p",
        "--project",
        default=None,
        help="Only show a project by display name, alias, or canonical key",
    )
    list_parser.add_argument(
        "-q",
        "--query",
        default=None,
        help="Case-insensitive substring filter over label and paths",
    )
    list_parser.add_argument(
        "-s",
        "--since",
        type=plan_date_arg,
        default=None,
        help="Only show artifacts created on or after DATE",
        metavar="DATE",
    )
    list_parser.add_argument(
        "-u",
        "--unused",
        action="store_true",
        help="Only show artifacts no agent has ever referenced",
    )


def _add_project_option(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "-p",
        "--project",
        help="Resolve in a project by display name, alias, or canonical key (default: this workspace)",
    )


def register_artifact_open_parser(
    artifact_subparsers: argparse._SubParsersAction,
) -> None:
    """Register ``sase artifact open``."""
    open_parser = artifact_subparsers.add_parser(
        "open",
        help="Open a resolved artifact reference with an appropriate viewer",
    )
    _add_project_option(open_parser)
    open_parser.add_argument(
        "reference",
        help="Artifact reference or a bare default:/explicit: file id",
    )


def register_artifact_pane_parser(
    artifact_subparsers: argparse._SubParsersAction,
) -> None:
    """Register ``sase artifact pane``."""
    pane_parser = artifact_subparsers.add_parser(
        "pane",
        help="Inspect compiled Artifacts pane contracts and capabilities",
        description=(
            "Inspect compiled Artifacts pane contracts. Capabilities are "
            "derived from declared facts by named host rules.\n\n"
            "Unknown pane ids fail and list the configured ids. They never "
            "fall back to another pane."
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    pane_subparsers = pane_parser.add_subparsers(
        dest="pane_subcommand",
        help="Pane subcommands",
    )
    pane_show_parser = pane_subparsers.add_parser(
        "show",
        help="Explain one pane's compiled contract and capability verdicts",
        description=(
            "Show the compiled Artifacts pane contract and every closed "
            "capability as ON or OFF with its named rule, declared fact, "
            "and suppression reason."
        ),
    )
    pane_show_parser.add_argument(
        "-j",
        "--json",
        action="store_true",
        help="Emit one machine-readable contract explanation",
    )
    pane_show_parser.add_argument(
        "pane_id",
        help="Configured Artifacts pane id (for example stitches or ref:plan)",
    )


def register_artifact_path_parser(
    artifact_subparsers: argparse._SubParsersAction,
) -> None:
    """Register ``sase artifact path``."""
    path_parser = artifact_subparsers.add_parser(
        "path",
        help="Print the absolute filesystem path for an artifact reference",
    )
    _add_project_option(path_parser)
    path_parser.add_argument(
        "reference",
        help="Artifact reference or a bare default:/explicit: file id",
    )


def register_artifact_read_parser(
    artifact_subparsers: argparse._SubParsersAction,
) -> None:
    """Register ``sase artifact read``."""
    read_parser = artifact_subparsers.add_parser(
        "read",
        help="Print an artifact after recording an audited read",
        description=(
            "Resolve an artifact reference, strip leading frontmatter and "
            "managed Links / Referenced By tables, print the body, and "
            "record an audited read.\n\n"
            "A non-empty reason is required (positional). Markdown prints "
            "to stdout; a TTY pages, a pipe stays raw. Images, PDFs, and "
            "video print a metadata card and point at `sase artifact open`. "
            "`stitch:` prints the show payload plus the commit subject.\n\n"
            "For documents, read, show, path and open check this workspace "
            "first, then SASE's hidden clone. For another project they use "
            "only its hidden clone. A missing document can trigger one "
            "fetch or clone.\n\n"
            "The read is refused if the audit row cannot be recorded. "
            "An identified SASE agent also queues a read link for this "
            "project. Reads from other projects are audited without a link. "
            "`show`, `path`, and `open` do not record reads."
        ),
        epilog=(
            "examples:\n"
            "  sase artifact read plan:202608/artifact_link_graph.md "
            '"Need the CLI contract"\n'
            "  sase artifact read -p atlas research:202608/report.md "
            '"Skim the measurements" -n 80\n'
            "  sase artifact read file:explicit:0123456789abcdef01234567 "
            '"Inspect the diagram" -f json'
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    read_parser.add_argument(
        "reference",
        help="Artifact reference or a bare default:/explicit: file id",
    )
    read_parser.add_argument(
        "reason",
        help="Why this artifact is being read (required, non-empty)",
    )
    read_parser.add_argument(
        "-f",
        "--format",
        choices=("json", "markdown", "rich"),
        default="markdown",
        help="Output format (default: markdown)",
    )
    read_parser.add_argument(
        "-n",
        "--lines",
        type=positive_int,
        default=None,
        metavar="LINES",
        help="Print only the first LINES of stripped text",
    )
    _add_project_option(read_parser)


def register_artifact_resolve_parser(
    artifact_subparsers: argparse._SubParsersAction,
) -> None:
    """Register ``sase artifact resolve``."""
    resolve_parser = artifact_subparsers.add_parser(
        "resolve",
        help="Resolve evidence strings to verified, commit-pinned GitHub URLs",
        description=(
            "Resolve each evidence string against a project's recorded remotes and "
            "existing local clones. This command is read-only, never creates clones, "
            "and never reads artifact bodies. Individual lookup failures are returned "
            "as item statuses; only an unknown project or invalid usage exits nonzero."
        ),
        epilog=(
            "examples:\n"
            "  sase artifact resolve -p demo -j -- research:202612/report.md\n"
            '  sase artifact resolve -p demo -t 4 -- "plan:202612/next.md" "some notes"'
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    resolve_parser.add_argument(
        "-j",
        "--json",
        action="store_true",
        help="Emit schema-versioned JSON with one result per item",
    )
    resolve_parser.add_argument(
        "-p",
        "--project",
        required=True,
        help="Project display name, alias, or canonical key used as the search origin",
    )
    resolve_parser.add_argument(
        "-t",
        "--timeout",
        type=_positive_float,
        default=8.0,
        metavar="SECONDS",
        help="Whole-batch deadline in seconds (default: 8)",
    )
    resolve_parser.add_argument(
        "items",
        nargs="+",
        metavar="ITEM",
        help="Evidence strings to resolve; use -- before items that start with a dash",
    )


def register_artifact_show_parser(
    artifact_subparsers: argparse._SubParsersAction,
) -> None:
    """Register ``sase artifact show``."""
    show_parser = artifact_subparsers.add_parser(
        "show",
        help="Show artifact metadata, resolution details, and consumption",
        description=(
            "Show artifact metadata, reference-resolution details, and the "
            "recorded consumption summary."
        ),
    )
    show_parser.add_argument(
        "-j",
        "--json",
        action="store_true",
        help="Emit one machine-readable resolution envelope",
    )
    _add_project_option(show_parser)
    show_parser.add_argument(
        "reference",
        help="Artifact reference or a bare default:/explicit: file id",
    )
