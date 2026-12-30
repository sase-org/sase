"""Argument parser definition for the ``sase memory`` command group."""

import argparse

from sase.main.parser_bead_common import nonnegative_int
from sase.main.parser_init import add_enable_project_memory_argument


def register_memory_parser(subparsers: argparse._SubParsersAction) -> None:
    """Register the ``memory`` command group."""
    memory_parser = subparsers.add_parser(
        "memory",
        help="Inspect and initialize SASE memory context",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        description=(
            "Inspect SASE memory context. With no subcommand, defaults to "
            "`sase memory list`."
        ),
        epilog=(
            "examples:\n"
            "  sase memory read generated_skills.md --reason "
            '"Need generated skill context"\n'
            '  sase memory read glossary:stitch -r "Need the stitch vocabulary"\n'
            "  sase memory show generated_skills.md\n"
            "  sase memory web list\n"
            "  sase memory web show glossary\n"
            "  sase memory log\n"
            "  sase memory log --include glossary\n"
            "  sase memory log --path generated_skills.md\n"
            "  sase memory log --id <read-id>"
        ),
    )
    memory_subparsers = memory_parser.add_subparsers(
        dest="memory_subcommand",
        help="Memory subcommands",
        required=False,
    )

    init_parser = memory_subparsers.add_parser(
        "init",
        help="Create or refresh memory files, AGENTS.md, and provider shims",
        description=(
            "Create or refresh SASE memory files, managed AGENTS.md, and "
            "provider instruction shims. `sase init memory` is a compatibility "
            "alias for this command."
        ),
    )
    init_parser.add_argument(
        "-c",
        "--check",
        action="store_true",
        help="Report memory initialization drift without writing files",
    )
    init_parser.add_argument(
        "-d",
        "--diff",
        action="store_true",
        help="Show full file diffs for planned memory changes",
    )
    add_enable_project_memory_argument(init_parser)
    init_parser.add_argument(
        "-m",
        "--message",
        metavar="MESSAGE",
        help=(
            "Commit subject for folding eligible memory and generated-change source edits; a "
            "`docs(memory):` tag is added if omitted"
        ),
    )
    init_parser.add_argument(
        "-C",
        "--no-commit",
        action="store_true",
        help="Skip the project git commit/push sequence",
    )

    memory_subparsers.add_parser(
        "list",
        help="Show loaded, referenced, available, and missing memory files",
        description=(
            "Show the memory files visible from the current launch context, "
            "including loaded @ references, referenced-only plain memory paths, "
            "available files, and missing references."
        ),
    )

    read_parser = memory_subparsers.add_parser(
        "read",
        help="Read and audit one or more memory selectors",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        description=(
            "Resolve one or more memory selectors from project sase/memory/, "
            "falling back to ~/sase/memory/ when the project file is absent. "
            "A selector is a flat note name (generated_skills.md), AGENTS.md "
            "(another project's trimmed rules view, or raw AGENTS.md when a "
            "repo has no sase/memory/), a bare memory-web name (glossary, "
            "every strand), a web:keyword strand reference (glossary:stitch), "
            "or a roster:<web> catalog read (roster:glossary, titles and "
            "summaries, no bodies). The whole batch is resolved before "
            "anything is printed or logged, so one unknown selector fails the "
            "entire request. Leading YAML frontmatter is stripped from notes, "
            "child notes are listed when present, and each read appends one "
            "attributable audit log row. Identical to `sase memory show` "
            "except that it requires a reason, refuses your own project's "
            "AGENTS.md, and records an audited read before printing. A bare "
            "web selector for a web whose roster loads on demand is refused "
            "unless -a/--all-strands is passed."
        ),
        epilog=(
            "examples:\n"
            "  sase memory read generated_skills.md --reason "
            '"Need generated skill context"\n'
            '  sase memory read glossary:stitch -r "Need the stitch/patch vocabulary"\n'
            '  sase memory read glossary cli_rules.md -r "Need everything"\n'
            '  sase memory read roster:glossary -r "Need the glossary catalog"\n'
            '  sase memory read -p +bob-cli AGENTS.md -r "Need bob-cli project rules"\n'
            '  sase memory read -p +bob-cli docs.md -r "The change edits its docs"'
        ),
    )
    _add_memory_view_arguments(read_parser, require_reason=True)

    show_parser = memory_subparsers.add_parser(
        "show",
        help="Print one or more memory selectors without recording a read",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        description=(
            "Resolve one or more memory selectors exactly like "
            "`sase memory read` — project sase/memory/ first, then "
            "~/sase/memory/ — strip leading YAML frontmatter from notes, and "
            "append the `## Children` section when children exist. Unlike "
            "`read`, this command records no audit event, so agents "
            "consulting memory to do work must use `sase memory read` "
            "instead."
        ),
        epilog=(
            "examples:\n"
            "  sase memory show generated_skills.md\n"
            "  sase memory show sase_beads.md -f rich\n"
            "  sase memory show glossary:stitch -f json\n"
            "  sase memory show glossary -d 0\n"
            "  sase memory show roster:glossary\n"
            "  sase memory show AGENTS.md\n"
            "  sase memory show -p +bob-cli AGENTS.md\n"
            "  sase memory show -p +bob-cli docs.md"
        ),
    )
    _add_memory_view_arguments(show_parser)

    history_parser = memory_subparsers.add_parser(
        "history",
        help="Browse committed memory and instruction-file history",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        description=(
            "Browse the committed history of SASE memory notes, webs, strands, "
            "and agent instruction files (AGENTS.md plus its provider shims, "
            "project and home). With no selector, shows the cross-file "
            "changes feed; with selectors, shows each subject's timeline. "
            "Viewing history never records an audited read."
        ),
        epilog=(
            "examples:\n"
            "  sase memory history\n"
            "  sase memory history gotchas.md\n"
            "  sase memory history glossary:stitch -A v7\n"
            "  sase memory history AGENTS.md -d\n"
            "  sase memory history tui.md -f json\n"
            "  sase memory history -S home --since 2026-09-01 -l 20"
        ),
    )
    history_parser.add_argument(
        "selectors",
        metavar="SELECTOR",
        nargs="*",
        help=(
            "Memory or instruction selectors: a flat note name (tui.md), a "
            "repo-relative path (sase/memory/tui.md), a bare web name "
            "(glossary), a web:keyword strand reference (glossary:stitch), an "
            "instruction path (AGENTS.md, CLAUDE.md, subdir/AGENTS.md, "
            "~/AGENTS.md), or a historical name (build_and_run.md). With no "
            "selector, shows the changes feed."
        ),
    )
    history_parser.add_argument(
        "-a",
        "--all",
        action="store_true",
        help="Show hidden versions (moves, reflows) and regen-only changesets",
    )
    history_parser.add_argument(
        "-A",
        "--at",
        metavar="REV",
        default=None,
        help=(
            "Show one version: an ordinal (7 or v7), ~N (~1 is newest), a "
            "commit SHA prefix, blob:OID (a full blob OID or a unique "
            "prefix of at least 7 hex characters), now for the worktree "
            "file, or a YYYY-MM-DD date (latest version at or before it)"
        ),
    )
    history_parser.add_argument(
        "-d",
        "--diff",
        action="store_true",
        help="Show the change instead of the body",
    )
    history_parser.add_argument(
        "-f",
        "--format",
        choices=("json", "pager", "text"),
        default=None,
        help=(
            "Output format (default: pager on a TTY, else text). json emits "
            "the Rust wire unchanged; text prints timelines and bodies."
        ),
    )
    history_parser.add_argument(
        "-l",
        "--limit",
        type=nonnegative_int,
        default=None,
        metavar="N",
        help="Keep at most N feed changesets or timeline versions",
    )
    history_parser.add_argument(
        "-m",
        "--mark-reviewed",
        action="store_true",
        help=(
            "Mark the shown scopes reviewed through their newest "
            "changesets (feed mode only; an error with selectors)"
        ),
    )
    history_parser.add_argument(
        "-p",
        "--project",
        metavar="REF",
        default=None,
        help="Project to resolve memory from (default: infer from current directory)",
    )
    history_parser.add_argument(
        "-s",
        "--since",
        metavar="DATE",
        default=None,
        help="Only include changes at or after YYYY-MM-DD",
    )
    history_parser.add_argument(
        "-S",
        "--scope",
        choices=("all", "home", "project"),
        default="all",
        help="History scopes to query (default: all)",
    )

    _register_memory_web_parser(memory_subparsers)

    log_parser = memory_subparsers.add_parser(
        "log",
        help="Summarize or inspect auditable reference memory reads",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        description=(
            "Summarize auditable reference memory reads recorded by "
            "`sase memory read`, or inspect matching read events with "
            "--path, --agent, or --id. The log covers every read of one "
            "project's memory, by agents of any project. Reads that the "
            "project's own agents made of other memory follow in a second "
            "table."
        ),
        epilog=(
            "examples:\n"
            "  sase memory log\n"
            "  sase memory log --path generated_skills.md\n"
            "  sase memory log --id <read-id>\n"
            "  sase memory log -p <project>\n"
            "  sase memory log -p home"
        ),
    )
    log_parser.add_argument(
        "--path",
        metavar="MEMORY_PATH",
        help="Only include reads for the given memory-relative path",
    )
    log_parser.add_argument(
        "--agent",
        metavar="AGENT_NAME",
        help="Only include reads by the given agent",
    )
    log_parser.add_argument(
        "--id",
        metavar="READ_ID",
        help="Show one memory read event by id or unambiguous id prefix",
    )
    log_parser.add_argument(
        "--include",
        action="append",
        choices=("glossary",),
        default=[],
        metavar="KIND",
        help=(
            "Include additional audit events: 'glossary' folds in the "
            "legacy sase glossary read audit log"
        ),
    )
    log_parser.add_argument(
        "--json",
        action="store_true",
        help="Emit deterministic machine-readable JSON",
    )
    log_parser.add_argument(
        "-p",
        "--project",
        metavar="REF",
        default=None,
        help=(
            "Project whose memory reads to show, or 'home' "
            "(default: infer from current directory)"
        ),
    )


