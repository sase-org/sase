"""Shared types and selector classification for memory selector resolution."""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Literal

from sase.core.glossary_facade import GlossarySpanKind
from sase.memory.commands import OWN_MEMORY_COMMANDS, MemoryCommands
from sase.memory.link_resolve import (
    MemoryLinkTarget,
    MemoryNoteLinkTarget,
    MemoryStrandLinkTarget,
    UnresolvedMemoryLinkTarget,
)
from sase.memory.links import MemoryLink
from sase.memory.notes import MemoryNote
from sase.memory.read_log import MemoryReadError
from sase.memory.render import ResolvedMemoryNote, ResolvedMemoryNoteLink
from sase.memory.selector_postprocess import MemorySelectorBatchUnit
from sase.memory.web import MemoryStrand, MemoryWeb, WebScope

if TYPE_CHECKING:
    from sase.memory.agents_view import ResolvedAgentsView
    from sase.memory.read_target import MemoryReadTarget

MemorySelectorKind = Literal["note", "web", "strand"]


class MemorySelectorError(MemoryReadError):
    """Raised when a memory selector in a read/show batch cannot be resolved."""


#: The reserved ``roster:`` selector prefix for audited on-demand roster reads.
ROSTER_SELECTOR_PREFIX = "roster"

#: The ``AGENTS.md`` selector for a project's trimmed (or raw) rules view.
AGENTS_VIEW_SELECTOR = "AGENTS.md"


@dataclass(frozen=True, slots=True)
class AgentsViewSelector:
    """The ``AGENTS.md`` project-rules view selector."""

    raw: str


@dataclass(frozen=True, slots=True)
class NoteSelector:
    raw: str
    path: str


@dataclass(frozen=True, slots=True)
class WebSelector:
    raw: str
    web_slug: str


@dataclass(frozen=True, slots=True)
class StrandSelector:
    raw: str
    web_slug: str
    keyword: str


@dataclass(frozen=True, slots=True)
class RosterSelector:
    """One audited ``roster:<web>`` catalog read selector."""

    raw: str
    web_slug: str


@dataclass(frozen=True, slots=True)
class MemoryWebReadLink:
    """One authored link from a rendered strand, classified for output."""

    target: MemoryLinkTarget
    kind: Literal["inline", "reference"]


@dataclass(frozen=True, slots=True)
class ResolvedNoteLinks:
    """Authored flat-note links split into render and reference targets."""

    links: tuple[ResolvedMemoryNoteLink, ...]
    inline_notes: tuple[ResolvedMemoryNote, ...]
    references: tuple[MemoryLinkTarget, ...]


@dataclass(frozen=True, slots=True)
class PendingNoteStrandRoot:
    """One flat-note inline link to a web strand awaiting section rendering."""

    source_note: MemoryNote
    target: MemoryStrandLinkTarget
    link: MemoryLink


@dataclass(slots=True)
class NoteInlineContext:
    """Mutable cross-batch state for flat-note inline resolution."""

    pending_strand_roots: list[PendingNoteStrandRoot]
    commands: MemoryCommands = OWN_MEMORY_COMMANDS
    allow_core: bool = False


@dataclass(frozen=True, slots=True)
class MemoryWebReadNode:
    """One strand printed as part of a resolved web section."""

    strand: MemoryStrand
    scope: WebScope
    origin: Literal["requested", "related"]
    depth: int
    referrer: tuple[str, str, GlossarySpanKind] | None
    also_referenced_by: tuple[str, ...]
    links: tuple[MemoryWebReadLink, ...] = ()


@dataclass(frozen=True, slots=True)
class MemoryWebReadSection:
    """Every strand read from one web in a batch, in closure order."""

    web: MemoryWeb
    nodes: tuple[MemoryWebReadNode, ...]
    depth_limit: int | None
    truncated: bool
    resolved_links: tuple[MemoryLinkTarget, ...] = ()


@dataclass(frozen=True, slots=True)
class MemoryWebRosterSection:
    """One audited ``roster:<web>`` catalog read in a resolved batch.

    Unlike :class:`MemoryWebReadSection`, a roster section carries no strand
    bodies — only the merged web the roster renders from.
    """

    web: MemoryWeb
    scope: WebScope = "project"


