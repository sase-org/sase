"""Batch coordination and compatibility exports for ``memory read``/``show``.

Flat-note handling is implemented in :mod:`sase.memory.selector_notes`; web
and strand closure handling lives in :mod:`sase.memory.selector_web`.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from pathlib import Path
from typing import Literal

from sase.main.init_memory.config import project_memory_name
from sase.memory.cli_common import MemoryCliProjectError, resolve_memory_cli_project
from sase.memory.commands import OWN_MEMORY_COMMANDS, MemoryCommands
from sase.memory.notes import MemoryNote, discover_memory_notes
from sase.memory.paths import (
    CANONICAL_MEMORY_RELATIVE_ROOT,
    canonical_memory_reference,
)
from sase.memory.read_target import MemoryReadTarget, memory_reader_roots
from sase.memory.selector_models import (
    AGENTS_VIEW_SELECTOR,
    AgentsViewSelector,
    MemorySelector,
    MemorySelectorKind,
    MemoryWebReadNode,
    MemoryWebReadSection,
    MemoryWebRosterSection,
    ResolvedMemorySelectorBatch,
    MemorySelectorError,
    NoteInlineContext,
    NoteSelector,
    RosterSelector,
    StrandSelector,
    WebSelector,
    classify_selector,
    link_target_key,
    memory_selector_error,
)
from sase.memory.selector_notes import (
    note_selector_canonical_path,
    note_selector_keys,
    note_tree_keys,
    requested_note_keys,
    resolve_note_selector,
    validated_note_keys,
)
from sase.memory.selector_postprocess import (
    MemorySelectorBatchUnit,
    select_memory_selector_render_units,
    suppress_rendered_targets,
)
from sase.memory.selector_web import (
    apply_note_strand_roots,
    resolve_roster_sections,
    resolve_web_sections,
)
from sase.memory.web import (
    MemoryWeb,
    MemoryWebLookupError,
    ScopedMemoryWeb,
    discover_memory_webs,
    merge_memory_web_scopes,
    resolve_memory_strand,
)


def resolve_memory_selector_batch(
    selectors: list[str],
    *,
    depth: int | None = None,
    project_ref: str | None = None,
    project_root: Path | None = None,
    home_root: Path | None = None,
    refuse_on_demand_bare_webs: bool | Literal["read", "show"] = False,
    target: MemoryReadTarget | None = None,
    allow_core: bool = False,
    refuse_own_agents_view: bool = False,
) -> ResolvedMemorySelectorBatch:
    """Resolve every selector before emitting output or writing an audit event.

    When *refuse_on_demand_bare_webs* is truthy, a bare web selector naming
    a web whose roster loads on demand fails the whole batch with an
    ``on_demand_web`` error before anything prints. Pass ``True`` for the
    ``read`` wording or ``"show"`` for the ``show`` wording; ``False``
    (the default) stays permissive so historical bare reads, plan memory
    decisions, and Memory panel previews keep resolving. The ``read``/``show``
    CLI path passes this flag (``-a/--all-strands`` bypasses it by not
    passing it).

    *target* is the checkout :func:`resolve_memory_read_target` picked and
    replaces *project_ref*. Another project's target reads that project's own
    memory only, core notes included, and qualifies every suggested command.
    *allow_core* admits core notes without a target, for replaying a read.
    """
    if not selectors:
        _empty = MemorySelectorError("at least one memory selector is required")
        try:
            _empty.reason = "invalid_syntax"  # type: ignore[attr-defined]
        except Exception:
            pass
        raise _empty
    resolved_home_root = home_root if home_root is not None else Path.home()
    try:
        cli_project = (
            resolve_memory_cli_project(project_ref) if target is None else None
        )
    except MemoryCliProjectError as exc:
        _project_exc = MemorySelectorError(str(exc))
        try:
            _project_exc.reason = "unknown_scope"  # type: ignore[attr-defined]
        except Exception:
            pass
        raise _project_exc from exc
    if target is not None:
        resolved_project_root = target.checkout
        project_name = (
            target.display_name
            if target.named and not target.own
            else project_memory_name(resolved_project_root)
        )
    elif cli_project is not None:
        resolved_project_root, project_name = (
            cli_project.project_root,
            cli_project.project_name,
        )
    else:
        resolved_project_root = project_root if project_root is not None else Path.cwd()
        project_name = project_memory_name(resolved_project_root)
    classified = [classify_selector(raw) for raw in selectors]
    has_agents_view = any(isinstance(item, AgentsViewSelector) for item in classified)
    has_note = any(isinstance(item, NoteSelector) for item in classified)
    has_web = any(isinstance(item, WebSelector) for item in classified)
    has_strand = any(isinstance(item, StrandSelector) for item in classified)
    foreign = target is not None and not target.own
    if has_agents_view and refuse_own_agents_view and not foreign:
        raise memory_selector_error(
            f"{AGENTS_VIEW_SELECTOR} is already in your instructions and cannot be "
            "read with this command",
            "note_kind",
        )
    # `-p` never falls back to home memory. Links may still lead there.
    named = target is not None and foreign and target.named
    note_home_root = None if named else resolved_home_root
    universe = _discover_link_universe(resolved_project_root, resolved_home_root)
    link_notes = universe.notes
    link_webs = universe.webs
    scoped_webs = universe.project_webs if named else link_webs
    commands = OWN_MEMORY_COMMANDS
    if target is not None and foreign:
        commands = _target_commands(
            target,
            universe,
            home_root=resolved_home_root,
        )
        if target.named:
            _refuse_home_selectors(classified, universe, target, commands)
    if refuse_on_demand_bare_webs:
        command = (
            refuse_on_demand_bare_webs
            if refuse_on_demand_bare_webs in ("read", "show")
            else "read"
        )
        _refuse_on_demand_bare_web(
            classified, scoped_webs, command=command, commands=commands
        )

    if has_agents_view:
        from sase.memory.agents_view import resolve_agents_view

        agents_view = resolve_agents_view(
            resolved_project_root,
            project_name=project_name,
            commands=commands,
        )
    else:
        agents_view = None

    note_items = [item for item in classified if isinstance(item, NoteSelector)]
    inline_context = NoteInlineContext(
        pending_strand_roots=[],
        commands=commands,
        allow_core=allow_core or foreign,
    )
    requested_keys = requested_note_keys(
        note_items,
        project_root=resolved_project_root,
        home_root=note_home_root,
        context=inline_context,
    )
    root_keys: set[str] = set()
    rendered_keys: set[str] = set()
    resolved_notes = []
    for item in note_items:
        item_keys = note_selector_keys(
            item,
            project_root=resolved_project_root,
            home_root=note_home_root,
            context=inline_context,
        )
        if item_keys & root_keys:
            continue
        note = resolve_note_selector(
            item,
            project_root=resolved_project_root,
            home_root=note_home_root,
            project_name=project_name,
            notes=link_notes,
            scoped_webs=link_webs,
            depth=depth,
            seen_note_paths=frozenset(requested_keys | rendered_keys),
            note_inline_context=inline_context,
        )
        resolved_notes.append(note)
        root_keys.update(item_keys)
        rendered_keys.update(note_tree_keys(note))
    notes = tuple(resolved_notes)

    roster_sections = resolve_roster_sections(
        classified,
        scoped_webs=scoped_webs,
        project_web_slugs=frozenset(scoped.slug for scoped in universe.project_webs),
    )
    web_sections, extra_notes = resolve_web_sections(
        classified,
        project_root=resolved_project_root,
        home_root=note_home_root,
        project_name=project_name,
        depth=depth,
        notes=link_notes,
        scoped_webs=scoped_webs,
        link_webs=link_webs,
        note_inline_context=inline_context,
        rendered_note_keys=frozenset(rendered_keys),
    )
    known_note_paths = {
        key
        for note in notes
        for key in validated_note_keys(
            note.content.path.canonical_path, note.content.path.note
        )
    }
    notes += tuple(
        note
        for note in extra_notes
        if not (
            validated_note_keys(
                note.content.path.canonical_path, note.content.path.note
            )
            & known_note_paths
        )
    )
    web_sections = apply_note_strand_roots(
        web_sections, inline_context.pending_strand_roots, scoped_webs=scoped_webs
    )
    notes, web_sections = suppress_rendered_targets(
        notes, web_sections, link_target_key=link_target_key
    )
    return ResolvedMemorySelectorBatch(
        project_name=project_name,
        notes=notes,
        web_sections=web_sections,
        selectors=tuple(selectors),
        depth=depth,
        has_note_selector=has_note,
        has_web_selector=has_web,
        has_strand_selector=has_strand,
        render_units=select_memory_selector_render_units(
            _render_unit_candidates(
                classified,
                project_root=resolved_project_root,
                home_root=note_home_root,
                context=inline_context,
            ),
            notes,
            web_sections,
            roster_sections,
            has_agents_view=agents_view is not None,
        ),
        rosters=roster_sections,
        agents_view=agents_view,
        target=target if foreign else None,
        commands=commands,
    )


@dataclass(frozen=True, slots=True)
class _LinkUniverse:
    """Every note and web a read can see, with home's share kept apart."""

    notes: tuple[MemoryNote, ...]
    webs: tuple[ScopedMemoryWeb, ...]
    project_webs: tuple[ScopedMemoryWeb, ...]
    home_webs: tuple[ScopedMemoryWeb, ...]
    home_notes: tuple[MemoryNote, ...]


