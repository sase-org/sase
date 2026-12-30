"""CLI handler for ``sase memory read``."""

from __future__ import annotations

import argparse
from pathlib import Path
import sys

from rich.console import Console

from sase.agent.identity import AgentIdentity
from sase.main.init_memory.config import project_memory_name
from sase.memory._read_log_events import resolve_memory_reader
from sase.memory.agents_view import AGENTS_VIEW_CANONICAL_PATH
from sase.memory.agents_view_render import agents_view_markdown
from sase.memory.cli_show import emit_memory_view, resolve_memory_view
from sase.memory.read_log import (
    HOME_MEMORY_OWNER,
    AgentIdentityError,
    MemoryReadError,
    MemoryReadEvent,
    append_memory_read_event,
    build_memory_read_batch_event,
    build_memory_read_event,
    normalize_read_reason,
    require_agent_identity,
)
from sase.memory.read_target import MemoryReadTarget
from sase.memory.render import ResolvedMemoryNote
from sase.memory.selector import ResolvedMemorySelectorBatch
from sase.memory.web.roster import render_strand_roster


def handle_memory_read_command(
    args: argparse.Namespace, *, console: Console | None = None
) -> None:
    """Resolve a memory selector batch and append one audit event first."""
    try:
        reason = normalize_read_reason(args.reason)
        agent = require_agent_identity()
        view = resolve_memory_view(args)
        event = build_memory_read_event_for_view(view, reason=reason, agent=agent)
        append_memory_read_event(event)
    except (AgentIdentityError, MemoryReadError, OSError, UnicodeError) as exc:
        print(f"sase memory read: {exc}", file=sys.stderr)
        sys.exit(1)

    emit_memory_view(view, args, console=console)


def build_memory_read_event_for_view(
    view: ResolvedMemorySelectorBatch,
    *,
    reason: str,
    agent: AgentIdentity,
    cwd: Path | None = None,
) -> MemoryReadEvent:
    """Build the audited read event for a resolved memory selector view."""
    cwd_path = (cwd or Path.cwd()).resolve(strict=False)
    reader_key, reader_name = resolve_memory_reader(
        cwd_path, artifacts_dir=agent.artifacts_dir
    )
    project_name = (
        reader_name
        if reader_name is not None
        else (
            view.project_name if view.target is None else project_memory_name(cwd_path)
        )
    )
    target = _event_target(view, reader_key=reader_key)
    target_project = None if target is None else target.key
    target_kind = None if target is None else target.kind
    target_root = None if target is None else str(target.checkout.resolve(strict=False))

    if view.is_single_note and not view.notes[0].inline_notes:
        note = view.notes[0]
        return build_memory_read_event(
            note.content,
            reason=reason,
            agent=agent,
            project=project_name,
            cwd=cwd_path,
            scope_origin=((note.content.path.canonical_path, note.origin),),
            target_project=target_project,
            target_kind=target_kind,
            target_root=target_root,
        )

    if view.is_single_agents_view:
        agents_view = view.agents_view
        assert agents_view is not None
        printed_targets = agents_view.printed_targets
        scope_origin = (
            (AGENTS_VIEW_CANONICAL_PATH, "project"),
            *((target_path, "project") for target_path in printed_targets),
        )
        byte_count = (
            len((agents_view.raw_text or "").encode("utf-8"))
            if agents_view.mode == "raw"
            else len(
                agents_view_markdown(agents_view, include_checkout_line=False).encode(
                    "utf-8"
                )
            )
        )
        included_blob_oids = (
            agents_view.all_blob_oids if agents_view.printed_blob_oids else ()
        )
        return build_memory_read_batch_event(
            kind="note",
            selectors=view.selectors,
            resolved_targets=(AGENTS_VIEW_CANONICAL_PATH,),
            included_targets=printed_targets,
            depth=view.depth,
            scope_origin=scope_origin,
            byte_count=byte_count,
            frontmatter_stripped=agents_view.frontmatter_stripped,
            reason=reason,
            agent=agent,
            project=project_name,
            cwd=cwd_path,
            resolved_path=(
                ""
                if agents_view.resolved_path is None
                else str(agents_view.resolved_path)
            ),
            blob_oid=agents_view.file_blob_oid,
            included_blob_oids=included_blob_oids,
            target_project=target_project,
            target_kind=target_kind,
            target_root=target_root,
        )

    resolved_targets, included_targets, scope_origin = _batch_targets(view)
    notes_with_inline = _notes_with_inline(view)
    byte_count = sum(note.content.byte_count for note in notes_with_inline) + sum(
        len(node.strand.body.encode("utf-8"))
        for section in view.web_sections
        for node in section.nodes
    )
    byte_count += sum(
        len(render_strand_roster(roster.web).encode("utf-8")) for roster in view.rosters
    )
    if view.agents_view is not None:
        byte_count += (
            len((view.agents_view.raw_text or "").encode("utf-8"))
            if view.agents_view.mode == "raw"
            else len(
                agents_view_markdown(
                    view.agents_view, include_checkout_line=False
                ).encode("utf-8")
            )
        )
    frontmatter_stripped = any(
        note.content.frontmatter_stripped for note in notes_with_inline
    ) or (view.agents_view is not None and view.agents_view.frontmatter_stripped)
    included_blob_oids = _batch_blob_oids(view, notes_with_inline)
    return build_memory_read_batch_event(
        kind=view.kind,
        selectors=view.selectors,
        resolved_targets=resolved_targets,
        included_targets=included_targets,
        depth=view.depth,
        scope_origin=scope_origin,
        byte_count=byte_count,
        frontmatter_stripped=frontmatter_stripped,
        reason=reason,
        agent=agent,
        project=project_name,
        cwd=cwd_path,
        included_blob_oids=included_blob_oids,
        target_project=target_project,
        target_kind=target_kind,
        target_root=target_root,
    )