@dataclass(frozen=True, slots=True)
class ResolvedMemorySelectorBatch:
    """A fully resolved, not-yet-rendered ``memory read``/``show`` batch."""

    project_name: str
    notes: tuple[ResolvedMemoryNote, ...]
    web_sections: tuple[MemoryWebReadSection, ...]
    selectors: tuple[str, ...]
    depth: int | None
    has_note_selector: bool
    has_web_selector: bool
    has_strand_selector: bool
    render_units: tuple[MemorySelectorBatchUnit, ...] = ()
    rosters: tuple[MemoryWebRosterSection, ...] = ()
    agents_view: ResolvedAgentsView | None = None
    target: MemoryReadTarget | None = None
    commands: MemoryCommands = OWN_MEMORY_COMMANDS

    @property
    def kind(self) -> MemorySelectorKind:
        if self.has_web_selector or self.has_roster_selector:
            return "web"
        if self.has_strand_selector:
            return "strand"
        return "note"

    @property
    def has_roster_selector(self) -> bool:
        return bool(self.rosters)

    @property
    def is_single_note(self) -> bool:
        return (
            len(self.notes) == 1
            and not self.web_sections
            and not self.rosters
            and self.agents_view is None
        )

    @property
    def is_single_agents_view(self) -> bool:
        return (
            self.agents_view is not None
            and not self.notes
            and not self.web_sections
            and not self.rosters
        )


@dataclass(frozen=True, slots=True)
class ResolvedStrandLink:
    """One authored link from a strand, resolved against the read universe."""

    strand: MemoryStrand
    link: MemoryLink
    inline: bool
    target: MemoryLinkTarget


def memory_selector_error(message: str, reason: str) -> MemorySelectorError:
    """Build a selector error carrying an explicit structured reason."""
    exc = MemorySelectorError(message)
    try:
        exc.reason = reason  # type: ignore[attr-defined]
    except Exception:
        pass
    return exc


MemorySelector = (
    AgentsViewSelector | NoteSelector | WebSelector | StrandSelector | RosterSelector
)


def classify_selector(raw: str) -> MemorySelector:
    """Classify one user-supplied view, flat-note, web, strand, or roster selector."""
    stripped = raw.strip()
    if not stripped:
        raise memory_selector_error(
            "memory selector must not be empty", "invalid_syntax"
        )
    if stripped == AGENTS_VIEW_SELECTOR:
        return AgentsViewSelector(raw=raw)
    if ":" in stripped:
        web_part, _, keyword_part = stripped.partition(":")
        web_part = web_part.strip()
        keyword_part = keyword_part.strip()
        if web_part == ROSTER_SELECTOR_PREFIX:
            if not keyword_part:
                raise memory_selector_error(
                    f"invalid memory selector: {raw!r}", "invalid_syntax"
                )
            return RosterSelector(raw=raw, web_slug=keyword_part)
        if not web_part or not keyword_part:
            raise memory_selector_error(
                f"invalid memory selector: {raw!r}", "invalid_syntax"
            )
        return StrandSelector(raw=raw, web_slug=web_part, keyword=keyword_part)
    if stripped.endswith(".md"):
        return NoteSelector(raw=raw, path=stripped)
    return WebSelector(raw=raw, web_slug=stripped)


def link_target_key(target: MemoryLinkTarget) -> str:
    """Return a stable identity key for a resolved or unresolved link target."""
    if isinstance(target, UnresolvedMemoryLinkTarget):
        return f"unresolved:{target.raw}"
    return f"{target.kind}:{target.address}"


def always_reference_target(
    target: MemoryLinkTarget, commands: MemoryCommands = OWN_MEMORY_COMMANDS
) -> bool:
    """Return whether *target* cannot be expanded into a read result.

    Another project's core notes expand, because the reader does not have them.
    Home memory linked from there never does: it is not that project's memory.
    """
    from sase.memory.link_resolve import MemoryWebDescriptorLinkTarget

    if isinstance(target, MemoryWebDescriptorLinkTarget):
        return True
    if isinstance(target, MemoryNoteLinkTarget):
        if commands.foreign and not commands.is_home_target(target):
            return False
        return target.note.type == "core" or commands.is_home_target(target)
    return commands.is_home_target(target)
