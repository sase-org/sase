"""Prompt catalog snapshots for sase's TUI.

This module keeps disk/config loading out of Textual event handlers. The app
asks workers to build immutable-enough snapshots here, then swaps the finished
snapshot on the UI thread.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
import os
from pathlib import Path
from typing import Any

from sase.ace.tui.widgets.macro_arg_assist import (
    MacroAssistEntry,
    build_macro_assist_entries,
)
from sase.config.core import CONFIG_DIR, current_config_token, stat_token
from sase.content_layout import (
    discover_project_root,
    resolve_memory_file_sources,
    resolve_project_layout,
    resolve_macro_file_sources,
)
from sase.core.snippet_catalog_facade import (
    compose_snippet_catalog,
    resolve_snipstop_config_path,
)
from sase.snippet.catalog import load_snippet_catalog, prompt_catalog_projection
from sase.macro.loader import (
    detect_project,
    get_macro_search_paths,
)
from sase.macro.project_identity import (
    canonical_macro_project,
    known_project_namespaces,
)

PROMPT_SOURCE_SUFFIXES = frozenset({".md", ".yml", ".yaml"})
PROMPT_SOURCE_DEBOUNCE_S = 0.3


def prompt_source_path_is_relevant(path: Path) -> bool:
    """Return True when a prompt-source watcher path may rebuild the catalog.

    Suffixless paths stay relevant so directory create/move/delete still
    dispatch. Config filenames are included even when their suffix would
    otherwise be ignored, matching :func:`prompt_source_change_touches_config`.
    """
    if prompt_source_change_touches_config((path,)):
        return True
    suffix = path.suffix.lower()
    return (not suffix) or suffix in PROMPT_SOURCE_SUFFIXES


@dataclass(frozen=True, slots=True)
class PromptCatalogSnapshot:
    """App-owned prompt/snippet catalog snapshot."""

    generation: int
    source_token: tuple[Any, ...]
    explicit_snippets: Mapping[str, str]
    snippets: Mapping[str, str]
    user_snippets: Mapping[str, str]
    assist_entries_by_project: Mapping[
        str | None,
        tuple[MacroAssistEntry, ...],
    ]
    snippet_match_modes: Mapping[str, str] = field(default_factory=dict)


def build_prompt_catalog_snapshot(
    *,
    generation: int,
    projects: Iterable[str | None],
    previous_source_token: tuple[Any, ...] | None = None,
    pending_snippet_saves: Mapping[str, str] | None = None,
    config_dirty: bool = False,
) -> PromptCatalogSnapshot | None:
    """Build a complete prompt catalog snapshot off the UI thread.

    Returns ``None`` when the prompt source token has not changed. The caller
    keeps publishing the previous snapshot in that case.
    """
    if config_dirty:
        from sase.config.core import clear_config_cache

        clear_config_cache()

    project_tuple = _normalize_prompt_catalog_projects(projects)
    source_token = _prompt_source_token(project_tuple)
    if previous_source_token is not None and source_token == previous_source_token:
        return None

    catalog = load_snippet_catalog(pending_saves=pending_snippet_saves)
    explicit_snippets, composed_snippets, user_snippets = prompt_catalog_projection(
        catalog
    )
    match_modes: dict[str, str] = {
        entry.trigger: entry.match_mode for entry in catalog.entries
    }
    for alias, source in catalog.alias_provenance.items():
        match_modes.setdefault(alias, match_modes.get(source, "word"))

    assist_entries_by_project: dict[str | None, tuple[MacroAssistEntry, ...]] = {}
    for project in project_tuple:
        assist_entries_by_project[project] = tuple(
            build_macro_assist_entries(project=project)
        )

    return PromptCatalogSnapshot(
        generation=generation,
        source_token=source_token,
        explicit_snippets=dict(explicit_snippets),
        snippets=dict(composed_snippets),
        user_snippets=user_snippets,
        assist_entries_by_project=assist_entries_by_project,
        snippet_match_modes=match_modes,
    )


def compose_pending_snippet_saves(
    explicit_snippets: Mapping[str, str],
    pending_snippet_saves: Mapping[str, str],
) -> dict[str, str]:
    """Overlay and compose session-local snippet saves off the UI thread."""
    explicit = dict(explicit_snippets)
    explicit.update(pending_snippet_saves)
    return compose_snippet_catalog(explicit).templates


def _normalize_prompt_catalog_projects(
    projects: Iterable[str | None],
) -> tuple[str | None, ...]:
    """Return a stable project tuple, always including the default catalog."""
    normalized = {project for project in projects if project}
    return (None, *tuple(sorted(normalized)))


def _prompt_source_token(projects: Iterable[str | None]) -> tuple[Any, ...]:
    """Return a cheap source token for editable prompt/snippet sources."""
    project_tuple = _normalize_prompt_catalog_projects(projects)
    project_dirs = [
        directory
        for project in project_tuple
        if project is not None
        for directory in _project_macro_dirs(project)
    ]
    memory_dirs = [
        directory
        for project in project_tuple
        for directory in _memory_source_dirs(project)
    ]
    return (
        ("projects", project_tuple),
        ("config", current_config_token()),
        ("snipstop", _snipstop_source_tokens(project_tuple)),
        ("macro_files", _prompt_file_tokens(get_macro_search_paths())),
        ("project_files", _project_prompt_file_tokens(project_dirs)),
        ("memory_files", _prompt_file_tokens(memory_dirs)),
    )


def _snipstop_watch_files(projects: Iterable[str | None]) -> tuple[Path, ...]:
    paths = [Path(resolve_snipstop_config_path(None).path)]
    root = discover_project_root()
    if root is not None:
        paths.append(root / ".snipstop.yml")
    workspaces = known_project_namespaces()
    for project in projects:
        name = canonical_macro_project(project or detect_project())
        if name and (workspace := workspaces.get(name)) is not None:
            paths.append(Path(workspace) / ".snipstop.yml")
    return tuple(dict.fromkeys(paths))


def _snipstop_source_tokens(projects: Iterable[str | None]) -> tuple[Any, ...]:
    # Atomic replacement can preserve size and mtime. Include the inode too.
    tokens = []
    for path in _snipstop_watch_files(projects):
        try:
            info = path.stat()
            token = (info.st_ino, info.st_mtime_ns, info.st_size)
        except OSError:
            token = None
        tokens.append((str(path), token))
    return tuple(tokens)


def prompt_source_watch_paths(projects: Iterable[str | None]) -> list[Path]:
    """Return directories to watch for editable prompt/snippet source changes."""
    projects = _normalize_prompt_catalog_projects(projects)
    roots: list[Path] = [
        CONFIG_DIR,
        *[path.parent for path in _snipstop_watch_files(projects)],
        *get_macro_search_paths(),
        *[
            directory
            for project in projects
            if project is not None
            for directory in _project_macro_dirs(project)
        ],
        *[
            directory
            for project in projects
            for directory in _memory_source_dirs(project)
        ],
        *[path.parent for path in _project_config_paths()],
    ]

    watch_paths: dict[str, Path] = {}
    for root in roots:
        path = root.expanduser()
        candidate = path if path.exists() else path.parent
        try:
            if candidate.is_dir():
                watch_paths[str(candidate)] = candidate
        except OSError:
            continue
    return list(watch_paths.values())


def prompt_source_change_touches_config(changed_paths: Iterable[Path]) -> bool:
    """Return whether a watcher burst may contain a merged-config edit.

    This intentionally uses only path names so the UI-thread watcher callback
    never discovers project roots, stats files, or loads configuration.  A
    conservatively classified macro named ``sase.yml`` merely causes one
    extra fresh config read in the catalog worker.
    """
    override = os.environ.get("SNIPSTOP_CONFIG")
    for raw_path in changed_paths:
        path = raw_path.expanduser()
        if path == CONFIG_DIR or (override and path.name == Path(override).name):
            return True
        if path.name in {
            "sase.yml",
            "default_config.yml",
            "snippets.yml",
            ".snipstop.yml",
        }:
            return True
        if path.name.startswith("sase_") and path.suffix.lower() in {
            ".yml",
            ".yaml",
        }:
            return True
    return False


def _prompt_file_tokens(dirs: Iterable[Path]) -> tuple[Any, ...]:
    tokens: list[Any] = []
    for directory in dirs:
        try:
            files = sorted(
                path
                for path in directory.iterdir()
                if path.is_file() and path.suffix.lower() in PROMPT_SOURCE_SUFFIXES
            )
        except OSError:
            files = []
        tokens.append((str(directory), tuple(stat_token(path) for path in files)))
    return tuple(tokens)


def _project_prompt_file_tokens(dirs: Iterable[Path]) -> tuple[Any, ...]:
    return _prompt_file_tokens(dirs)


def _project_macro_dirs(project: str) -> tuple[Path, ...]:
    """Return per-project macro source directories to token/watch.

    The project string is normalized first: these directories are named after
    the canonical user-facing project namespace, so a caller passing a
    ProjectSpec directory key or alias must still watch the same paths.
    """
    canonical = canonical_macro_project(project) or project
    resolved = tuple(
        source.path
        for source in resolve_macro_file_sources(project=canonical)
        if source.path is not None and source.scope == "home_project"
    )
    from sase.legacy_xprompt_names import MACROS_DIRNAME

    configured_macros = CONFIG_DIR / MACROS_DIRNAME / canonical
    directories = (*resolved, configured_macros)
    from sase.legacy_xprompt_names import LEGACY_XPROMPTS_DIRNAME

    configured_legacy = CONFIG_DIR / LEGACY_XPROMPTS_DIRNAME / canonical
    return tuple(dict.fromkeys((*directories, configured_legacy)))


def _memory_source_dirs(project: str | None) -> tuple[Path, ...]:
    """Return flat memory roots that can contribute ``memory/<stem>`` entries."""
    canonical = canonical_macro_project(project) if project is not None else None
    detected = canonical_macro_project(detect_project())
    if canonical is not None and detected != canonical:
        workspace = known_project_namespaces().get(canonical)
        if workspace is not None:
            sources = resolve_memory_file_sources(
                project=canonical,
                project_root=workspace,
            )
        else:
            sources = resolve_memory_file_sources(
                project=canonical,
                include_discovered_project=False,
            )
    else:
        sources = resolve_memory_file_sources(project=canonical)
    roots = [candidate for source in sources for candidate in source.paths.candidates]
    return tuple(dict.fromkeys(roots))


def _project_config_paths() -> tuple[Path, ...]:
    root = discover_project_root()
    if root is None:
        return ()
    return resolve_project_layout(root).config.candidates


__all__ = [
    "PROMPT_SOURCE_DEBOUNCE_S",
    "PROMPT_SOURCE_SUFFIXES",
    "PromptCatalogSnapshot",
    "build_prompt_catalog_snapshot",
    "compose_pending_snippet_saves",
    "prompt_source_change_touches_config",
    "prompt_source_path_is_relevant",
    "prompt_source_watch_paths",
]
