"""Rendering for a resolved ``memory read``/``show`` selector batch.

A batch of exactly one note selector renders byte-identically to today's
single-note :func:`~sase.memory.render.render_memory_note`, so every
existing note-only consumer sees no change. Any batch that includes a web or
strand selector — or more than one note — renders through the combined
batch shapes here instead.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import TYPE_CHECKING, Literal

from rich.console import Console, Group, RenderableType
from rich.markdown import Markdown
from rich.padding import Padding
from rich.table import Table
from rich.text import Text

from sase.cli_show_palette import PATH_COLOR, SECTION_COLOR
from sase.memory.commands import MemoryCommands
from sase.memory.link_render import (
    linked_references_json,
    linked_references_markdown,
    linked_references_renderable,
    memory_links_json,
)
from sase.memory.read_target import MemoryReadTarget
from sase.memory.render import (
    MemoryShowFormat,
    ResolvedMemoryNote,
    memory_child_json,
    memory_note_children,
    memory_note_json_payload,
    memory_note_markdown,
    render_memory_note,
)
from sase.memory.selector import (
    MemorySelectorBatchUnit,
    MemoryWebReadNode,
    MemoryWebReadSection,
    MemoryWebRosterSection,
    ResolvedMemorySelectorBatch,
)
from sase.memory.selector_models import AGENTS_VIEW_SELECTOR
from sase.memory.web.lookup import ordered_web_strands
from sase.memory.web.roster import render_strand_roster
from sase.memory.web.supersession import StrandSupersession, parse_strand_supersession

if TYPE_CHECKING:
    from sase.memory.agents_view import ResolvedAgentsView

_ACCENT = SECTION_COLOR


def render_memory_selector_batch(
    batch: ResolvedMemorySelectorBatch,
    *,
    output_format: MemoryShowFormat,
    console: Console | None = None,
) -> None:
    """Print *batch* to stdout in the requested format."""
    if batch.is_single_note and batch.target is None:
        render_memory_note(batch.notes[0], output_format=output_format, console=console)
        return

    if output_format == "json":
        if batch.is_single_note:
            payload = memory_note_json_payload(batch.notes[0])
        elif batch.is_single_agents_view:
            from sase.memory.agents_view_render import agents_view_json_payload

            assert batch.agents_view is not None
            payload = agents_view_json_payload(batch.agents_view)
        else:
            payload = _batch_json_payload(batch)
        if batch.target is not None:
            payload["target"] = _target_json(batch.target)
        json.dump(payload, sys.stdout, indent=2, sort_keys=True)
        sys.stdout.write("\n")
        return

    if output_format == "markdown":
        sys.stdout.write(memory_selector_batch_markdown(batch))
        return

    target = console or Console()
    if batch.target is not None:
        target.print(Text(_target_line(batch.target), style="dim"))
    for item in _render_items(batch):
        if isinstance(item, ResolvedMemoryNote):
            render_memory_note(item, output_format="rich", console=target)
        elif isinstance(item, MemoryWebRosterSection):
            target.print(_roster_section_renderable(item, batch.commands))
        elif isinstance(item, MemoryWebReadSection):
            target.print(_web_section_renderable(item, batch.commands))
        else:
            from sase.memory.agents_view_render import agents_view_renderable

            target.print(
                agents_view_renderable(item, include_checkout_line=batch.target is None)
            )


def _target_line(target: MemoryReadTarget) -> str:
    """Name another project and say which of its checkouts was read."""
    if target.kind == "project":
        name = f"+{target.display_name}"
    else:
        name = f"{target.display_name} ({target.kind} repo)"
    if target.opened:
        source = "the checkout you opened"
    elif target.named:
        source = "its registered checkout"
    else:
        source = "the current directory"
    return f"Memory of {name}, read from {source}: {target.checkout}"


def _target_json(target: MemoryReadTarget) -> dict[str, object]:
    return {
        "key": target.key,
        "name": target.display_name,
        "kind": target.kind,
        "checkout": str(target.checkout),
        "opened": target.opened,
    }


# --- json -------------------------------------------------------------


def _batch_json_payload(batch: ResolvedMemorySelectorBatch) -> dict[str, object]:
    payload: dict[str, object] = {
        "project": batch.project_name,
        "selectors": list(batch.selectors),
        "depth": batch.depth,
        "notes": [_note_json(note) for note in batch.notes],
        "webs": [
            _web_section_json(section, batch.commands) for section in batch.web_sections
        ],
        "rosters": [_roster_json(roster) for roster in batch.rosters],
    }
    if batch.agents_view is not None:
        from sase.memory.agents_view_render import agents_view_json_payload

        payload["agents_view"] = agents_view_json_payload(batch.agents_view)
    return payload


def _note_json(note: ResolvedMemoryNote) -> dict[str, object]:
    memory_note = note.content.path.note
    return {
        "path": memory_note.relative_path,
        "canonical_path": note.content.path.canonical_path,
        "type": memory_note.type,
        "description": memory_note.description,
        "body": note.content.body,
        "byte_count": note.content.byte_count,
        "origin": note.origin,
        "links": memory_links_json(
            [(link.target, link.kind) for link in note.links]
            or [(link, "reference") for link in note.resolved_links]
        ),
        "inline_notes": [_note_json(inline_note) for inline_note in note.inline_notes],
        "children": [
            memory_child_json(note, child) for child in memory_note_children(note)
        ],
        "linked_references": linked_references_json(note.resolved_links, note.commands),
    }


def _roster_json(section: MemoryWebRosterSection) -> dict[str, object]:
    web = section.web
    strands = ordered_web_strands(web)
    return {
        "web": web.slug,
        "label": web.roster_label,
        "strand_noun": web.strand_noun,
        "count": len(strands),
        "roster": web.roster,
        "roster_loading": web.roster_loading,
        "read_when": list(web.roster_read_when),
        "entries": [
            {
                "number": number,
                "keyword": strand.keyword,
                "slug": strand.slug,
                "summary": strand.summary,
                "supersession": _supersession_json(parse_strand_supersession(strand)),
            }
            for number, strand in enumerate(strands, start=1)
        ],
        "markdown": render_strand_roster(web),
    }


def _web_section_json(
    section: MemoryWebReadSection, commands: MemoryCommands
) -> dict[str, object]:
    return {
        "web": section.web.slug,
        "strand_noun": section.web.strand_noun,
        "depth_limit": section.depth_limit,
        "truncated": section.truncated,
        "nodes": [_node_json(node) for node in section.nodes],
        "linked_references": linked_references_json(section.resolved_links, commands),
    }


def _node_json(node: MemoryWebReadNode) -> dict[str, object]:
    return {
        "slug": node.strand.slug,
        "keyword": node.strand.keyword,
        "aliases": list(node.strand.aliases),
        "summary": node.strand.summary,
        "body": node.strand.body,
        "origin": node.origin,
        "depth": node.depth,
        "scope": node.scope,
        "referrer": None if node.referrer is None else list(node.referrer),
        "also_referenced_by": list(node.also_referenced_by),
        "links": memory_links_json([(link.target, link.kind) for link in node.links]),
        "supersession": _supersession_json(parse_strand_supersession(node.strand)),
    }


def _supersession_json(
    supersession: StrandSupersession | None,
) -> dict[str, object] | None:
    if supersession is None:
        return None
    return {
        "status": supersession.status,
        "partial": supersession.partial,
        "superseded_by": list(supersession.superseded_by),
    }


# --- markdown -----------------------------------------------------------


def memory_selector_batch_markdown(batch: ResolvedMemorySelectorBatch) -> str:
    """Return the Markdown ``sase memory show`` prints for a selector batch."""
    if batch.is_single_note:
        markdown = memory_note_markdown(batch.notes[0])
    elif batch.is_single_agents_view:
        from sase.memory.agents_view_render import agents_view_markdown

        assert batch.agents_view is not None
        markdown = agents_view_markdown(
            batch.agents_view, include_checkout_line=batch.target is None
        )
    else:
        markdown = _batch_markdown(batch)
    if batch.target is None:
        return markdown
    return f"{_target_line(batch.target)}\n\n{markdown}"


_MARKDOWN_SECTION_RULE = "-" * 10


def _batch_markdown(batch: ResolvedMemorySelectorBatch) -> str:
    pieces: list[str] = []
    for item in _render_items(batch):
        if isinstance(item, ResolvedMemoryNote):
            pieces.append(_note_section_markdown(item))
        elif isinstance(item, MemoryWebRosterSection):
            pieces.append(_roster_section_markdown(item, batch.commands))
        elif isinstance(item, MemoryWebReadSection):
            pieces.append(_web_section_markdown(item, batch.commands))
        else:
            pieces.append(
                _agents_section_markdown(
                    item, include_checkout_line=batch.target is None
                )
            )
    return "\n".join(piece.rstrip("\n") for piece in pieces) + "\n"


def _render_items(
    batch: ResolvedMemorySelectorBatch,
) -> tuple[
    ResolvedAgentsView
    | ResolvedMemoryNote
    | MemoryWebReadSection
    | MemoryWebRosterSection,
    ...,
]:
    notes = {note.content.path.canonical_path: note for note in batch.notes}
    sections = {section.web.slug: section for section in batch.web_sections}
    rosters = {roster.web.slug: roster for roster in batch.rosters}
    units = batch.render_units or _legacy_render_units(batch)
    items: list[
        ResolvedAgentsView
        | ResolvedMemoryNote
        | MemoryWebReadSection
        | MemoryWebRosterSection
    ] = []
    for unit in units:
        if unit.kind == "agents":
            if batch.agents_view is not None:
                items.append(batch.agents_view)
            continue
        if unit.kind == "note":
            note = notes.get(unit.key)
            if note is not None:
                items.append(note)
            continue
        if unit.kind == "roster":
            roster = rosters.get(unit.key)
            if roster is not None:
                items.append(roster)
            continue
        section = sections.get(unit.key)
        if section is not None:
            items.append(section)
    return tuple(items)


def _legacy_render_units(
    batch: ResolvedMemorySelectorBatch,
) -> tuple[MemorySelectorBatchUnit, ...]:
    agents = (
        (MemorySelectorBatchUnit("agents", AGENTS_VIEW_SELECTOR),)
        if batch.agents_view is not None
        else ()
    )
    return (
        *agents,
        *(
            MemorySelectorBatchUnit("note", note.content.path.canonical_path)
            for note in batch.notes
        ),
        *(
            MemorySelectorBatchUnit("web", section.web.slug)
            for section in batch.web_sections
        ),
        *(
            MemorySelectorBatchUnit("roster", roster.web.slug)
            for roster in batch.rosters
        ),
    )


def _agents_section_markdown(
    view: ResolvedAgentsView, *, include_checkout_line: bool
) -> str:
    from sase.memory.agents_view_render import agents_view_markdown

    header = _markdown_section_header("FILE", AGENTS_VIEW_SELECTOR)
    return "\n".join(
        [
            header,
            agents_view_markdown(view, include_checkout_line=include_checkout_line),
        ]
    )


def _markdown_section_header(kind: Literal["FILE", "WEB", "ROSTER"], name: str) -> str:
    """Return a combined-batch Markdown section header.

    Combined Markdown is the only path that labels sections. Each header
    starts on a new line after one blank line, including the first header
    in the command output.
    """
    return f"\n{_MARKDOWN_SECTION_RULE} MEMORY {kind}: {name}\n"


def _note_section_markdown(note: ResolvedMemoryNote) -> str:
    header = _markdown_section_header("FILE", note.content.path.canonical_path)
    return "\n".join([header, memory_note_markdown(note)])


def _roster_section_markdown(
    section: MemoryWebRosterSection, commands: MemoryCommands
) -> str:
    """Return the Markdown ``sase memory show`` prints for a roster section."""
    pieces = [_markdown_section_header("ROSTER", section.web.slug)]
    pieces.append(_roster_intro_line(section) + "\n")
    roster = render_strand_roster(section.web)
    if roster.strip():
        pieces.append(roster + "\n")
    pieces.append(_roster_footer_line(section, commands) + "\n")
    return "\n".join(pieces)


def _counted_roster_noun(noun: str, count: int) -> str:
    """Return the singular/plural strand noun for a roster count line."""
    if count == 1:
        return noun
    if noun.endswith("s"):
        return noun
    return f"{noun}s"


def _roster_intro_line(section: MemoryWebRosterSection) -> str:
    web = section.web
    count = len(web.strands)
    noun = _counted_roster_noun(web.strand_noun, count)
    if web.description:
        return f"*{count} {noun} — {web.description}*"
    return f"*{count} {noun}*"


def _roster_footer_line(
    section: MemoryWebRosterSection, commands: MemoryCommands
) -> str:
    web = section.web
    home = commands.foreign and web.slug in commands.home_webs
    command = commands.command(f"{web.slug}:<keyword>", home=home)
    return f"Read one {web.strand_noun} with `{command}`."


def _web_section_markdown(
    section: MemoryWebReadSection, commands: MemoryCommands
) -> str:
    pieces = [_markdown_section_header("WEB", section.web.slug)]
    for node in section.nodes:
        level = min(node.depth + 1, 6)
        pieces.append(f"{'#' * level} {node.strand.keyword}\n")
        pieces.append(f"*{_provenance_label(node)}*\n")
        supersession = parse_strand_supersession(node.strand)
        if supersession is not None:
            pieces.append(f"{_supersession_markdown(supersession)}\n")
        if node.strand.aliases:
            pieces.append("aka " + ", ".join(node.strand.aliases) + "\n")
        pieces.append(node.strand.body.strip() + "\n")
    linked = linked_references_markdown(section.resolved_links, commands)
    if linked:
        pieces.append(linked)
    return "\n".join(pieces)


def _provenance_reference(node: MemoryWebReadNode) -> str | None:
    if node.referrer is None:
        return None
    term, matched_text, kind = node.referrer
    if kind == "link":
        return f"linked from {term}"
    return f'mentioned as "{matched_text}" in {term}'


def _provenance_label(node: MemoryWebReadNode) -> str:
    if node.origin == "requested":
        return f"Requested · {node.scope}"
    parts = [f"Related · depth {node.depth} · {node.scope}"]
    reference = _provenance_reference(node)
    if reference is not None:
        parts.append(reference)
    if node.also_referenced_by:
        parts.append("also mentioned by " + ", ".join(node.also_referenced_by))
    return " — ".join(parts)


# --- rich -----------------------------------------------------------------


def _roster_section_renderable(
    section: MemoryWebRosterSection, commands: MemoryCommands
) -> Group:
    web = section.web
    count = len(web.strands)
    noun = _counted_roster_noun(web.strand_noun, count)
    loading = "on demand" if web.roster_loading == "on_demand" else "always"
    blocks: list[RenderableType] = [_roster_header(section, count, noun, loading)]
    blocks.append(Text(""))
    if web.description:
        blocks.append(Text(web.description, style="dim"))
        blocks.append(Text(""))
    roster = render_strand_roster(web)
    if roster.strip():
        blocks.append(Markdown(roster))
        blocks.append(Text(""))
    blocks.append(Text(_roster_footer_line(section, commands), style="dim"))
    return Group(*blocks)


def _roster_header(
    section: MemoryWebRosterSection, count: int, noun: str, loading: str
) -> RenderableType:
    grid = Table.grid(expand=True, padding=(0, 0, 0, 2))
    grid.add_column(ratio=1, overflow="fold")
    grid.add_column(justify="right", no_wrap=True)

    left = Text()
    left.append("MEMORY ROSTER", style=f"bold {_ACCENT}")
    left.append("  ")
    left.append(section.web.slug, style=f"bold {PATH_COLOR}")

    grid.add_row(
        left,
        Text(f"{count} {noun} · {loading}", style="dim"),
    )
    return grid


def _web_section_renderable(
    section: MemoryWebReadSection, commands: MemoryCommands
) -> Group:
    requested = sum(1 for node in section.nodes if node.origin == "requested")
    related = len(section.nodes) - requested
    blocks: list[RenderableType] = [
        _web_header(section, requested=requested, related=related)
    ]
    blocks.append(Text(""))
    for node in section.nodes:
        blocks.extend(_node_blocks(node))
        blocks.append(Text(""))
    if section.truncated:
        blocks.append(
            Text(
                f"Truncated at depth {section.depth_limit}; raise -d or omit it to see more.",
                style="dim",
            )
        )
    linked_block = linked_references_renderable(section.resolved_links, commands)
    if linked_block is not None:
        blocks.append(linked_block)
    return Group(*blocks)


def _web_header(
    section: MemoryWebReadSection, *, requested: int, related: int
) -> RenderableType:
    grid = Table.grid(expand=True, padding=(0, 0, 0, 2))
    grid.add_column(ratio=1, overflow="fold")
    grid.add_column(justify="right", no_wrap=True)

    left = Text()
    left.append("MEMORY WEB", style=f"bold {_ACCENT}")
    left.append("  ")
    left.append(section.web.slug, style=f"bold {PATH_COLOR}")

    strand_word = "strand" if requested + related == 1 else "strands"
    grid.add_row(
        left,
        Text(
            f"{requested + related} {strand_word} · {requested} requested · {related} related",
            style="dim",
        ),
    )
    return grid


def _node_blocks(node: MemoryWebReadNode) -> list[RenderableType]:
    indent = min(node.depth, 3) * 2

    title = Text()
    marker = "●" if node.origin == "requested" else "○"
    title.append(f"{marker} ", style=_ACCENT)
    title.append(node.strand.keyword, style="bold")

    tag: Literal["REQUESTED"] | str
    tag = "REQUESTED" if node.origin == "requested" else f"RELATED · depth {node.depth}"
    header_row = Table.grid(expand=True, padding=(0, 0, 0, 2))
    header_row.add_column(ratio=1, overflow="fold")
    header_row.add_column(justify="right", no_wrap=True)
    header_row.add_row(
        title, Text(tag, style="bold" if node.origin == "requested" else "dim")
    )

    lines: list[RenderableType] = []
    if node.referrer is not None:
        term, matched_text, kind = node.referrer
        provenance = Text()
        if kind == "link":
            provenance.append("↳ linked from ", style="dim")
            provenance.append(term, style=f"italic {_ACCENT}")
        else:
            provenance.append("↳ mentioned as ", style="dim")
            provenance.append(f'"{matched_text}"', style=f"italic {_ACCENT}")
            provenance.append(" in ", style="dim")
            provenance.append(term, style="dim")
        lines.append(provenance)
    if node.also_referenced_by:
        lines.append(
            Text("also mentioned by " + ", ".join(node.also_referenced_by), style="dim")
        )
    if node.strand.aliases:
        lines.append(Text("aka " + " · ".join(node.strand.aliases), style="dim"))
    lines.append(Text(f"scope: {node.scope}", style="dim"))
    supersession = parse_strand_supersession(node.strand)
    if supersession is not None:
        lines.append(Text(_supersession_sentence(supersession), style="bold yellow"))
    lines.append(Text(node.strand.body.strip()))

    return [
        Padding(header_row, (0, 0, 0, indent)),
        *(Padding(line, (0, 0, 0, indent), expand=False) for line in lines),
    ]


def _supersession_label_and_addresses(
    supersession: StrandSupersession,
) -> tuple[str, str]:
    label = "Partly superseded" if supersession.partial else "Superseded"
    addresses = ", ".join(f"`{addr}`" for addr in supersession.superseded_by)
    return label, addresses


def _supersession_sentence(supersession: StrandSupersession) -> str:
    label, addresses = _supersession_label_and_addresses(supersession)
    return f"{label} by {addresses}."


def _supersession_markdown(supersession: StrandSupersession) -> str:
    label, addresses = _supersession_label_and_addresses(supersession)
    return f"> **{label}** by {addresses}."


def memory_selector_batch_file_paths(
    batch: ResolvedMemorySelectorBatch,
) -> tuple[Path, ...]:
    """Return the requested note, strand, and roster files of *batch* in order."""
    paths: list[Path] = []
    for item in _render_items(batch):
        if isinstance(item, ResolvedMemoryNote):
            if item.render_origin == "requested":
                paths.append(item.content.path.resolved_path)
        elif isinstance(item, MemoryWebRosterSection):
            paths.append(item.web.path)
        elif isinstance(item, MemoryWebReadSection):
            for node in item.nodes:
                if node.origin == "requested":
                    paths.append(node.strand.path)
        elif item.resolved_path is not None:
            paths.append(item.resolved_path)
    return tuple(dict.fromkeys(paths))


__all__ = [
    "memory_selector_batch_file_paths",
    "memory_selector_batch_markdown",
    "render_memory_selector_batch",
]