def _add_memory_view_arguments(
    parser: argparse.ArgumentParser, *, require_reason: bool = False
) -> None:
    parser.add_argument(
        "selectors",
        metavar="selector",
        nargs="+",
        help=(
            "One or more selectors: a flat note name (generated_skills.md), "
            "AGENTS.md (a project's trimmed rules view, or raw AGENTS.md "
            "without sase/memory/), a bare memory-web name (glossary), a "
            "web:keyword strand reference (glossary:stitch), or a "
            "roster:<web> catalog read (roster:glossary)"
        ),
    )
    parser.add_argument(
        "-a",
        "--all-strands",
        action="store_true",
        help=(
            "Let a bare web selector print every strand body, even for a web "
            "whose roster loads on demand"
        ),
    )
    parser.add_argument(
        "-d",
        "--depth",
        type=nonnegative_int,
        default=None,
        metavar="N",
        help=(
            "Cap link/mention closure recursion depth (default: unlimited); "
            "-d 0 prints only the requested selectors and lists every link "
            "as a reference"
        ),
    )
    parser.add_argument(
        "-f",
        "--format",
        choices=("json", "markdown", "rich"),
        default="markdown",
        help="Output format (default: markdown)",
    )
    parser.add_argument(
        "-p",
        "--project",
        metavar="REF",
        default=None,
        help=(
            "Read another project's own memory, core notes included and home "
            "notes excluded. REF is a project name, alias, or +name, or a repo "
            "this run opened, which is read from the opened checkout (default: "
            "infer from current directory)"
        ),
    )
    if require_reason:
        parser.add_argument(
            "-r",
            "--reason",
            required=True,
            help="Non-empty reason for the audited memory read",
        )


