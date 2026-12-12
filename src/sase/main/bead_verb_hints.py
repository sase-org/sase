"""Hints for ``sase bead`` verbs that agents invent.

These are not aliases: the verb still fails with a usage error, but the message
names the command that does what the verb promised instead of listing every verb.
"""

from __future__ import annotations

from collections.abc import Sequence

_READ_NOTES = (
    ("see notes", 'sase bead read <id> -r "<why>"'),
    ("add a note", 'sase bead note <id> "<text>"'),
)
_READ_DESCENDANTS = (
    ("read an epic and its children", 'sase bead read "<epic-id>.." -r "<why>"'),
)
_DEPENDENCIES = (
    ("list dependencies", "sase bead dep list <id>"),
    ("walk the dependency tree", "sase bead dep tree <id>"),
)
_READ_ONE = (("read a bead", 'sase bead read <id> -r "<why>"'),)
_SEARCH = (("search beads", "sase bead search <text>"),)
_HELP = (
    ("learn the workflow", "sase bead onboard"),
    ("list every verb", "sase bead -h"),
)

BEAD_VERB_HINTS: dict[str, tuple[tuple[str, str], ...]] = {
    "children": _READ_DESCENDANTS,
    "comments": _READ_NOTES,
    "deps": _DEPENDENCIES,
    "descendants": _READ_DESCENDANTS,
    "find": _SEARCH,
    "get": _READ_ONE,
    "help": _HELP,
    "journal": _READ_NOTES,
    "notes": _READ_NOTES,
    "prime": _HELP,
    "query": _SEARCH,
    "status": _READ_ONE,
    "tree": _DEPENDENCIES,
    "view": _READ_ONE,
}


def bead_verb_hint(argv: Sequence[str], command_index: int | None) -> str | None:
    """Return the error for a known invented verb in root *argv*, else None.

    *command_index* is the position of the root command word in *argv*.
    """
    if command_index is None:
        return None
    command = list(argv[command_index : command_index + 2])
    if len(command) != 2 or command[0] != "bead":
        return None
    hints = BEAD_VERB_HINTS.get(command[1])
    if hints is None:
        return None
    lines = [f"sase bead: error: there is no {command[1]!r} verb; use:"]
    width = max(len(purpose) for purpose, _ in hints) + 1
    lines.extend(f"  {purpose + ':':<{width}} {line}" for purpose, line in hints)
    return "\n".join(lines) + "\n"


__all__ = ["BEAD_VERB_HINTS", "bead_verb_hint"]