def _discover_link_universe(
    project_root: Path,
    home_root: Path,
) -> _LinkUniverse:
    """Return project-over-home notes and webs used to resolve authored links."""
    resolved_project = project_root.resolve(strict=False)
    resolved_home = home_root.resolve(strict=False)
    same_root = resolved_home == resolved_project
    actual_home = same_root and resolved_home == Path.home().expanduser().resolve(
        strict=False
    )
    if actual_home:
        project_notes: tuple[MemoryNote, ...] = ()
        home_notes = discover_memory_notes(home_root)
        project_webs: tuple[MemoryWeb, ...] = ()
        home_webs = discover_memory_webs(home_root).webs
    else:
        project_notes = discover_memory_notes(project_root)
        home_notes = () if same_root else discover_memory_notes(home_root)
        project_webs = discover_memory_webs(project_root).webs
        home_webs = () if same_root else discover_memory_webs(home_root).webs
    by_path: dict[str, MemoryNote] = {}
    for note in (*project_notes, *home_notes):
        by_path.setdefault(note.relative_path, note)
    project_paths = {note.relative_path for note in project_notes}
    return _LinkUniverse(
        notes=tuple(by_path.values()),
        webs=merge_memory_web_scopes(project_webs=project_webs, home_webs=home_webs),
        project_webs=merge_memory_web_scopes(project_webs=project_webs),
        home_webs=merge_memory_web_scopes(home_webs=home_webs),
        home_notes=tuple(
            note for note in home_notes if note.relative_path not in project_paths
        ),
    )


