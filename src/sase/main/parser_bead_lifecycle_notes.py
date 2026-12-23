"""Note and evidence argument parser definitions for bead subcommands."""

from __future__ import annotations

import argparse

from sase.main._parser_bead_lifecycle_shared import AT_PATH_READS_IT

__all__ = [
    "register_bead_attach_parser",
    "register_bead_attachment_parser",
    "register_bead_note_parser",
    "register_bead_plus_one_parser",
]


def register_bead_plus_one_parser(
    subparsers: argparse._SubParsersAction,
) -> None:
    """Register ``sase bead +1``."""
    parser = subparsers.add_parser(
        "+1",
        help="Corroborate an existing task with independent evidence",
        description=(
            "Record one independently attributed report on an existing task bead. "
            "Each reporter counts at most once; later details belong in `sase bead "
            "note`. Draft tasks promote to ready; closed tasks promote only when "
            "the report's observation window starts after the current close."
        ),
        epilog=(
            "Examples:\n"
            '  sase bead +1 sase-ab -n "Reproduced on Linux with v0.14.0"\n'
            '  sase bead +1 ab -n "Trace confirms the same failure" '
            "-R research:202608/trace.txt\n"
            '  sase bead +1 sase-ab -a agent.two -n "Independent reproduction"'
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("id", help="Full or shorthand task bead ID")
    parser.add_argument(
        "-a",
        "--author",
        metavar="NAME",
        help="Reporter recorded on the evidence (default: current agent, else owner)",
    )
    parser.add_argument(
        "-n",
        "--note",
        required=True,
        metavar="TEXT",
        help=(
            f"Required independent reproduction or impact evidence; {AT_PATH_READS_IT}"
        ),
    )
    parser.add_argument(
        "-R",
        "--ref",
        action="append",
        help="Artifact reference supporting the evidence (repeatable)",
    )
    parser.add_argument(
        "-S",
        "--allow-sensitive",
        dest="allow_sensitive",
        action="store_true",
        help=("Attach files from sensitive paths"),
    )
    parser.add_argument(
        "-L",
        "--local-only",
        dest="local_only",
        action="store_true",
        help=("Keep new attachments on this machine without uploading"),
    )
    parser.add_argument(
        "-K",
        "--private",
        dest="private",
        action="store_true",
        help=("Store new attachments privately"),
    )
    parser.add_argument(
        "-W",
        "--public",
        dest="public",
        action="store_true",
        help=("Request public attachments (needs confirmation)"),
    )
    parser.add_argument(
        "-y",
        "--yes",
        dest="yes",
        action="store_true",
        help=("Confirm a human public widening without a prompt"),
    )
    parser.add_argument(
        "--verified-after-close",
        action="store_true",
        help=(
            "Assert this was reproduced on a tree that already contains the "
            "close, so the observation window is now instead of this "
            "runtime's start. Requires the bead to already be closed."
        ),
    )


def register_bead_attach_parser(
    subparsers: argparse._SubParsersAction,
) -> None:
    """Register ``sase bead attach``."""
    parser = subparsers.add_parser(
        "attach",
        help="Attach file snapshots to a bead note",
        description=(
            "Attach snapshots of files to a bead as a new attributed note. "
            "The bead keeps the exact bytes on every machine, even after the "
            "file is gone. "
            "Use - to read one attachment from stdin (with -N/--name)."
        ),
        epilog=(
            "Examples:\n"
            "  sase bead attach sase-ab ./shot.png\n"
            '  sase bead attach sase-ab -n "Crash trace" ./trace.json\n'
            "  sase bead attach sase-ab -N trace.json - < /tmp/trace.json\n"
            "  sase bead attach sase-ab ./a.png ./b.png\n"
            "Visibility (agents): attachments get an automatic audience "
            "decision — clean workspace files go public, everything "
            "uncertain stays private. Pass -K/--private for secrets, env "
            "dumps, owner-only files, personal or config files, and media "
            "not produced in this run. Filenames and note prose stay as "
            "public as the bead even when bytes stay private, so prefer "
            "short excerpts over raw dumps. Never pass -W/--public as an "
            "agent; offer `sase bead attachment publish <id> <name>` to "
            "the user through /sase_gate instead."
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("id", help="Full or shorthand issue ID")
    parser.add_argument(
        "files",
        nargs="+",
        metavar="FILE",
        help="Files to attach; use - to read one attachment from stdin",
    )
    parser.add_argument(
        "-a",
        "--author",
        metavar="NAME",
        help="Author recorded on the entry (default: current agent, else store owner)",
    )
    parser.add_argument(
        "-n",
        "--note",
        metavar="TEXT",
        help=(
            "Optional prose stored above the attachment tokens; "
            "@<path> references inside it attach too"
        ),
    )
    parser.add_argument(
        "-N",
        "--name",
        metavar="NAME",
        help=(
            "Attachment name; valid only with one file, "
            "and required when the file is - (stdin)"
        ),
    )
    parser.add_argument(
        "-S",
        "--allow-sensitive",
        dest="allow_sensitive",
        action="store_true",
        help="Attach files from sensitive paths",
    )
    parser.add_argument(
        "-L",
        "--local-only",
        dest="local_only",
        action="store_true",
        help="Keep new attachments on this machine without uploading",
    )
    parser.add_argument(
        "-K",
        "--private",
        dest="private",
        action="store_true",
        help="Store new attachments privately",
    )
    parser.add_argument(
        "-W",
        "--public",
        dest="public",
        action="store_true",
        help="Request public attachments (needs confirmation)",
    )
    parser.add_argument(
        "-y",
        "--yes",
        dest="yes",
        action="store_true",
        help="Confirm a human public widening without a prompt",
    )


def register_bead_attachment_parser(
    subparsers: argparse._SubParsersAction,
) -> None:
    """Register ``sase bead attachment``."""
    parser = subparsers.add_parser(
        "attachment",
        help="List, open, path, prune, publish, purge, push, or unpublish attachment snapshots",
        description=(
            "List content-addressed attachment snapshots on a bead, open one "
            "in the terminal viewer, print the absolute local view path "
            "for one attachment, publish one note attachment to the public "
            "store, unpublish one note attachment back to private, push "
            "queued uploads to the shared store, purge one attachment behind "
            "tombstones, or prune the local cache. Invoking "
            "'sase bead attachment' without a subcommand delegates to "
            "'sase bead attachment list'. List and open never fetch; path "
            "always fetches from the shared store when needed, even above "
            "the auto-fetch cap. Push drains the upload outbox and never "
            "authors notes. Publish and unpublish edit manifests through "
            "NoteEdited with the note text unchanged."
        ),
        epilog=(
            "Examples:\n"
            "  sase bead attachment list sase-ab\n"
            "  sase bead attachment list sase-ab --json\n"
            "  sase bead attachment open sase-ab shot.png\n"
            "  sase bead attachment path sase-ab shot.png\n"
            "  sase bead attachment publish sase-ab shot.png\n"
            "  sase bead attachment publish sase-ab shot.png -y\n"
            "  sase bead attachment push\n"
            "  sase bead attachment push sase-ab\n"
            "  sase bead attachment purge sase-ab shot.png -r 'contains a secret'\n"
            "  sase bead attachment prune\n"
            "  sase bead attachment unpublish sase-ab shot.png -y"
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    attachment_subparsers = parser.add_subparsers(dest="attachment_action")
    list_parser = attachment_subparsers.add_parser(
        "list",
        help="List attachment snapshots",
        description=(
            "List attachment snapshots on one bead, or on every bead when no "
            "ID is given. Text output shows one descriptor per attachment "
            "plus the cached view path or an unavailable marker."
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    list_parser.add_argument(
        "id",
        nargs="?",
        help="Full or shorthand issue ID",
    )
    list_parser.add_argument(
        "-j",
        "--json",
        dest="json",
        action="store_true",
        help="Emit machine-readable attachment data",
    )
    open_parser = attachment_subparsers.add_parser(
        "open",
        help="Open one attachment in the terminal viewer",
        description=(
            "Materialize the extension-preserving local view and open it in "
            "the terminal viewer, with n/p across all viewable attachments "
            "on the bead. With no name, open the only viewable attachment or "
            "list candidates. Fails with a clear unavailable error when no "
            "local object exists; it never fetches."
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    open_parser.add_argument("id", help="Full or shorthand issue ID")
    open_parser.add_argument(
        "name",
        nargs="?",
        help="Attachment name; omit to open the only viewable attachment",
    )
    path_parser = attachment_subparsers.add_parser(
        "path",
        help="Print the absolute local view path for one attachment",
        description=(
            "Materialize the extension-preserving local view and print its "
            "absolute path. Fetches the object from the shared store when "
            "needed, even above the auto-fetch cap. Fails with a clear "
            "unavailable error when the object cannot be fetched."
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    path_parser.add_argument("id", help="Full or shorthand issue ID")
    path_parser.add_argument("name", help="Attachment name")
    push_parser = attachment_subparsers.add_parser(
        "push",
        help="Push queued attachment uploads to the shared store",
        description=(
            "Drain the project attachment-upload outbox through the shared "
            "git store, then promote local-only objects that the store now "
            "accepts. With an ID, drain only digests referenced by that "
            "bead; without one, drain the project outbox. "
            "It never authors notes."
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    push_parser.add_argument(
        "id",
        nargs="?",
        help="Full or shorthand issue ID to scope the drain",
    )
    purge_parser = attachment_subparsers.add_parser(
        "purge",
        help="Purge one attachment behind tombstones",
        description=(
            "Remove one attachment's bytes everywhere while leaving every "
            "bead event untouched: a tombstone goes to each configured "
            "shared store, the local object and its views are deleted, and "
            "a local tombstone is recorded. Notes keep their text and "
            "render (purged); fetches refuse the digest. Prints the manual "
            "history-erasure procedure; it is never automated. "
            "It never authors notes."
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    purge_parser.add_argument("id", help="Full or shorthand issue ID")
    purge_parser.add_argument("name", help="Attachment name to purge")
    purge_parser.add_argument(
        "-r",
        "--reason",
        dest="reason",
        required=True,
        help="Why the bytes are purged (recorded in the tombstone)",
    )
    purge_parser.add_argument(
        "-y",
        "--yes",
        dest="yes",
        action="store_true",
        help="Purge without an interactive confirmation",
    )
    prune_parser = attachment_subparsers.add_parser(
        "prune",
        help="Prune the local attachment cache to its budget",
        description=(
            "Evict cached objects confirmed present in a shared store, "
            "oldest views first, to fit under "
            "bead.attachments.local_cache_max_bytes. A dry-run plan prints "
            "by default; -y applies it. Pending-upload and local-only "
            "objects are never evicted."
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    prune_parser.add_argument(
        "-y",
        "--yes",
        dest="yes",
        action="store_true",
        help="Evict the planned objects instead of a dry run",
    )
    publish_parser = attachment_subparsers.add_parser(
        "publish",
        help="Publish one note attachment to the public store",
        description=(
            "Widen one note attachment to public: rescan with the current "
            "scanner rules, upload the bytes to the public attachments "
            "sidecar, and append NoteEdited with visibility public and the "
            "note text unchanged. Human-only: refused inside an agent run "
            "except as an approved gate option. Note attachments only; +1 "
            "evidence is refused."
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    publish_parser.add_argument("id", help="Full or shorthand issue ID")
    publish_parser.add_argument("name", help="Attachment name to publish")
    publish_parser.add_argument(
        "-y",
        "--yes",
        dest="yes",
        action="store_true",
        help="Publish without an interactive confirmation",
    )
    unpublish_parser = attachment_subparsers.add_parser(
        "unpublish",
        help="Unpublish one note attachment back to private",
        description=(
            "Narrow one note attachment to private: ensure a private copy "
            "exists, remove the object from the public tree with a withdraw "
            "commit (no tombstone), and append NoteEdited with visibility "
            "private and the note text unchanged. Narrowing, so agents may "
            "run it. Note attachments only; +1 evidence is refused."
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    unpublish_parser.add_argument("id", help="Full or shorthand issue ID")
    unpublish_parser.add_argument("name", help="Attachment name to unpublish")
    unpublish_parser.add_argument(
        "-y",
        "--yes",
        dest="yes",
        action="store_true",
        help="Unpublish without an interactive confirmation",
    )


def register_bead_note_parser(
    subparsers: argparse._SubParsersAction,
) -> None:
    """Register ``sase bead note``."""
    parser = subparsers.add_parser(
        "note",
        help="Append, edit, or retract an attributed note entry",
        epilog=(
            "Visibility (agents): @<path> attachments get an automatic "
            "audience decision — clean workspace files go public, "
            "everything uncertain stays private. Pass -K/--private for "
            "secrets, env dumps, owner-only files, personal or config "
            "files, and media not produced in this run. Filenames and note "
            "prose stay as public as the bead even when bytes stay "
            "private, so prefer short excerpts over raw dumps. Never pass "
            "-W/--public as an agent; offer `sase bead attachment publish "
            "<id> <name>` to the user through /sase_gate instead."
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("id", help="Full or shorthand issue ID")
    parser.add_argument(
        "text",
        nargs="*",
        help=(
            "Note text to append. Inside note text, @<path> attaches a "
            "snapshot of that file "
            "(the bead keeps the exact bytes on every machine). "
            "Accepted forms: @./shot.png, @~/logs/crash.log, "
            '@/tmp/trace.json, @docs/plan.md, @"name with spaces.png", '
            "or a bare @name.ext for a known file type. Write @@ where you "
            "need a literal @ that would otherwise start a reference. "
            "me@host, @large, and @research:… citations never need "
            "escaping. A note argument that is only @<file> still reads "
            "the note's text from that file. To attach files without "
            "prose, use `sase bead attach`. Required to append or with "
            "--edit; omit with --remove"
        ),
    )
    parser.add_argument(
        "-a",
        "--author",
        metavar="NAME",
        help="Author recorded on the entry (default: current agent, else store owner)",
    )
    parser.add_argument(
        "-S",
        "--allow-sensitive",
        dest="allow_sensitive",
        action="store_true",
        help=("Attach files from sensitive paths"),
    )
    parser.add_argument(
        "-L",
        "--local-only",
        dest="local_only",
        action="store_true",
        help=("Keep new attachments on this machine without uploading"),
    )
    parser.add_argument(
        "-K",
        "--private",
        dest="private",
        action="store_true",
        help=("Store new attachments privately"),
    )
    parser.add_argument(
        "-W",
        "--public",
        dest="public",
        action="store_true",
        help=("Request public attachments (needs confirmation)"),
    )
    parser.add_argument(
        "-y",
        "--yes",
        dest="yes",
        action="store_true",
        help=("Confirm a human public widening without a prompt"),
    )
    edit_group = parser.add_mutually_exclusive_group()
    edit_group.add_argument(
        "-e",
        "--edit",
        type=int,
        metavar="N",
        help=(
            "Rewrite note #N (the ordinal shown by `sase bead read`); "
            "re-read `read` after any edit or removal, since ordinals shift"
        ),
    )
    edit_group.add_argument(
        "-i",
        "--interrupt",
        action="store_true",
        help=(
            "Stop the monitor the bead's assigned agent is waiting on and start "
            "the agent again with this note (people only, on the machine running "
            "the monitor)"
        ),
    )
    edit_group.add_argument(
        "-x",
        "--remove",
        type=int,
        metavar="N",
        help=(
            "Retract note #N (the ordinal shown by `sase bead read`); "
            "`sase bead history` keeps the retracted record"
        ),
    )
