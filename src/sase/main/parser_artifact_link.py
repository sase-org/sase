"""Argument parser for the nested ``sase artifact link`` command group."""

from __future__ import annotations

import argparse

from sase.main.parser_bead import nonnegative_int


def register_artifact_link_parser(
    artifact_subparsers: argparse._SubParsersAction,
) -> None:
    """Register ``sase artifact link`` subcommands."""

    link_parser = artifact_subparsers.add_parser(
        "link",
        help="Add, list, remove, and suggest typed artifact links",
        description=(
            "Typed, bidirectional artifact links. Bare `sase artifact link` "
            "defaults to `sase artifact link list`.\n\n"
            "`add` always takes an explicit source ref, a closed-registry "
            "relation, a target ref, and a one-line why. `blocks` and "
            "`depends-on` error with a pointer to `sase bead dep`. "
            "`suggest` prints hard-evidence candidates and writes nothing."
        ),
        epilog=(
            "examples:\n"
            "  sase artifact link\n"
            "  sase artifact link add plan:202608/a.md implements "
            'bead:sase-js "extends the ref contract this epic landed"\n'
            "  sase artifact link adopt-project gh_owner__old-name\n"
            "  sase artifact link import-indexes\n"
            "  sase artifact link import-indexes --apply fleet-capable-abc123def456\n"
            "  sase artifact link list plan:202608/a.md -d both\n"
            "  sase artifact link list --source store -j -l 0\n"
            "  sase artifact link rm plan:202608/a.md bead:sase-js "
            "-R implements\n"
            "  sase artifact link suggest plan:202608/a.md\n"
            "  sase artifact link migrate-notes\n"
            "  sase artifact link relation show implements"
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    link_subparsers = link_parser.add_subparsers(
        dest="link_subcommand",
        help="Link subcommands",
    )

    add_parser = link_subparsers.add_parser(
        "add",
        help="Add or rewrite one typed artifact link",
        description=(
            "Add one typed link. Unchanged edges print `unchanged` and "
            "exit 0. Refs accept a leading `@`. The source ref is always "
            "required; do not default it to the current agent."
        ),
        epilog=(
            "examples:\n"
            "  sase artifact link add plan:a.md related plan:b.md "
            '"shares the TUI flake root cause"\n'
            "  sase artifact link add @plan:a.md supersedes @plan:b.md "
            '"replaced by the v2 design"'
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    add_parser.add_argument(
        "source_ref",
        metavar="SOURCE",
        help="Source artifact reference (leading @ is optional)",
    )
    add_parser.add_argument(
        "relation",
        metavar="RELATION",
        help=(
            "Closed-registry relation slug (related, supersedes, "
            "implements, derives-from)"
        ),
    )
    add_parser.add_argument(
        "target_ref",
        metavar="TARGET",
        help="Target artifact reference (leading @ is optional)",
    )
    add_parser.add_argument(
        "why",
        metavar="WHY",
        help="Single-line description, max 240 characters",
    )

    adopt_parser = link_subparsers.add_parser(
        "adopt-project",
        help="Accept link events stored under a renamed project's former key",
        description=(
            "Preview or apply the adoption of a former project key after a "
            "repository rename. Preview is the default and writes nothing. "
            "Applying requires the token printed by preview. It publishes one "
            "link-events/PROJECT.json record to every document sidecar that "
            "lacks it, then confirms the former key on this machine. Stored "
            "events are never rewritten. Repeat it on each machine that still "
            "has link state under the former key."
        ),
        epilog=(
            "examples:\n"
            "  sase artifact link adopt-project gh_owner__old-name\n"
            "  sase artifact link adopt-project gh_owner__old-name "
            "--apply adopt-0123456789abcdef"
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    adopt_parser.add_argument(
        "former_key",
        metavar="FORMER_KEY",
        help="Exact former project key, such as gh_owner__old-name",
    )
    adopt_parser.add_argument(
        "-a",
        "--apply",
        metavar="TOKEN",
        help="Publish the adoption that preview printed this token for",
    )
    adopt_parser.add_argument(
        "-j",
        "--json",
        action="store_true",
        help="Emit a machine-readable adoption report",
    )

    import_parser = link_subparsers.add_parser(
        "import-indexes",
        help="Import legacy links/ indexes into immutable link events",
        description=(
            "Plan or apply the legacy artifact-link index cutover. Preview is "
            "the default and writes nothing. Applying requires the positional "
            "attestation token printed by preview, fences current SASE binaries "
            "with link-events/STORE.json, publishes one deterministic baseline "
            "import event to every document sidecar root, and then marks legacy "
            "links/ indexes imported. Older SASE binaries do not understand the "
            "marker."
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    import_parser.add_argument(
        "attestation",
        nargs="?",
        metavar="ATTESTATION",
        help="Fleet capability token printed by preview and required with --apply",
    )
    import_parser.add_argument(
        "-a",
        "--apply",
        action="store_true",
        help="Write cutover markers, baseline event objects, and aggregate projection",
    )
    import_parser.add_argument(
        "-j",
        "--json",
        action="store_true",
        help="Emit a machine-readable import report",
    )

    list_parser = link_subparsers.add_parser(
        "list",
        help="List artifact links (pretty table by default, JSON with -j)",
        description=(
            "List links. Without a ref, show the current project's recent "
            "links (default limit 50, newest first). With a ref, show that "
            "artifact's neighborhood."
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    list_parser.add_argument(
        "reference",
        nargs="?",
        default=None,
        help="Optional artifact reference whose neighborhood to show",
    )
    list_parser.add_argument(
        "-d",
        "--direction",
        choices=("both", "in", "out"),
        default="both",
        help="Neighborhood direction (default: both)",
    )
    list_parser.add_argument(
        "-j",
        "--json",
        action="store_true",
        help="Emit a machine-readable JSON array (stable schema)",
    )
    list_parser.add_argument(
        "-l",
        "--limit",
        type=nonnegative_int,
        default=50,
        metavar="N",
        help="Maximum rows to return (default: 50; 0 means unlimited)",
    )
    list_parser.add_argument(
        "-o",
        "--origin",
        default=None,
        help=(
            "Only show this origin (manual, migrated, prompt_ref, prompt_prose, "
            "read, derived, projected)"
        ),
    )
    list_parser.add_argument(
        "-R",
        "--relation",
        default=None,
        help="Only show this relation slug",
    )
    list_parser.add_argument(
        "-s",
        "--source",
        choices=("index", "store"),
        default="index",
        help=(
            "Read from the machine-local index or durable store truth (default: index)"
        ),
    )

    migrate_parser = link_subparsers.add_parser(
        "migrate-notes",
        help="Dry-run RELATED: bead-note migration (apply writes bead events)",
        description=(
            "Scan bead notes matching `RELATED: <id> — <why>` and plan "
            "`related` edges with origin `migrated`. Dry-run by default. "
            "`--apply` writes bead link events and appends `MIGRATED:` "
            "notes immediately."
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    migrate_parser.add_argument(
        "-a",
        "--apply",
        action="store_true",
        help="Write bead events and MIGRATED: notes",
    )
    migrate_parser.add_argument(
        "-j",
        "--json",
        action="store_true",
        help="Emit a machine-readable migration plan",
    )

    relation_parser = link_subparsers.add_parser(
        "relation",
        help="Read the closed relation registry",
        description=(
            "Read the closed-registry relation vocabulary: direction, worked "
            "examples, and recommended endpoint kinds. Bare `sase artifact "
            "link relation` defaults to `list`."
        ),
        epilog=(
            "examples:\n"
            "  sase artifact link relation list\n"
            "  sase artifact link relation show implements"
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    relation_subparsers = relation_parser.add_subparsers(
        dest="relation_subcommand",
        help="Relation subcommands",
    )
    relation_list_parser = relation_subparsers.add_parser(
        "list",
        help="List every relation in the closed registry",
    )
    relation_list_parser.add_argument(
        "-j",
        "--json",
        action="store_true",
        help="Emit a machine-readable JSON array (stable schema)",
    )
    relation_show_parser = relation_subparsers.add_parser(
        "show",
        help="Show one relation's direction, worked examples, and recommended kinds",
    )
    relation_show_parser.add_argument(
        "slug",
        metavar="SLUG",
        help="Relation slug (related, supersedes, implements, derives-from, ...)",
    )
    relation_show_parser.add_argument(
        "-j",
        "--json",
        action="store_true",
        help="Emit a machine-readable JSON object (stable schema)",
    )

    rm_parser = link_subparsers.add_parser(
        "rm",
        help="Remove typed artifact links between a pair",
        description=(
            "Remove stored edges between two artifacts. Without -R/--relation, "
            "every edge between the pair is removed. Refs accept a leading `@`."
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    rm_parser.add_argument(
        "source_ref",
        metavar="SOURCE",
        help="One endpoint of the pair (leading @ is optional)",
    )
    rm_parser.add_argument(
        "target_ref",
        metavar="TARGET",
        help="The other endpoint of the pair (leading @ is optional)",
    )
    rm_parser.add_argument(
        "-R",
        "--relation",
        default=None,
        help="Only remove this relation slug (default: every edge between the pair)",
    )

    suggest_parser = link_subparsers.add_parser(
        "suggest",
        help="Suggest missing links from hard evidence without writing rows",
        description=(
            "Suggest missing artifact links from hard evidence only: shared "
            "beads, shared epics, overlapping read sets, read-log candidates, "
            "and deterministic filename lineage. Suggestions are ephemeral; "
            "the command never writes store rows or companion files."
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    suggest_parser.add_argument(
        "reference",
        nargs="?",
        default=None,
        help="Optional artifact reference whose suggestions should be shown",
    )
    suggest_parser.add_argument(
        "-j",
        "--json",
        action="store_true",
        help="Emit a machine-readable JSON array (stable schema)",
    )
    suggest_parser.add_argument(
        "-l",
        "--limit",
        type=nonnegative_int,
        default=50,
        metavar="N",
        help="Maximum suggestions to return (default: 50; 0 means unlimited)",
    )


__all__ = ["register_artifact_link_parser"]
