"""Trimmed, audited ``AGENTS.md`` view for reading another project's rules.

Built from :func:`~sase.amd.memory_units.collect_memory_root_units` and the
same per-checkout helpers :mod:`sase.instructions.compile` uses, reading only
the target checkout. Generated SASE notes listed by
:func:`~sase.main.init_memory.root_rendering_notes.generated_memory_note_relative_paths`
and standard builtin task types are omitted by origin so the output is the same
for every reader. Repositories without ``sase/memory/`` print their
``AGENTS.md`` unchanged.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
import importlib.metadata
import json
from pathlib import Path
from typing import Any, Literal

from sase.content_layout import LayoutCollisionError
from sase.memory.blob_oid import git_blob_oid
from sase.memory.commands import OWN_MEMORY_COMMANDS, MemoryCommands
from sase.memory.notes import (
    GeneratedShortMemoryNote,
    collapse_description,
    discover_memory_notes,
)
from sase.memory.paths import memory_read_root
from sase.memory.selector_models import memory_selector_error

AGENTS_VIEW_CANONICAL_PATH = "AGENTS.md"


@dataclass(frozen=True, slots=True)
class _AgentsViewLinkedRepo:
    """One linked or sidecar repository declared by the target project."""

    name: str
    description: str


@dataclass(frozen=True, slots=True)
class _AgentsViewCoreNote:
    """One authored core note printed in full in the view."""

    relative_path: str
    canonical_path: str
    title: str | None
    section_markdown: str
    source_path: Path


@dataclass(frozen=True, slots=True)
class _AgentsViewReferenceNote:
    """One authored top-level reference note listed in the view index."""

    relative_path: str
    canonical_path: str
    description: str
    command: str | None = None


@dataclass(frozen=True, slots=True)
class _AgentsViewWeb:
    """One authored memory web rendered as that project's agents get it."""

    slug: str
    relative_path: str
    title: str | None
    roster_loading: Literal["always", "on_demand"]
    strand_noun: str
    section_markdown: str
    descriptor_path: Path
    roster_command: str | None = None
    strand_command: str | None = None


@dataclass(frozen=True, slots=True)
class _AgentsViewTaskType:
    """One non-builtin agent-creatable task type defined by the target project."""

    slug: str
    label: str
    summary: str
    when_to_use: str
    source: str
    command: str | None = None


@dataclass(frozen=True, slots=True)
class ResolvedAgentsView:
    """Resolved ``AGENTS.md`` rules view for one checkout."""

    project_name: str
    checkout: Path
    mode: Literal["trimmed", "raw"]
    resolved_path: Path | None
    raw_text: str | None
    omitted: tuple[str, ...]
    linked_repos: tuple[_AgentsViewLinkedRepo, ...]
    core_notes: tuple[_AgentsViewCoreNote, ...]
    reference_notes: tuple[_AgentsViewReferenceNote, ...]
    webs: tuple[_AgentsViewWeb, ...]
    custom_task_types: tuple[_AgentsViewTaskType, ...]
    commands: MemoryCommands = OWN_MEMORY_COMMANDS
    file_blob_oid: str | None = None
    printed_blob_oids: tuple[tuple[str, str], ...] = ()
    frontmatter_stripped: bool = False

    @property
    def has_authored_content(self) -> bool:
        """Whether a trimmed view carries any project-specific rules or notes."""
        return bool(
            self.core_notes
            or self.reference_notes
            or self.webs
            or self.linked_repos
            or self.custom_task_types
        )

    @property
    def printed_targets(self) -> tuple[str, ...]:
        """Return canonical paths of every note and web descriptor printed."""
        targets: list[str] = []
        for note in self.core_notes:
            if note.canonical_path not in targets:
                targets.append(note.canonical_path)
        for web in self.webs:
            key = f"{web.slug}.md"
            if key not in targets:
                targets.append(key)
        return tuple(targets)

    @property
    def all_blob_oids(self) -> tuple[tuple[str, str], ...]:
        """Return ``AGENTS.md`` plus every printed note's blob OID in order."""
        pairs: list[tuple[str, str]] = []
        seen: set[str] = set()
        if self.file_blob_oid is not None:
            pairs.append((AGENTS_VIEW_CANONICAL_PATH, self.file_blob_oid))
            seen.add(AGENTS_VIEW_CANONICAL_PATH)
        for target, oid in self.printed_blob_oids:
            if target in seen:
                continue
            seen.add(target)
            pairs.append((target, oid))
        return tuple(pairs)