def _event_target(
    view: ResolvedMemorySelectorBatch, *, reader_key: str | None
) -> MemoryReadTarget | None:
    """Return the foreign target for *view*, or ``None`` for own or home reads."""
    target = view.target
    if target is None or target.own:
        return None
    if reader_key is not None and target.key == reader_key:
        return None
    if _all_requested_targets_are_home(view):
        return None
    return target


def _all_requested_targets_are_home(view: ResolvedMemorySelectorBatch) -> bool:
    """Return whether every requested target in *view* came from home memory."""
    if view.agents_view is not None:
        return False
    scopes: list[str] = [
        note.origin for note in view.notes if note.render_origin == "requested"
    ]
    scopes.extend(
        node.scope
        for section in view.web_sections
        for node in section.nodes
        if node.origin == "requested"
    )
    scopes.extend(roster.scope for roster in view.rosters)
    return bool(scopes) and all(scope == HOME_MEMORY_OWNER for scope in scopes)


def _batch_targets(
    view: ResolvedMemorySelectorBatch,
) -> tuple[tuple[str, ...], tuple[str, ...], tuple[tuple[str, str], ...]]:
    resolved: list[str] = []
    included: list[str] = []
    scope_origin: list[tuple[str, str]] = []
    seen_scopes: set[str] = set()

    def append_unique(values: list[str], value: str) -> None:
        if value not in values:
            values.append(value)

    def append_scope(target: str, scope: str) -> None:
        if target not in seen_scopes:
            seen_scopes.add(target)
            scope_origin.append((target, scope))

    if view.agents_view is not None:
        append_unique(resolved, AGENTS_VIEW_CANONICAL_PATH)
        append_scope(AGENTS_VIEW_CANONICAL_PATH, "project")
        for printed_target in view.agents_view.printed_targets:
            append_unique(included, printed_target)
            append_scope(printed_target, "project")
    for note in view.notes:
        target = note.content.path.canonical_path
        if note.render_origin == "requested":
            append_unique(resolved, target)
        else:
            append_unique(included, target)
        append_scope(target, note.origin)
        for inline_note in _inline_notes(note):
            inline_target = inline_note.content.path.canonical_path
            append_unique(included, inline_target)
            append_scope(inline_target, inline_note.origin)
    for section in view.web_sections:
        for node in section.nodes:
            target = f"{section.web.slug}:{node.strand.slug}"
            if node.origin == "requested":
                append_unique(resolved, target)
            else:
                append_unique(included, target)
            append_scope(target, node.scope)
    for roster in view.rosters:
        target = f"roster:{roster.web.slug}"
        append_unique(resolved, target)
        append_scope(target, roster.scope)
    resolved_set = set(resolved)
    included = [item for item in included if item not in resolved_set]
    return tuple(resolved), tuple(included), tuple(scope_origin)


def _batch_blob_oids(
    view: ResolvedMemorySelectorBatch,
    notes_with_inline: tuple[ResolvedMemoryNote, ...],
) -> tuple[tuple[str, str], ...]:
    """Return path -> blob OID pairs for every file/body in a batch read."""
    try:
        from sase.memory.blob_oid import git_blob_oid
    except ImportError:
        return ()
    pairs: list[tuple[str, str]] = []
    seen: set[str] = set()

    def append_pair(target: str, data: bytes) -> None:
        if target in seen:
            return
        seen.add(target)
        try:
            pairs.append((target, git_blob_oid(data)))
        except Exception:  # noqa: BLE001 - OID capture never blocks a read.
            pass

    if view.agents_view is not None:
        for target, oid in view.agents_view.all_blob_oids:
            if target in seen:
                continue
            seen.add(target)
            pairs.append((target, oid))
    for note in notes_with_inline:
        try:
            append_pair(
                note.content.path.canonical_path,
                note.content.raw_text.encode("utf-8"),
            )
        except Exception:  # noqa: BLE001 - see above.
            continue
    for section in view.web_sections:
        for node in section.nodes:
            target = f"{section.web.slug}:{node.strand.slug}"
            try:
                append_pair(target, node.strand.body.encode("utf-8"))
            except Exception:  # noqa: BLE001 - see above.
                continue
    for roster in view.rosters:
        if roster.web.source != "file":
            continue
        try:
            append_pair(f"{roster.web.slug}.md", roster.web.raw_text.encode("utf-8"))
        except Exception:  # noqa: BLE001 - see above.
            continue
    return tuple(pairs)


def _notes_with_inline(
    view: ResolvedMemorySelectorBatch,
) -> tuple[ResolvedMemoryNote, ...]:
    """Return requested notes plus inline note descendants in render order."""
    notes: list[ResolvedMemoryNote] = []
    seen: set[str] = set()
    for note in view.notes:
        for candidate in (note, *_inline_notes(note)):
            key = candidate.content.path.canonical_path
            if key in seen:
                continue
            seen.add(key)
            notes.append(candidate)
    return tuple(notes)


def _inline_notes(note: ResolvedMemoryNote) -> tuple[ResolvedMemoryNote, ...]:
    """Return inline note descendants in render order."""
    notes: list[ResolvedMemoryNote] = []
    for inline_note in note.inline_notes:
        notes.append(inline_note)
        notes.extend(_inline_notes(inline_note))
    return tuple(notes)


__all__ = ["build_memory_read_event_for_view", "handle_memory_read_command"]