def _target_commands(
    target: MemoryReadTarget, universe: _LinkUniverse, *, home_root: Path
) -> MemoryCommands:
    """Return the command builder for output about another project."""
    project_slugs = {scoped.slug for scoped in universe.project_webs}
    return MemoryCommands(
        foreign=True,
        project_ref=target.command_ref,
        checkout=None if target.command_ref is not None else target.checkout,
        home_notes=frozenset(note.relative_path for note in universe.home_notes),
        home_webs=frozenset(
            scoped.slug
            for scoped in universe.home_webs
            if scoped.slug not in project_slugs
        ),
        home_root=home_root.resolve(strict=False),
        reader_roots=memory_reader_roots(),
    )


def _refuse_home_selectors(
    classified: list[MemorySelector],
    universe: _LinkUniverse,
    target: MemoryReadTarget,
    commands: MemoryCommands,
) -> None:
    """Raise for selectors only home memory answers, naming a working command."""
    lines: list[str] = []
    for item in classified:
        message = _home_selector_message(item, universe, commands)
        if message is not None:
            lines.append(f"{message}, not part of {target.display_name}'s memory")
    if lines:
        raise memory_selector_error("\n".join(lines), "home_memory")


def _home_selector_message(
    item: MemorySelector,
    universe: _LinkUniverse,
    commands: MemoryCommands,
) -> str | None:
    """Describe the home memory *item* names, or ``None`` when it names none."""
    if isinstance(item, AgentsViewSelector):
        return None
    if isinstance(item, NoteSelector):
        wanted = canonical_memory_reference(
            CANONICAL_MEMORY_RELATIVE_ROOT / item.path
            if len(Path(item.path).parts) == 1
            else item.path
        ).as_posix()
        note = next(
            (note for note in universe.home_notes if note.relative_path == wanted),
            None,
        )
        if note is None:
            return None
        name = Path(wanted).name
        if note.is_web_descriptor:
            command = commands.command(f"roster:{Path(name).stem}", home=True)
            return f"{name} is a home note (read it with `{command}`)"
        if note.type == "core":
            return f"{name} is a home core note, already in your context"
        return (
            f"{name} is a home note "
            f"(read it with `{commands.command(name, home=True)}`)"
        )
    home_web = _web_by_slug(universe.home_webs, item.web_slug)
    if home_web is None:
        return None
    project_web = _web_by_slug(universe.project_webs, item.web_slug)
    if isinstance(item, StrandSelector):
        if project_web is not None and _strand_slug(project_web, item.keyword):
            return None
        slug = _strand_slug(home_web, item.keyword)
        if slug is None:
            return None
        address = f"{item.web_slug}:{slug}"
        command = commands.command(address, home=True)
        return f"{address} is a home strand (read it with `{command}`)"
    if project_web is not None:
        return None
    command = commands.command(f"roster:{item.web_slug}", home=True)
    return f"{item.web_slug} is a home memory web (read its roster with `{command}`)"


