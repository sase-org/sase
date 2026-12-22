"""Retention and trash argument parser definitions for ``sase artifact``."""

from __future__ import annotations

import argparse

from sase.core.artifact_file_types import ARTIFACT_FILE_KINDS
from sase.main._parser_artifact_shared import positive_int
from sase.main.parser_bead import nonnegative_int
from sase.main.plan_search_handler import plan_date_arg

__all__ = [
    "register_artifact_prune_parser",
    "register_artifact_prune_runs_parser",
    "register_artifact_reclaim_parser",
    "register_artifact_trash_parser",
]


def register_artifact_prune_parser(
    artifact_subparsers: argparse._SubParsersAction,
) -> None:
    """Register ``sase artifact prune``."""
    prune_parser = artifact_subparsers.add_parser(
        "prune",
        help="Plan retention and optionally move selected rows to trash",
        description=(
            "Plan removal of old automatic artifact captures. This command is "
            "a dry run unless --apply is passed; explicit, referenced, and "
            "consumed artifacts and every label's newest generation are "
            "protected."
        ),
    )
    prune_parser.add_argument(
        "-a",
        "--apply",
        action="store_true",
        help="Move planned rows into restorable trash",
    )
    prune_parser.add_argument(
        "-b",
        "--before",
        type=plan_date_arg,
        default=None,
        metavar="DATE",
        help=(
            "Require selected rows to be older than DATE "
            "(YYYY-MM-DD, YYYY-MM, YYYYMM, or relative 14d / 3w / 2m)"
        ),
    )
    prune_parser.add_argument(
        "-g",
        "--keep-generations",
        type=nonnegative_int,
        default=None,
        metavar="N",
        help=(
            "Keep the newest N captures per label "
            "(default: artifacts.retention.keep_per_label)"
        ),
    )
    prune_parser.add_argument(
        "-j",
        "--json",
        action="store_true",
        help="Emit one machine-readable plan and execution envelope",
    )
    prune_parser.add_argument(
        "-k",
        "--kind",
        action="append",
        choices=ARTIFACT_FILE_KINDS,
        default=None,
        help="Require this artifact kind (repeatable)",
    )
    prune_parser.add_argument(
        "-l",
        "--limit",
        type=nonnegative_int,
        default=None,
        metavar="N",
        help="Maximum rows to select (0 means unlimited)",
    )
    prune_parser.add_argument(
        "-m",
        "--min-size",
        type=nonnegative_int,
        default=None,
        metavar="BYTES",
        help="Require at least this many stored bytes",
    )
    prune_parser.add_argument(
        "-p",
        "--project",
        default=None,
        help="Only prune a project by display name, alias, or canonical key",
    )


def register_artifact_prune_runs_parser(
    artifact_subparsers: argparse._SubParsersAction,
) -> None:
    """Register ``sase artifact prune-runs``."""
    prune_runs_parser = artifact_subparsers.add_parser(
        "prune-runs",
        help="Plan retention and optionally move old ace-run directories to trash",
        description=(
            "Plan reclamation of old per-run ace-run artifact directories and "
            "empty out-of-range month/day shards. This command is a dry run "
            "unless --apply is passed; with --apply the selection moves into "
            "restorable trash for artifacts.retention.trash_grace_days. "
            "Recent months, referenced agents, incomplete runs, and runs "
            "tied to non-closed beads are protected."
        ),
    )
    prune_runs_parser.add_argument(
        "-a",
        "--apply",
        action="store_true",
        help=(
            "Move selected run directories into restorable trash "
            "(restorable for artifacts.retention.trash_grace_days)"
        ),
    )
    prune_runs_parser.add_argument(
        "-i",
        "--index-path",
        default=None,
        help="Agent artifact SQLite index to de-index after quarantine",
    )
    prune_runs_parser.add_argument(
        "-j",
        "--json",
        action="store_true",
        help="Emit one machine-readable plan and execution envelope",
    )
    prune_runs_parser.add_argument(
        "-m",
        "--keep-recent-months",
        type=positive_int,
        default=None,
        metavar="N",
        help=(
            "Keep the newest N calendar months whole "
            "(default: artifacts.retention.keep_recent_run_months)"
        ),
    )
    prune_runs_parser.add_argument(
        "-l",
        "--limit",
        type=nonnegative_int,
        default=None,
        metavar="N",
        help="Maximum run directories to select (0 means unlimited)",
    )
    prune_runs_parser.add_argument(
        "-n",
        "--notify",
        action="store_true",
        help=(
            "Post the trash result notification and retire live preview rows "
            "(only with --apply)"
        ),
    )
    prune_runs_parser.add_argument(
        "-p",
        "--project",
        default=None,
        help="Only prune a project by display name, alias, or canonical key",
    )
    prune_runs_parser.add_argument(
        "-r",
        "--projects-root",
        default=None,
        help="SASE projects root to scan (default: ~/.sase/projects)",
    )
    prune_runs_parser.add_argument(
        "-P",
        "--publish-preview",
        action="store_true",
        help=(
            "Re-check protections and publish the result as the inbox prune "
            "preview like the hourly housekeeping job, but for any selection "
            "size (the job skips selections below "
            "artifacts.retention.run_prune_notify_min_bytes unless the disk is "
            "under pressure). Does not purge trash."
        ),
    )
    prune_runs_parser.add_argument(
        "-s",
        "--snapshot",
        default=None,
        metavar="FP",
        help=(
            "Restrict --apply to the intersection of the fresh plan and the "
            "review snapshot FP (requires --apply)"
        ),
    )


