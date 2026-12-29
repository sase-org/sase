"""Build the ``sase memory`` commands that read/show output suggests.

Every suggestion must work when pasted unchanged and must reach the memory it
was printed for. Output about another project therefore repeats how that
project was named, and a link that leads to a home note drops it again.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
import shlex
from typing import TYPE_CHECKING, Literal

from sase.memory.paths import CANONICAL_MEMORY_RELATIVE_ROOT

if TYPE_CHECKING:
    # The read log imports this module on cold paths that must not load webs.
    from sase.memory.link_resolve import MemoryLinkTarget

MemoryCommandVerb = Literal["read", "show"]


@dataclass(frozen=True, slots=True)
class MemoryCommands:
    """How the commands printed for one batch address the memory they read.

    The default addresses the caller's own memory, which needs no qualifier.
    ``project_ref`` is the ``-p`` value that reaches another project; when no
    such value works, ``checkout`` names the directory to run from instead.

    ``home_notes`` and ``home_webs`` hold the note paths and web slugs that come
    from home memory. ``reader_roots`` are the directories the reader may paste
    a command into, whose own files hide a home note of the same name.
    """

    foreign: bool = False
    project_ref: str | None = None
    checkout: Path | None = None
    verb: MemoryCommandVerb = "read"
    home_notes: frozenset[str] = frozenset()
    home_webs: frozenset[str] = frozenset()
    home_root: Path | None = None
    reader_roots: tuple[Path, ...] = ()

    def command(
        self,
        *selectors: str,
        home: bool = False,
        verb: MemoryCommandVerb | None = None,
        flags: Iterable[str] = (),
    ) -> str:
        """Return the command that prints *selectors*, unquoted placeholders kept."""
        directory = self.checkout
        project_ref = self.project_ref
        if home:
            directory = self._home_directory(selectors)
            project_ref = None
        # A home read is always recordable, whatever the batch itself needs.
        resolved_verb = verb or ("read" if home else self.verb)
        parts = ["sase", "memory", resolved_verb]
        if project_ref is not None:
            parts.extend(["-p", shlex.quote(project_ref)])
        parts.extend(flags)
        parts.extend(_quoted_selector(selector) for selector in selectors)
        if resolved_verb == "read":
            parts.extend(["-r", '"<why>"'])
        command = " ".join(parts)
        if directory is None:
            return command
        return f"(cd {shlex.quote(str(directory))} && {command})"

    def is_home_target(self, target: MemoryLinkTarget) -> bool:
        """Return whether a link from another project's memory leads to home."""
        if not self.foreign:
            return False
        if target.kind == "strand":
            return target.scope == "home"
        if target.kind == "note":
            return target.note.relative_path in self.home_notes
        if target.kind == "descriptor":
            return target.web.slug in self.home_webs
        return False

    def _home_directory(self, selectors: tuple[str, ...]) -> Path | None:
        """Return home when the reader's own memory would answer instead."""
        if self.home_root is None:
            return None
        hidden = any(
            (root / CANONICAL_MEMORY_RELATIVE_ROOT / _selector_file(item)).exists()
            for root in self.reader_roots
            if root != self.home_root
            for item in selectors
        )
        return self.home_root if hidden else None


def _selector_file(selector: str) -> str:
    """Return the memory-root-relative file one selector is answered from."""
    prefix, separator, name = selector.partition(":")
    if not separator:
        name = PurePosixPath(selector).name
        return name if name.endswith(".md") else f"{name}.md"
    if prefix == "roster":
        return f"{name}.md"
    return f"{prefix}/{name}.md"


def _quoted_selector(selector: str) -> str:
    """Quote *selector* unless it holds a ``<placeholder>`` for the reader."""
    return selector if "<" in selector else shlex.quote(selector)


OWN_MEMORY_COMMANDS = MemoryCommands()


__all__ = [
    "OWN_MEMORY_COMMANDS",
    "MemoryCommandVerb",
    "MemoryCommands",
]