def resolve_agents_view(
    checkout: Path,
    *,
    project_name: str,
    commands: MemoryCommands = OWN_MEMORY_COMMANDS,
) -> ResolvedAgentsView:
    """Resolve the trimmed (or raw) ``AGENTS.md`` view from *checkout* only."""
    resolved_checkout = checkout.resolve(strict=False)
    try:
        read_root = memory_read_root(
            resolved_checkout, label=f"memory for {resolved_checkout}"
        )
    except LayoutCollisionError as exc:
        raise memory_selector_error(str(exc), "collision") from exc

    agents_path = resolved_checkout / AGENTS_VIEW_CANONICAL_PATH
    resolved_agents = (
        agents_path.resolve(strict=False) if agents_path.is_file() else None
    )
    file_blob_oid = _safe_file_blob_oid(resolved_agents)

    if read_root is None:
        return _resolve_raw_agents_view(
            resolved_checkout,
            project_name=project_name,
            agents_path=resolved_agents,
            file_blob_oid=file_blob_oid,
            commands=commands,
        )

    from sase.amd._config import resolve_markdown_template_override
    from sase.amd.memory_units import collect_memory_root_units
    from sase.main.init_memory.config import (
        linked_entries_from_config,
        project_config_read_path,
    )
    from sase.main.init_memory.root_planning import retired_note_relative_paths
    from sase.main.init_memory.root_rendering_notes import (
        MEMORY_SASE_TEMPLATE_FILENAME,
        generated_memory_note_relative_paths,
        generated_sase_memory_relative_path,
        generated_short_notes,
        render_generated_sase_memory_body,
    )
    from sase.main.init_memory.root_rendering_task_types import (
        TASK_TYPES_WEB_SLUG,
        generated_task_type_snapshot_path,
        generated_task_types_memory_relative_path,
    )
    from sase.memory.web import (
        MemoryWeb,
        discover_memory_webs,
        render_web_projection_body,
        strip_managed_roster_markers,
    )

    project_config = project_config_read_path(root=resolved_checkout)
    raw_linked_entries, _linked_errors = linked_entries_from_config(
        project_config,
        label="project",
        project_name=project_name,
    )
    linked_repos = tuple(
        _AgentsViewLinkedRepo(name=entry.name, description=entry.description)
        for entry in raw_linked_entries
    )

    sase_override, _override_error = resolve_markdown_template_override(
        resolved_checkout,
        memory_key="sase_template",
        legacy_key="memory_sase_template",
        user_filename=MEMORY_SASE_TEMPLATE_FILENAME,
    )
    sase_rel_path = generated_sase_memory_relative_path().as_posix()
    task_types_rel_path = generated_task_types_memory_relative_path().as_posix()
    generated_paths = tuple(
        path.as_posix()
        for path in generated_memory_note_relative_paths(include_project_memory=True)
    )

    excluded_generated: set[str] = set(generated_paths)
    if sase_override is not None:
        excluded_generated.discard(sase_rel_path)

    omitted: list[str] = []
    for rel_path in generated_paths:
        if rel_path == task_types_rel_path:
            continue
        if rel_path not in excluded_generated:
            continue
        if (read_root / Path(rel_path).name).is_file():
            omitted.append(Path(rel_path).name)
    has_task_types_surface = (
        read_root / f"{TASK_TYPES_WEB_SLUG}.md"
    ).is_file() or generated_task_type_snapshot_path(resolved_checkout).is_file()
    if has_task_types_surface:
        omitted.append("standard task types")

    override_short_notes: dict[str, GeneratedShortMemoryNote] = {}
    if sase_override is not None and not (read_root / "sase.md").is_file():
        rendered_sase, sase_error = render_generated_sase_memory_body(
            resolved_checkout, raw_linked_entries, project_name=project_name
        )
        if sase_error is None and rendered_sase is not None:
            override_short_notes = generated_short_notes(rendered_sase)

    file_discovery = discover_memory_webs(
        resolved_checkout, source_memory_root=read_root
    )
    project_webs: dict[str, MemoryWeb] = {
        web.relative_path: web
        for web in file_discovery.webs
        if web.slug != TASK_TYPES_WEB_SLUG
    }
    web_note_bodies: dict[str, GeneratedShortMemoryNote] = {}
    for rel_path, web in project_webs.items():
        body, body_error = render_web_projection_body(web, commands=commands)
        if body_error is not None or body is None:
            body = strip_managed_roster_markers(web.body)
        web_note_bodies[rel_path] = GeneratedShortMemoryNote(
            body=body,
            priority=web.priority,
        )

    retired_paths = retired_note_relative_paths(
        resolved_checkout, include_project_memory=True
    )
    excluded_paths = frozenset(excluded_generated) | retired_paths

    units = collect_memory_root_units(
        resolved_checkout,
        title=None,
        project_name=project_name,
        linked_entries=raw_linked_entries,
        generated_short_notes=override_short_notes,
        generated_long_notes={},
        generated_web_notes=web_note_bodies,
        source_memory_root=None,
        excluded_note_paths=excluded_paths,
    )

    custom_task_types = _discover_target_custom_task_types(
        resolved_checkout,
        project_config=project_config,
        read_root=read_root,
        commands=commands,
    )

    # An empty memory directory beside a hand-written AGENTS.md stays raw.
    if (
        not units.core
        and not units.references
        and not units.webs
        and not omitted
        and not linked_repos
        and not custom_task_types
        and not discover_memory_notes(resolved_checkout)
        and resolved_agents is not None
    ):
        return _resolve_raw_agents_view(
            resolved_checkout,
            project_name=project_name,
            agents_path=resolved_agents,
            file_blob_oid=file_blob_oid,
            commands=commands,
        )

    core_notes = tuple(
        _AgentsViewCoreNote(
            relative_path=unit.relative_path,
            canonical_path=Path(unit.relative_path).name,
            title=unit.title,
            section_markdown=unit.text.rstrip("\n"),
            source_path=unit.source_path,
        )
        for unit in units.core
    )
    reference_notes = tuple(
        _AgentsViewReferenceNote(
            relative_path=unit.relative_path,
            canonical_path=Path(unit.relative_path).name,
            description=collapse_description(unit.description) or "",
            command=(
                commands.command(Path(unit.relative_path).name)
                if commands.foreign
                else None
            ),
        )
        for unit in units.references
    )
    webs = _build_view_webs(units.webs, project_webs=project_webs, commands=commands)
    printed_blob_oids = _collect_printed_blob_oids(core_notes, webs)

    return ResolvedAgentsView(
        project_name=project_name,
        checkout=resolved_checkout,
        mode="trimmed",
        resolved_path=resolved_agents,
        raw_text=None,
        omitted=tuple(omitted),
        linked_repos=linked_repos,
        core_notes=core_notes,
        reference_notes=reference_notes,
        webs=webs,
        custom_task_types=custom_task_types,
        commands=commands,
        file_blob_oid=file_blob_oid,
        printed_blob_oids=printed_blob_oids,
        frontmatter_stripped=bool(core_notes or webs),
    )


