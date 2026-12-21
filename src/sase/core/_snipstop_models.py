"""Shared Snipstop wire types for the catalog and mutation facades.

The names here are public so the sibling ``snipstop_*`` modules can import
them without touching a ``_``-prefixed symbol across files. Each type keeps
the behavior the former monolithic :mod:`sase.core.snipstop_facade` module
used. The public import path remains :mod:`sase.core.snipstop_facade`.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

from sase.core._snippet_wire_common import SnippetCall, SnippetDiagnostic

SnippetConfigSource = Literal["explicit", "env_var", "xdg_config_home", "default_home"]
SnippetLookupKind = Literal["exact", "alias", "prefix", "ambiguous", "not_found"]
SnippetMatchMode = Literal["word", "suffix"]
SnippetScope = Literal["global", "sase", "project"]


@dataclass(frozen=True, slots=True)
class SnipstopConfigPath:
    """Resolved Snipstop user config path and discovery provenance."""

    path: str
    source: SnippetConfigSource
    exists: bool
    parent_dir: str | None


@dataclass(frozen=True, slots=True)
class SnipstopWriteTarget:
    """Chezmoi-aware write target paired with a read config path."""

    read_path: str
    write_path: str
    apply_target: str | None
    via_chezmoi: bool


@dataclass(frozen=True, slots=True)
class SnipstopSettings:
    """Typed Snipstop ``settings:`` block."""

    capitalize_aliases: bool
    chezmoi: bool
    capture_tab_mode: str


@dataclass(frozen=True, slots=True)
class SnipstopCatalogEntry:
    """Single composed Snipstop entry returned by ``load_snipstop_catalog``."""

    trigger: str
    raw_template: str
    composed_template: str
    scope: str
    origin: str
    match_mode: SnippetMatchMode
    capitalize: bool | None
    description: str | None
    direct_tab: bool | None
    source_path: str | None
    aliases: tuple[str, ...]
    outbound: tuple[str, ...]
    inbound: tuple[str, ...]
    calls: tuple[SnippetCall, ...]
    required_vars: tuple[str, ...]
    capture_eligible: bool
    capture_field_count: int
    capture_omission_reason: str | None


@dataclass(frozen=True, slots=True)
class SnipstopCatalogResult:
    """Validated result from ``load_snipstop_catalog``."""

    schema_version: int
    config_path: str
    config_exists: bool
    project_overlay_path: str | None
    revision_digest: str
    config_digest: str
    project_overlay_digest: str | None
    settings: SnipstopSettings
    entries: tuple[SnipstopCatalogEntry, ...]
    composed_templates: dict[str, str]
    alias_provenance: dict[str, str]
    diagnostics: tuple[SnippetDiagnostic, ...]


@dataclass(frozen=True, slots=True)
class SnipstopRewrittenCaller:
    """Caller template rewritten by a trigger rename."""

    trigger: str
    scope: str
    replacements: int


@dataclass(frozen=True, slots=True)
class SnipstopMutationPlan:
    """Dry-run YAML mutation plan returned by Rust planners."""

    read_path: str
    write_path: str
    apply_target: str | None
    via_chezmoi: bool
    use_chezmoi: bool
    before_digest: str
    after_digest: str
    unified_diff: str
    rewritten_callers: tuple[SnipstopRewrittenCaller, ...]
    inbound_callers: tuple[str, ...]
    diagnostics: tuple[SnippetDiagnostic, ...]


@dataclass(frozen=True, slots=True)
class SnipstopConflict:
    """Structured optimistic-concurrency conflict payload from Rust."""

    path: str
    expected: str
    actual: str


@dataclass(frozen=True, slots=True)
class SnipstopMutationApplyResult:
    """Result from applying a Snipstop YAML mutation."""

    read_path: str
    write_path: str
    apply_target: str | None
    source_saved: bool
    written_digest: str | None
    via_chezmoi: bool
    chezmoi_applied: bool
    apply_error: str | None
    conflict: SnipstopConflict | None


@dataclass(frozen=True, slots=True)
class SnipstopLookupResult:
    """Lookup/resolution result for a trigger query in Snipstop."""

    query: str
    kind: SnippetLookupKind
    trigger: str | None
    candidates: tuple[str, ...]
    suggestions: tuple[str, ...]


__all__ = [
    "SnippetConfigSource",
    "SnippetLookupKind",
    "SnippetMatchMode",
    "SnippetScope",
    "SnipstopCatalogEntry",
    "SnipstopCatalogResult",
    "SnipstopConfigPath",
    "SnipstopConflict",
    "SnipstopLookupResult",
    "SnipstopMutationApplyResult",
    "SnipstopMutationPlan",
    "SnipstopRewrittenCaller",
    "SnipstopSettings",
    "SnipstopWriteTarget",
]