def _web_by_slug(
    webs: tuple[ScopedMemoryWeb, ...], slug: str
) -> ScopedMemoryWeb | None:
    return next((scoped for scoped in webs if scoped.slug == slug), None)


def _strand_slug(scoped: ScopedMemoryWeb, keyword: str) -> str | None:
    try:
        return resolve_memory_strand(
            replace(scoped.web, strands=scoped.strands), keyword
        ).slug
    except MemoryWebLookupError:
        return None


def _refuse_on_demand_bare_web(
    classified: list[MemorySelector],
    scoped_webs: tuple[ScopedMemoryWeb, ...],
    *,
    command: Literal["read", "show"],
    commands: MemoryCommands,
) -> None:
    """Raise ``on_demand_web`` for a bare read of an on-demand roster web."""
    by_slug = {scoped.slug: scoped for scoped in scoped_webs}
    for item in classified:
        if not isinstance(item, WebSelector):
            continue
        scoped = by_slug.get(item.web_slug)
        if scoped is None or scoped.web.roster_loading != "on_demand":
            continue
        raise _on_demand_bare_web_error(
            scoped.web,
            strand_count=len(scoped.strands),
            command=command,
            commands=commands,
        )


def _on_demand_bare_web_error(
    web: MemoryWeb,
    *,
    strand_count: int,
    command: Literal["read", "show"],
    commands: MemoryCommands,
) -> MemorySelectorError:
    """Build the CLI-only bare-web guard error for one on-demand web."""
    bodies = "body" if strand_count == 1 else "bodies"
    home = commands.foreign and web.slug in commands.home_webs
    roster_hint = commands.command(f"roster:{web.slug}", home=home, verb=command)
    one_hint = commands.command(f"{web.slug}:<keyword>", home=home, verb=command)
    message = (
        f"{web.slug} loads its roster on demand, so a bare `{web.slug}` read "
        f"would print all {strand_count} {web.strand_noun} {bodies}.\n"
        f"  {'roster:':<11} {roster_hint}\n"
        f"  {'one entry:':<11} {one_hint}\n"
        f"  {'every body:':<11} add -a/--all-strands"
    )
    exc = MemorySelectorError(message)
    try:
        exc.reason = "on_demand_web"  # type: ignore[attr-defined]
    except Exception:
        pass
    return exc


def _render_unit_candidates(
    classified: list[MemorySelector],
    *,
    project_root: Path,
    home_root: Path | None,
    context: NoteInlineContext,
) -> tuple[MemorySelectorBatchUnit, ...]:
    units: list[MemorySelectorBatchUnit] = []
    for item in classified:
        if isinstance(item, AgentsViewSelector):
            units.append(MemorySelectorBatchUnit("agents", AGENTS_VIEW_SELECTOR))
        elif isinstance(item, NoteSelector):
            units.append(
                MemorySelectorBatchUnit(
                    "note",
                    note_selector_canonical_path(
                        item,
                        project_root=project_root,
                        home_root=home_root,
                        context=context,
                    ),
                )
            )
        elif isinstance(item, RosterSelector):
            units.append(MemorySelectorBatchUnit("roster", item.web_slug))
        else:
            units.append(MemorySelectorBatchUnit("web", item.web_slug))
    return tuple(units)


__all__ = [
    "MemorySelectorKind",
    "MemorySelectorBatchUnit",
    "MemoryWebReadNode",
    "MemoryWebReadSection",
    "MemoryWebRosterSection",
    "ResolvedMemorySelectorBatch",
    "RosterSelector",
    "resolve_memory_selector_batch",
]
