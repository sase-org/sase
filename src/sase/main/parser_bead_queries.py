"""Read-only argument parser definitions for bead subcommands."""

from __future__ import annotations

import argparse

from sase.bead.show_epic_expansion import EXPANSION_SUFFIX
from sase.main.parser_bead_common import bead_date_arg, nonnegative_int, wrap_width
from sase.markdown_width import markdown_print_width
from sase.vcs_log.dates import DATE_HELP


def register_bead_blocked_parser(
    subparsers: argparse._SubParsersAction,
) -> None:
    """Register ``sase bead blocked``."""
    subparsers.add_parser("blocked", help="Show blocked issues")


def register_bead_epic_symbols_parser(
    subparsers: argparse._SubParsersAction,
) -> None:
    """Register ``sase bead epic-symbols``."""
    parser = subparsers.add_parser(
        "epic-symbols",
        help="List Justfile --epic-symbol whitelist entries",
        description=(
            "List --epic-symbol entries from the working tree's Justfile and "
            "the default branch's Justfile, tagging each row with the "
            "source it came from. "
            "With an ID, only entries keyed to that bead or its descendant "
            "suffixes are shown. Land and phase agents should run this "
            "before closing: leftover entries go stale the instant the bead "
            "closes, and sase bead close refuses while any remain."
        ),
        epilog=(
            "Examples:\n"
            "  sase bead epic-symbols\n"
            "  sase bead epic-symbols sase-64\n"
            "  sase bead epic-symbols sase-64 --format json"
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument(
        "-c",
        "--color",
        choices=["auto", "always", "never"],
        default="auto",
        help="Color output: auto, always, or never (default: auto)",
    )
    parser.add_argument(
        "-f",
        "--format",
        choices=["compact", "json"],
        default="compact",
        help="Output format: compact or json (default: compact)",
    )
    parser.add_argument(
        "id",
        nargs="?",
        help="Full or shorthand issue ID; omit to list every entry",
    )


def register_bead_history_parser(
    subparsers: argparse._SubParsersAction,
) -> None:
    """Register ``sase bead history``."""
    parser = subparsers.add_parser(
        "history",
        help="Show event history or find overwritten notes",
        description=(
            "Replay the canonical event streams for one bead, or find note "
            "revisions that no longer appear in current notes. Compact "
            "history output shows one row per event; full output shows the "
            "prior and new value for every changed field. A scoped full ID "
            "uses that bead's owning enabled project."
        ),
    )
    parser.add_argument(
        "id",
        nargs="?",
        help="Full or shorthand issue ID",
    )
    parser.add_argument(
        "-F",
        "--field",
        action="append",
        help="Restrict to events changing this field (repeatable)",
    )
    parser.add_argument(
        "-f",
        "--format",
        choices=["compact", "full", "json"],
        default="compact",
        help="Output format: compact, full, or json (default: compact)",
    )
    parser.add_argument(
        "-n",
        "--limit",
        type=nonnegative_int,
        default=0,
        help="Newest entries to print; 0 means unlimited",
    )
    parser.add_argument(
        "-l",
        "--lost-notes",
        action="store_true",
        help="Report beads whose current notes dropped an earlier revision",
    )
    parser.add_argument(
        "-R",
        "--restore",
        action="store_true",
        help="With --lost-notes, re-append dropped revisions after confirmation",
    )
    parser.add_argument(
        "-y",
        "--yes",
        action="store_true",
        help="With --restore, skip the confirmation prompt",
    )


def register_bead_list_parser(
    subparsers: argparse._SubParsersAction,
) -> None:
    """Register ``sase bead list``."""
    parser = subparsers.add_parser(
        "list",
        help="List issues",
        description=(
            "List open, claimed, ready, snoozed, and in-progress beads by default. If "
            "none match and --status was not provided, list closed beads instead. "
            "--since and --until bound bead creation time. Closed listings default "
            "to the newest 20 beads unless --limit 0 is used or a creation-date "
            "bound is present. Compact rows include a size column when any listed "
            "bead has a stored size. Compact and full listings end with a summary "
            "line that describes only the printed rows and names how many matching "
            "beads a limit hid. Bare 'sase bead' defaults to this command."
        ),
        epilog=(
            "Examples:\n"
            "  sase bead list\n"
            "  sase bead list --status open --type phase\n"
            "  sase bead list --type task --since 1w --status all\n"
            "  sase bead list -T flag\n"
            "  sase bead list --task-type flake\n"
            "  sase bead list --task-type untyped\n"
            "  sase bead list --format json\n"
            "  sase bead list --format full --limit 3\n"
            "  sase bead list --status closed --limit 0\n\n"
            "Size column: XS xsmall · S small · M medium · L large · XL xlarge\n"
            "(shown only when a listed bead has a stored size)\n\n"
            "Summary line: 6 beads · ▸ 3  ↳ 3 · ○ 5  ◐ 1 · 4 hidden\n\n"
            f"DATE grammar: {DATE_HELP}."
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument(
        "-c",
        "--color",
        choices=["auto", "always", "never"],
        default="auto",
        help="Color output: auto, always, or never (default: auto)",
    )
    parser.add_argument(
        "-f",
        "--format",
        choices=["compact", "json", "full"],
        default="compact",
        help="Output format: compact, json, or full (default: compact)",
    )
    parser.add_argument(
        "-n",
        "--limit",
        type=nonnegative_int,
        default=None,
        help=(
            "Maximum beads to print; closed listings default to 20, 0 means unlimited"
        ),
    )
    parser.add_argument(
        "-S",
        "--since",
        metavar="DATE",
        type=bead_date_arg,
        help="Only beads created at/after DATE",
    )
    parser.add_argument(
        "-s",
        "--status",
        choices=[
            "all",
            "open",
            "claimed",
            "ready",
            "snoozed",
            "in_progress",
            "closed",
        ],
        action="append",
        help="Filter by status; 'all' selects every status (repeatable)",
    )
    parser.add_argument(
        "-T",
        "--task-type",
        dest="task_type",
        action="append",
        metavar="SLUG",
        help=("Filter by task type slug; 'untyped' selects legacy beads (repeatable)"),
    )
    parser.add_argument(
        "-r",
        "--tier",
        choices=["plan", "epic"],
        action="append",
        help="Filter by plan-bead tier (repeatable)",
    )
    parser.add_argument(
        "-t",
        "--type",
        choices=["plan", "phase", "task"],
        action="append",
        help=(
            "Filter by issue type (repeatable). Flag beads are task beads; use -T flag"
        ),
    )
    parser.add_argument(
        "-u",
        "--until",
        metavar="DATE",
        type=bead_date_arg,
        help="Only beads created at/before DATE",
    )


def register_bead_ready_parser(
    subparsers: argparse._SubParsersAction,
) -> None:
    """Register ``sase bead ready``."""
    subparsers.add_parser(
        "ready",
        help="Show unblocked task beads awaiting triage",
    )


def register_bead_search_parser(
    subparsers: argparse._SubParsersAction,
) -> None:
    """Register ``sase bead search``."""
    parser = subparsers.add_parser(
        "search",
        help="Search issues by text",
        description=(
            "Find beads whose human-readable fields contain a case-insensitive "
            "literal substring by default. With --regex, interpret the query as a "
            "regular expression that is case-insensitive unless the pattern starts "
            "with (?-i). Searches every bead status by default."
        ),
        epilog=(
            "Examples:\n"
            "  sase bead search auth\n"
            "  sase bead search '^sase-g' --regex\n"
            "  sase bead search auth --format json\n"
            "  sase bead search auth --format full --limit 3\n"
            "  sase bead search auth --status open --type phase\n"
            "  sase bead search prettier -T flag\n"
            "  sase bead search flake --task-type flake"
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument(
        "query",
        help="Literal non-empty text to search for",
    )
    parser.add_argument(
        "-c",
        "--color",
        choices=["auto", "always", "never"],
        default="auto",
        help="Color output: auto, always, or never (default: auto)",
    )
    parser.add_argument(
        "-f",
        "--format",
        choices=["compact", "json", "full"],
        default="compact",
        help="Output format: compact, json, or full (default: compact)",
    )
    parser.add_argument(
        "-n",
        "--limit",
        type=nonnegative_int,
        default=None,
        help="Maximum results to print; 0 means unlimited",
    )
    parser.add_argument(
        "-e",
        "--regex",
        action="store_true",
        help="Interpret query as a regular expression",
    )
    parser.add_argument(
        "-s",
        "--status",
        choices=[
            "open",
            "claimed",
            "ready",
            "snoozed",
            "in_progress",
            "closed",
        ],
        action="append",
        help="Filter by status (repeatable)",
    )
    parser.add_argument(
        "-T",
        "--task-type",
        dest="task_type",
        action="append",
        metavar="SLUG",
        help=("Filter by task type slug; 'untyped' selects legacy beads (repeatable)"),
    )
    parser.add_argument(
        "-r",
        "--tier",
        choices=["plan", "epic"],
        action="append",
        help="Filter by plan-bead tier (repeatable)",
    )
    parser.add_argument(
        "-t",
        "--type",
        choices=["plan", "phase", "task"],
        action="append",
        help=(
            "Filter by issue type (repeatable). Flag beads are task beads; use -T flag"
        ),
    )


def _add_bead_view_arguments(
    parser: argparse.ArgumentParser,
    default_wrap_width: int,
    *,
    require_reason: bool = False,
    with_images: bool = False,
) -> None:
    """Add the shared ``show``/``read`` view options, alphabetically."""
    parser.add_argument(
        "-c",
        "--color",
        choices=["auto", "always", "never"],
        default="auto",
        help="Color output: auto, always, or never (default: auto)",
    )
    parser.add_argument(
        "-d",
        "--download",
        action="store_true",
        help=(
            "Download every attachment on the shown beads from the shared "
            "store, lifting the bead.attachments.auto_fetch_max_bytes cap "
            "for this invocation"
        ),
    )
    parser.add_argument(
        "-f",
        "--format",
        choices=["compact", "json", "full"],
        default="full",
        help="Output format: compact, json, or full (default: full)",
    )
    if with_images:
        parser.add_argument(
            "-i",
            "--images",
            choices=["auto", "cells", "kitty", "never"],
            default=None,
            help=(
                "Attachment image previews for --format full: auto, cells, "
                "kitty, or never (default: bead.show.images, auto). "
                "read, JSON, and piped show never draw"
            ),
        )
    parser.add_argument(
        "-N",
        "--no-links",
        action="store_true",
        help=(
            "Skip link resolution. Compact output never expands links. "
            "Full output omits APPROVED PLANS, LINKS and REFERENCED BY, and "
            "RESEARCH keeps only the reports named by the bead's own plan. "
            "JSON omits approved_plans, artifact_links and issue.links"
        ),
    )
    parser.add_argument(
        "-p",
        "--pager",
        choices=["auto", "always", "never"],
        default="auto",
        help="Page long terminal output: auto, always, or never (default: auto)",
    )
    parser.add_argument(
        "-P",
        "--project",
        metavar="PROJECT",
        help=(
            "Resolve every ID against one enabled project's bead store, by key, "
            "name, or alias (default: current project, falling back to each "
            "full ID's project prefix)"
        ),
    )
    if require_reason:
        parser.add_argument(
            "-r",
            "--reason",
            required=True,
            help="Non-empty reason for the audited bead read",
        )
    parser.add_argument(
        "-s",
        "--style",
        choices=["auto", "plain", "rich"],
        default="auto",
        help=(
            "Styling level for --format full: auto, plain, or rich "
            "(default: auto). --color decides whether ANSI may be emitted; "
            "--style decides how much styling to apply"
        ),
    )
    parser.add_argument(
        "-w",
        "--wrap",
        metavar="WIDTH",
        type=wrap_width,
        default=default_wrap_width,
        help=(
            "Wrap DESCRIPTION, NOTES, and +1 evidence prose at WIDTH columns: "
            f"integer >= 20, 'auto', 'none', or 0 (default: {default_wrap_width})"
        ),
    )


def register_bead_show_parser(
    subparsers: argparse._SubParsersAction,
) -> None:
    """Register ``sase bead show``."""
    # Resolved at parser-build time, which is per-process and lazy per
    # subcommand, so `--help` reports the live configured width.
    default_wrap_width = markdown_print_width()
    parser = subparsers.add_parser(
        "show",
        help="Show one or more issues",
        description=(
            "Show every listed bead in argv order. Full or shorthand IDs are "
            "accepted. Full IDs first resolve against the current project's "
            "store, then fall back to the enabled project named by the ID "
            "prefix; shorthand IDs stay local unless --project pins one "
            "enabled project. An ID ending in '..' expands to that bead plus "
            "its direct children (phase beads and child epics, one level, in "
            "phase-number order) before duplicate IDs collapse after "
            "resolution. A missing ID reports on stderr and exits 1 without "
            "suppressing beads that did resolve. --format compact prints list "
            "rows; --format json emits today's single envelope for one ID and "
            "an array of envelopes for two or more IDs, always an array for "
            "an expansion. --no-links skips neighborhood resolution and omits "
            "human and JSON artifact-link fields. Long output on a terminal "
            "is paged with color intact. DESCRIPTION, NOTES, link reasons, "
            "and +1 evidence prose wrap at "
            f"{default_wrap_width} columns by default without breaking URLs "
            "or inline code spans. -i/--images controls attachment previews "
            "(auto, cells, kitty, never); read, JSON, and piped show never "
            "draw. This is the human command; inside a "
            "SASE agent run it refuses with exit 2 and names the matching "
            '`sase bead read ... -r "<why>"` command. Agents consulting '
            "beads to do work must use `sase bead read` instead."
        ),
        epilog=(
            "Examples:\n"
            "  sase bead show sase-64\n"
            "  sase bead show bob-cli-1e\n"
            "  sase bead show sase-64 sase-65 sase-at.1\n"
            "  sase bead show sase-64 --format compact\n"
            "  sase bead show sase-64 --format json\n"
            "  sase bead show sase-64 --no-links\n"
            "  sase bead show sase-64 --pager always\n"
            "  sase bead show 1e --project bob-cli\n"
            "  sase bead show sase-64 --style rich --color always\n"
            "  sase bead show sase-64 --wrap auto\n"
            "  sase bead show sase-64 -i kitty\n"
            f"  sase bead show sase-tt{EXPANSION_SUFFIX}\n"
            "\n"
            "How far each note and edit got with the agent on the bead:\n"
            "  Saved       Stored, but not shown to the agent yet\n"
            "  Shown       SASE told the agent that the bead changed\n"
            "  Read 18:26  SASE displayed the change to the agent then; that\n"
            "              does not mean the agent agreed with it\n"
            "  Too late    It came after the agent started to finish\n"
            "A bead worked on another machine only ever shows Saved."
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    _add_bead_view_arguments(parser, default_wrap_width, with_images=True)
    parser.add_argument(
        "ids",
        nargs="+",
        metavar="ID",
        help=(
            "Full or shorthand issue IDs to show (rendered in the order "
            f"given); an ID ending in '{EXPANSION_SUFFIX}' expands to that "
            "bead plus its direct children"
        ),
    )


def register_bead_read_parser(
    subparsers: argparse._SubParsersAction,
) -> None:
    """Register ``sase bead read``."""
    default_wrap_width = markdown_print_width()
    parser = subparsers.add_parser(
        "read",
        help="Read one or more beads after recording an audited read",
        description=(
            "Read one or more beads after recording an audited, "
            "agent-attributed read per resolved bead before printing. The "
            "output matches `sase bead show`, except that task-type sections "
            "marked as quoted data are fenced and notes do not say how far "
            "they got. Agents consulting beads to do "
            "work must use this command, while `show` is the human command."
        ),
        epilog=(
            "Examples:\n"
            '  sase bead read sase-64 -r "Need the epic scope"\n'
            '  sase bead read sase-64 sase-65 -r "Need both designs"\n'
            '  sase bead read sase-64 --format compact -r "Need the status"\n'
            '  sase bead read sase-64 --format json -r "Need the fields"\n'
            '  sase bead read sase-64 --no-links -r "Need the notes only"\n'
            '  sase bead read sase-64 --pager always -r "Need the full text"\n'
            '  sase bead read 1e --project bob-cli -r "Need the task"\n'
            '  sase bead read sase-64 --style rich --color always -r "Need the detail"\n'
            '  sase bead read sase-64 --wrap auto -r "Need the prose"\n'
            f'  sase bead read sase-tt{EXPANSION_SUFFIX} -r "Need the epic and children"\n'
            '  sase bead read sase-64 -P bob-cli -r "Need the cross-project bead"'
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    _add_bead_view_arguments(parser, default_wrap_width, require_reason=True)
    parser.add_argument(
        "ids",
        nargs="+",
        metavar="ID",
        help=(
            "Full or shorthand issue IDs to read (rendered in the order "
            f"given); an ID ending in '{EXPANSION_SUFFIX}' expands to that "
            "bead plus its direct children"
        ),
    )


def register_bead_stats_parser(
    subparsers: argparse._SubParsersAction,
) -> None:
    """Register ``sase bead stats``."""
    subparsers.add_parser("stats", help="Show project statistics")


def register_bead_zombies_parser(
    subparsers: argparse._SubParsersAction,
) -> None:
    """Register ``sase bead zombies``."""
    parser = subparsers.add_parser(
        "zombies",
        help="Report zombie epic plans with closed descendants and no owner",
        description=(
            "Report in-progress plan beads whose entire descendant tree is "
            "closed and whose land session has no current owner, using the "
            "shared zombie-plan predicate. Read-only: never arms, claims, "
            "launches, closes, or reopens any bead. Defaults to the current "
            "project."
        ),
        epilog=(
            "Examples:\n"
            "  sase bead zombies\n"
            "  sase bead zombies -a\n"
            "  sase bead zombies --format json"
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument(
        "-a",
        "--all-projects",
        action="store_true",
        help="Report on every enabled project with a materialized store",
    )
    parser.add_argument(
        "-f",
        "--format",
        choices=["compact", "json"],
        default="compact",
        help="Output format: compact or json (default: compact)",
    )