def register_artifact_reclaim_parser(
    artifact_subparsers: argparse._SubParsersAction,
) -> None:
    """Register ``sase artifact reclaim``."""
    reclaim_parser = artifact_subparsers.add_parser(
        "reclaim",
        help="Replace stored automatic rows with verified VCS references",
        description=(
            "Find automatic artifact rows whose exact bytes are reproducible "
            "from durable remote-tracking history. This command is a dry run "
            "unless --apply is passed. Applied bytes move to restorable trash "
            "and consume disk space until that trash is purged. Explicit, "
            "referenced, and consumed artifacts are protected."
        ),
    )
    reclaim_parser.add_argument(
        "-a",
        "--apply",
        action="store_true",
        help="Write VCS-backed rows and move redundant stored bytes to trash",
    )
    reclaim_parser.add_argument(
        "-d",
        "--max-history-scan",
        type=positive_int,
        default=100,
        metavar="N",
        help="Maximum durable commits to inspect per path (default: 100)",
    )
    reclaim_parser.add_argument(
        "-j",
        "--json",
        action="store_true",
        help="Emit one machine-readable plan and execution envelope",
    )
    reclaim_parser.add_argument(
        "-l",
        "--limit",
        type=nonnegative_int,
        default=None,
        metavar="N",
        help="Maximum verified rows to convert (0 means unlimited)",
    )
    reclaim_parser.add_argument(
        "-p",
        "--project",
        default=None,
        help="Only reclaim a project by display name, alias, or canonical key",
    )


def register_artifact_trash_parser(
    artifact_subparsers: argparse._SubParsersAction,
) -> None:
    """Register ``sase artifact trash``."""
    trash_parser = artifact_subparsers.add_parser(
        "trash",
        help="List, permanently purge, or restore artifact trash",
        description=(
            "Manage restorable artifact trash: trashed artifact files and "
            "journaled ACE-run batches. Bare `sase artifact trash` "
            "defaults to `sase artifact trash list`."
        ),
    )
    trash_subparsers = trash_parser.add_subparsers(
        dest="trash_subcommand",
        help="Trash subcommands",
    )

    trash_list_parser = trash_subparsers.add_parser(
        "list",
        help="List restorable trash entries",
    )
    trash_list_parser.add_argument(
        "-j",
        "--json",
        action="store_true",
        help="Emit one machine-readable trash listing",
    )
    trash_list_parser.add_argument(
        "-l",
        "--limit",
        type=nonnegative_int,
        default=50,
        metavar="N",
        help="Maximum entries to show (default: 50; 0 means unlimited)",
    )

    trash_purge_parser = trash_subparsers.add_parser(
        "purge",
        help="Permanently delete trash entries past the grace period",
        description=(
            "Permanently delete trash entries and expired ACE-run batches. "
            "This is the only irreversible artifact operation: purged "
            "entries cannot be restored. Without --all, only entries older "
            "than artifacts.retention.trash_grace_days are deleted. Run "
            "batches re-verify protections first: a batch item that gained a "
            "reference is restored instead of deleted, and unreadable "
            "protections block only the run part."
        ),
    )
    trash_purge_parser.add_argument(
        "-a",
        "--all",
        action="store_true",
        help="Ignore the grace period and permanently delete every entry",
    )
    trash_purge_parser.add_argument(
        "-j",
        "--json",
        action="store_true",
        help="Emit one machine-readable purge result",
    )
    trash_purge_parser.add_argument(
        "-r",
        "--projects-root",
        default=None,
        help="SASE projects root holding the runs (default: ~/.sase/projects)",
    )

    trash_restore_parser = trash_subparsers.add_parser(
        "restore",
        help="Restore one trash entry's payload and complete index row",
        description=(
            "Restore a trashed artifact file by entry id or file reference, "
            "or a journaled ACE-run batch with runs:<batch_id>."
        ),
    )
    trash_restore_parser.add_argument(
        "-j",
        "--json",
        action="store_true",
        help="Emit one machine-readable restore result",
    )
    trash_restore_parser.add_argument(
        "-r",
        "--projects-root",
        default=None,
        help="SASE projects root to restore runs into (default: ~/.sase/projects)",
    )
    trash_restore_parser.add_argument(
        "reference",
        help="Trash entry id, file artifact reference, or runs:<batch_id>",
    )