def _register_memory_web_parser(
    memory_subparsers: argparse._SubParsersAction,
) -> None:
    """Register the ``memory web`` command group."""
    web_parser = memory_subparsers.add_parser(
        "web",
        help="List and inspect memory webs and their strands",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        description=(
            "Inspect memory webs — keyed strand collections addressed with "
            "`sase memory read <web>:<keyword>`. Running `sase memory web` "
            "defaults to `sase memory web list`."
        ),
        epilog=(
            "examples:\n"
            "  sase memory web list\n"
            "  sase memory web show glossary\n"
            "  sase memory web show glossary stitch -b"
        ),
    )
    web_subparsers = web_parser.add_subparsers(
        dest="memory_web_subcommand",
        help="Memory web subcommands",
    )

    list_parser = web_subparsers.add_parser(
        "list",
        help="List memory webs for a project",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        description=(
            "List discovered memory webs: name, scope, strand count, roster, "
            "and description."
        ),
        epilog=("examples:\n  sase memory web list\n  sase memory web list -f json"),
    )
    list_parser.add_argument(
        "-f",
        "--format",
        choices=("json", "names", "table"),
        default="table",
        help="Output format (default: table)",
    )
    _add_web_project_option(list_parser)

    show_parser = web_subparsers.add_parser(
        "show",
        help="Show one web's filterable strand index",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        description=(
            "Print one web's strand index: keyword, slug, aliases, "
            "mention-reference count, and summary, optionally filtered by "
            "PATTERN. This is the index; `sase memory show <web>:<keyword>` "
            "is the content read. For the audited catalog read, use "
            '`sase memory read roster:<web> -r "<why>"`.'
        ),
        epilog=(
            "examples:\n"
            "  sase memory web show glossary\n"
            "  sase memory web show glossary stitch\n"
            "  sase memory web show glossary -b -f json"
        ),
    )
    show_parser.add_argument(
        "web",
        metavar="WEB",
        help="Memory web slug to inspect",
    )
    show_parser.add_argument(
        "pattern",
        metavar="PATTERN",
        nargs="?",
        default=None,
        help="Case-insensitive substring filter over keywords and aliases",
    )
    show_parser.add_argument(
        "-b",
        "--bodies",
        action="store_true",
        help="Extend PATTERN matching into strand bodies",
    )
    show_parser.add_argument(
        "-f",
        "--format",
        choices=("json", "names", "table"),
        default="table",
        help="Output format (default: table)",
    )
    _add_web_project_option(show_parser)


def _add_web_project_option(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "-p",
        "--project",
        metavar="REF",
        default=None,
        help="Project to resolve memory webs from (default: infer from current directory)",
    )