def _resolve_raw_agents_view(
    checkout: Path,
    *,
    project_name: str,
    agents_path: Path | None,
    file_blob_oid: str | None,
    commands: MemoryCommands,
) -> ResolvedAgentsView:
    if agents_path is None:
        raise memory_selector_error(
            f"AGENTS.md does not exist in {checkout}", "missing"
        )
    raw_text = agents_path.read_text(encoding="utf-8")
    return ResolvedAgentsView(
        project_name=project_name,
        checkout=checkout,
        mode="raw",
        resolved_path=agents_path,
        raw_text=raw_text,
        omitted=(),
        linked_repos=(),
        core_notes=(),
        reference_notes=(),
        webs=(),
        custom_task_types=(),
        commands=commands,
        file_blob_oid=file_blob_oid,
        printed_blob_oids=(),
        frontmatter_stripped=False,
    )


def _build_view_webs(
    web_units: tuple[Any, ...],
    *,
    project_webs: Mapping[str, Any],
    commands: MemoryCommands,
) -> tuple[_AgentsViewWeb, ...]:
    result: list[_AgentsViewWeb] = []
    for unit in web_units:
        web = project_webs.get(unit.relative_path)
        slug = unit.stem if web is None else web.slug
        roster_loading: Literal["always", "on_demand"] = (
            "always" if web is None else web.roster_loading
        )
        strand_noun = "strand" if web is None else web.strand_noun
        block = unit.block.rstrip("\n")
        strand_command = (
            commands.command(f"{slug}:<keyword>") if commands.foreign else None
        )
        roster_command = (
            commands.command(f"roster:{slug}")
            if commands.foreign and roster_loading == "on_demand"
            else None
        )
        if commands.foreign and roster_loading != "on_demand":
            block = f"{block}\n\nRead one {strand_noun} with `{strand_command}`."
        result.append(
            _AgentsViewWeb(
                slug=slug,
                relative_path=unit.relative_path,
                title=unit.title,
                roster_loading=roster_loading,
                strand_noun=strand_noun,
                section_markdown=block,
                descriptor_path=unit.descriptor_source,
                roster_command=roster_command,
                strand_command=strand_command,
            )
        )
    return tuple(result)


def _discover_target_custom_task_types(
    checkout: Path,
    *,
    project_config: Path,
    read_root: Path,
    commands: MemoryCommands,
) -> tuple[_AgentsViewTaskType, ...]:
    """Discover non-builtin agent-creatable task types from *checkout* only."""
    from sase.main.init_memory.root_rendering_task_types import (
        TASK_TYPES_WEB_SLUG,
        generated_task_type_snapshot_path,
    )
    from sase.plugins.required import required_plugin_distribution_names
    from sase.project_management import load_local_config
    from sase.task_types._discovery import discover_task_type_specs
    from sase.task_types._models import TaskTypeDiagnostic, TaskTypeRegistry
    from sase.task_types._project_config import apply_project_task_type_items
    from sase.task_types._validation import validate_task_type_candidates
    from sase.task_types.snapshot import committed_task_type_records

    loaded = load_local_config(project_config)
    config = loaded.config if loaded.valid else {}
    required_packages = required_plugin_distribution_names(config)

    raw_items: list[tuple[object, str]] = []
    bead_config = config.get("bead")
    if isinstance(bead_config, Mapping):
        items = bead_config.get("task_types")
        if isinstance(items, list):
            raw_items = [(item, str(project_config)) for item in items]

    discovery = discover_task_type_specs(
        entry_points_fn=importlib.metadata.entry_points
    )
    diagnostics: list[TaskTypeDiagnostic] = list(discovery.diagnostics)
    validated = validate_task_type_candidates(discovery.candidates, diagnostics)
    base_committed = committed_task_type_records(
        TaskTypeRegistry(records=validated, diagnostics=()),
        required_packages=required_packages,
    )
    effective = apply_project_task_type_items(base_committed, raw_items, diagnostics)

    has_task_types_web = (read_root / f"{TASK_TYPES_WEB_SLUG}.md").is_file()

    def _task_type_command(slug: str) -> str | None:
        if (
            commands.foreign
            and has_task_types_web
            and (read_root / TASK_TYPES_WEB_SLUG / f"{slug}.md").is_file()
        ):
            return commands.command(f"{TASK_TYPES_WEB_SLUG}:{slug}")
        return None

    by_slug: dict[str, _AgentsViewTaskType] = {}
    for record in effective:
        if record.provenance.source == "builtin" or not record.agent_creatable:
            continue
        spec = record.spec
        by_slug[record.task_type] = _AgentsViewTaskType(
            slug=record.task_type,
            label=str(spec.get("label") or record.task_type),
            summary=collapse_description(str(spec.get("summary") or "")) or "",
            when_to_use=collapse_description(str(spec.get("when_to_use") or "")) or "",
            source=record.provenance.source,
            command=_task_type_command(record.task_type),
        )

    # Supplement from the target's committed task_types.json snapshot so
    # required-plugin task types still show even when that plugin is not
    # installed in the reader's environment.
    snapshot_path = generated_task_type_snapshot_path(checkout)
    if snapshot_path.is_file():
        for entry in _read_snapshot_task_types(snapshot_path):
            slug = str(entry.get("task_type") or "").strip()
            if not slug or slug in by_slug:
                continue
            source = str(entry.get("source") or "").strip()
            if source == "builtin":
                continue
            if not bool(entry.get("agent_creatable", True)):
                continue
            by_slug[slug] = _AgentsViewTaskType(
                slug=slug,
                label=str(entry.get("label") or slug),
                summary=collapse_description(str(entry.get("summary") or "")) or "",
                when_to_use=collapse_description(str(entry.get("when_to_use") or ""))
                or "",
                source=source or "plugin",
                command=_task_type_command(slug),
            )

    return tuple(sorted(by_slug.values(), key=lambda item: item.slug))


def _read_snapshot_task_types(path: Path) -> tuple[Mapping[str, Any], ...]:
    try:
        parsed = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError):
        return ()
    if not isinstance(parsed, Mapping):
        return ()
    types = parsed.get("types")
    if not isinstance(types, list):
        return ()
    return tuple(item for item in types if isinstance(item, Mapping))


def _safe_file_blob_oid(path: Path | None) -> str | None:
    if path is None or not path.is_file():
        return None
    try:
        return git_blob_oid(path.read_bytes())
    except OSError:
        return None


def _collect_printed_blob_oids(
    core_notes: tuple[_AgentsViewCoreNote, ...],
    webs: tuple[_AgentsViewWeb, ...],
) -> tuple[tuple[str, str], ...]:
    pairs: list[tuple[str, str]] = []
    seen: set[str] = set()
    for note in core_notes:
        if note.canonical_path in seen:
            continue
        oid = _safe_file_blob_oid(note.source_path)
        if oid is None:
            oid = git_blob_oid(note.section_markdown.encode("utf-8"))
        seen.add(note.canonical_path)
        pairs.append((note.canonical_path, oid))
    for web in webs:
        key = f"{web.slug}.md"
        if key in seen:
            continue
        oid = _safe_file_blob_oid(web.descriptor_path)
        if oid is not None:
            seen.add(key)
            pairs.append((key, oid))
    return tuple(pairs)


__all__ = [
    "AGENTS_VIEW_CANONICAL_PATH",
    "ResolvedAgentsView",
    "resolve_agents_view",
]
