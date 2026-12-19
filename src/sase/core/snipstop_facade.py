"""Validated Python facade for the Rust Snipstop catalog and YAML mutator."""

from __future__ import annotations

import os
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Literal

from sase.core._snippet_wire_common import (
    SNIPSTOP_WIRE_SCHEMA_VERSION,
    SnippetCall,
    SnippetConflictError,
    SnippetDiagnostic,
    SnippetTriggerValidation,
    require_bool,
    require_call,
    require_diagnostics,
    require_nonneg_int,
    require_optional_bool,
    require_optional_nonneg_int,
    require_optional_str,
    require_str,
    require_str_tuple,
    require_string_mapping,
    require_trigger_validation,
)
from sase.core.rust import require_rust_binding

SnippetConfigSource = Literal["explicit", "env_var", "xdg_config_home", "default_home"]
SnippetLookupKind = Literal["exact", "alias", "prefix", "ambiguous", "not_found"]
SnippetMatchMode = Literal["word", "suffix"]
SnippetScope = Literal["global", "sase", "project"]

_CONFIG_SOURCES = frozenset({"explicit", "env_var", "xdg_config_home", "default_home"})
_LOOKUP_KINDS = frozenset({"exact", "alias", "prefix", "ambiguous", "not_found"})
_MATCH_MODES = frozenset({"word", "suffix"})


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


def snipstop_wire_schema_version() -> int:
    """Return the wire schema version reported by the compiled Rust module."""
    binding = require_rust_binding("snipstop_wire_schema_version")
    version = int(binding())
    if version != SNIPSTOP_WIRE_SCHEMA_VERSION:
        raise ValueError(
            f"snipstop wire schema mismatch: got {version}, expected {SNIPSTOP_WIRE_SCHEMA_VERSION}"
        )
    return version


def validate_snippet_trigger_for_mode(
    trigger: str,
    match_mode: SnippetMatchMode = "word",
) -> SnippetTriggerValidation:
    """Validate *trigger* for the requested *match_mode* via Rust."""
    binding = require_rust_binding("validate_snippet_trigger_for_mode")
    payload: Any = binding(trigger, match_mode)
    return require_trigger_validation(
        payload,
        "result",
        context="validate_snippet_trigger_for_mode",
    )


def resolve_snipstop_config_path(
    explicit: str | os.PathLike[str] | None = None,
) -> SnipstopConfigPath:
    """Resolve the active Snipstop user config path through Rust."""
    binding = require_rust_binding("resolve_snipstop_config_path")
    arg = os.fspath(explicit) if explicit is not None else None
    payload: Any = binding(arg)
    ctx = "resolve_snipstop_config_path"
    if not isinstance(payload, Mapping):
        raise TypeError(f"{ctx} returned a non-mapping payload")
    source = payload.get("source")
    if source not in _CONFIG_SOURCES:
        raise ValueError(f"{ctx} returned unknown source {source!r}")
    typed_source: SnippetConfigSource = source  # type: ignore[assignment]
    return SnipstopConfigPath(
        path=require_str(payload.get("path"), "path", context=ctx),
        source=typed_source,
        exists=require_bool(payload.get("exists"), "exists", context=ctx),
        parent_dir=require_optional_str(
            payload.get("parent_dir"), "parent_dir", context=ctx
        ),
    )


def resolve_snipstop_write_target(
    read_path: str | os.PathLike[str],
    *,
    use_chezmoi: bool,
) -> SnipstopWriteTarget:
    """Resolve the chezmoi-aware write target for *read_path* through Rust."""
    binding = require_rust_binding("resolve_snipstop_write_target")
    payload: Any = binding(os.fspath(read_path), use_chezmoi)
    ctx = "resolve_snipstop_write_target"
    if not isinstance(payload, Mapping):
        raise TypeError(f"{ctx} returned a non-mapping payload")
    return SnipstopWriteTarget(
        read_path=require_str(payload.get("read_path"), "read_path", context=ctx),
        write_path=require_str(payload.get("write_path"), "write_path", context=ctx),
        apply_target=require_optional_str(
            payload.get("apply_target"), "apply_target", context=ctx
        ),
        via_chezmoi=require_bool(
            payload.get("via_chezmoi"), "via_chezmoi", context=ctx
        ),
    )


def snipstop_content_digest(data: str | bytes) -> str:
    """Return the SHA-256 hex digest computed by Rust."""
    binding = require_rust_binding("snipstop_content_digest")
    raw: Any = binding(data)
    if not isinstance(raw, str) or len(raw) != 64:
        raise ValueError(f"snipstop_content_digest returned invalid digest {raw!r}")
    return raw


def load_snipstop_catalog(
    *,
    config_path: str | os.PathLike[str] | None = None,
    project_dir: str | os.PathLike[str] | None = None,
) -> SnipstopCatalogResult:
    """Load and compose the Snipstop catalog through Rust."""
    binding = require_rust_binding("load_snipstop_catalog")
    payload: Any = binding(
        {
            "config_path": os.fspath(config_path) if config_path is not None else None,
            "project_dir": os.fspath(project_dir) if project_dir is not None else None,
        }
    )
    ctx = "load_snipstop_catalog"
    if not isinstance(payload, Mapping):
        raise TypeError(f"{ctx} returned a non-mapping top-level payload")
    schema_version = require_nonneg_int(
        payload.get("schema_version"), "schema_version", context=ctx
    )
    if schema_version != SNIPSTOP_WIRE_SCHEMA_VERSION:
        raise ValueError(
            f"{ctx} returned unsupported schema_version {schema_version!r}"
        )
    settings_raw = payload.get("settings")
    if not isinstance(settings_raw, Mapping):
        raise TypeError(f"{ctx} field 'settings' must be a mapping")
    settings = SnipstopSettings(
        capitalize_aliases=require_bool(
            settings_raw.get("capitalize_aliases"),
            "settings.capitalize_aliases",
            context=ctx,
        ),
        chezmoi=require_bool(
            settings_raw.get("chezmoi"), "settings.chezmoi", context=ctx
        ),
        capture_tab_mode=require_str(
            settings_raw.get("capture_tab_mode"),
            "settings.capture_tab_mode",
            context=ctx,
        ),
    )
    entries_raw = payload.get("entries")
    if not isinstance(entries_raw, Sequence) or isinstance(entries_raw, str | bytes):
        raise TypeError(f"{ctx} field 'entries' must be a list")
    entries = tuple(
        _decode_catalog_entry(item, f"entries[{idx}]", context=ctx)
        for idx, item in enumerate(entries_raw)
    )
    return SnipstopCatalogResult(
        schema_version=schema_version,
        config_path=require_str(payload.get("config_path"), "config_path", context=ctx),
        config_exists=require_bool(
            payload.get("config_exists"), "config_exists", context=ctx
        ),
        project_overlay_path=require_optional_str(
            payload.get("project_overlay_path"), "project_overlay_path", context=ctx
        ),
        revision_digest=require_str(
            payload.get("revision_digest"), "revision_digest", context=ctx
        ),
        config_digest=require_str(
            payload.get("config_digest"), "config_digest", context=ctx
        ),
        project_overlay_digest=require_optional_str(
            payload.get("project_overlay_digest"),
            "project_overlay_digest",
            context=ctx,
        ),
        settings=settings,
        entries=entries,
        composed_templates=require_string_mapping(
            payload.get("composed_templates"), "composed_templates", context=ctx
        ),
        alias_provenance=require_string_mapping(
            payload.get("alias_provenance"), "alias_provenance", context=ctx
        ),
        diagnostics=require_diagnostics(payload.get("diagnostics"), context=ctx),
    )


def plan_snipstop_upsert(
    *,
    config_path: str | os.PathLike[str],
    trigger: str,
    body: str,
    scope: SnippetScope = "global",
    match_mode: SnippetMatchMode = "word",
    project_overlay_path: str | os.PathLike[str] | None = None,
    capitalize: bool | None = None,
    description: str | None = None,
    direct_tab: bool | None = None,
    force: bool = False,
    strict_missing_targets: bool = False,
    expected_digest: str | None = None,
) -> SnipstopMutationPlan:
    """Plan an insert or overwrite of *trigger* in Snipstop YAML."""
    return _plan_mutation(
        "plan_snipstop_upsert",
        _upsert_request(
            config_path=config_path,
            trigger=trigger,
            body=body,
            scope=scope,
            match_mode=match_mode,
            project_overlay_path=project_overlay_path,
            capitalize=capitalize,
            description=description,
            direct_tab=direct_tab,
            force=force,
            strict_missing_targets=strict_missing_targets,
            expected_digest=expected_digest,
        ),
    )


def apply_snipstop_upsert(
    *,
    config_path: str | os.PathLike[str],
    trigger: str,
    body: str,
    scope: SnippetScope = "global",
    match_mode: SnippetMatchMode = "word",
    project_overlay_path: str | os.PathLike[str] | None = None,
    capitalize: bool | None = None,
    description: str | None = None,
    direct_tab: bool | None = None,
    force: bool = False,
    strict_missing_targets: bool = False,
    expected_digest: str | None = None,
    raise_on_conflict: bool = True,
) -> SnipstopMutationApplyResult:
    """Apply an insert or overwrite of *trigger* in Snipstop YAML."""
    return _apply_mutation(
        "apply_snipstop_upsert",
        _upsert_request(
            config_path=config_path,
            trigger=trigger,
            body=body,
            scope=scope,
            match_mode=match_mode,
            project_overlay_path=project_overlay_path,
            capitalize=capitalize,
            description=description,
            direct_tab=direct_tab,
            force=force,
            strict_missing_targets=strict_missing_targets,
            expected_digest=expected_digest,
        ),
        raise_on_conflict=raise_on_conflict,
    )


def plan_snipstop_delete(
    *,
    config_path: str | os.PathLike[str],
    trigger: str,
    scope: SnippetScope = "global",
    project_overlay_path: str | os.PathLike[str] | None = None,
    force: bool = False,
    expected_digest: str | None = None,
) -> SnipstopMutationPlan:
    """Plan removal of *trigger* from *scope* in Snipstop YAML."""
    return _plan_mutation(
        "plan_snipstop_delete",
        _delete_request(
            config_path=config_path,
            trigger=trigger,
            scope=scope,
            project_overlay_path=project_overlay_path,
            force=force,
            expected_digest=expected_digest,
        ),
    )


def apply_snipstop_delete(
    *,
    config_path: str | os.PathLike[str],
    trigger: str,
    scope: SnippetScope = "global",
    project_overlay_path: str | os.PathLike[str] | None = None,
    force: bool = False,
    expected_digest: str | None = None,
    raise_on_conflict: bool = True,
) -> SnipstopMutationApplyResult:
    """Apply removal of *trigger* from *scope* in Snipstop YAML."""
    return _apply_mutation(
        "apply_snipstop_delete",
        _delete_request(
            config_path=config_path,
            trigger=trigger,
            scope=scope,
            project_overlay_path=project_overlay_path,
            force=force,
            expected_digest=expected_digest,
        ),
        raise_on_conflict=raise_on_conflict,
    )


def plan_snipstop_move(
    *,
    config_path: str | os.PathLike[str],
    from_scope: SnippetScope,
    from_trigger: str,
    to_scope: SnippetScope,
    to_trigger: str,
    project_overlay_path: str | os.PathLike[str] | None = None,
    force: bool = False,
    expected_digest: str | None = None,
) -> SnipstopMutationPlan:
    """Plan a rename and/or scope move of a snippet in Snipstop YAML."""
    return _plan_mutation(
        "plan_snipstop_move",
        _move_request(
            config_path=config_path,
            from_scope=from_scope,
            from_trigger=from_trigger,
            to_scope=to_scope,
            to_trigger=to_trigger,
            project_overlay_path=project_overlay_path,
            force=force,
            expected_digest=expected_digest,
        ),
    )


def apply_snipstop_move(
    *,
    config_path: str | os.PathLike[str],
    from_scope: SnippetScope,
    from_trigger: str,
    to_scope: SnippetScope,
    to_trigger: str,
    project_overlay_path: str | os.PathLike[str] | None = None,
    force: bool = False,
    expected_digest: str | None = None,
    raise_on_conflict: bool = True,
) -> SnipstopMutationApplyResult:
    """Apply a rename and/or scope move of a snippet in Snipstop YAML."""
    return _apply_mutation(
        "apply_snipstop_move",
        _move_request(
            config_path=config_path,
            from_scope=from_scope,
            from_trigger=from_trigger,
            to_scope=to_scope,
            to_trigger=to_trigger,
            project_overlay_path=project_overlay_path,
            force=force,
            expected_digest=expected_digest,
        ),
        raise_on_conflict=raise_on_conflict,
    )


def retry_snipstop_chezmoi_apply(apply_target: str | os.PathLike[str]) -> bool:
    """Retry applying the chezmoi source file *apply_target* via Rust."""
    binding = require_rust_binding("retry_snipstop_chezmoi_apply")
    payload: Any = binding(os.fspath(apply_target))
    if not isinstance(payload, Mapping):
        raise TypeError("retry_snipstop_chezmoi_apply returned a non-mapping payload")
    return require_bool(
        payload.get("applied"), "applied", context="retry_snipstop_chezmoi_apply"
    )


def render_snipstop_entry_yaml(
    trigger: str,
    body: str,
    *,
    match_mode: SnippetMatchMode = "word",
    capitalize: bool | None = None,
    description: str | None = None,
    direct_tab: bool | None = None,
    entry_indent: int = 0,
) -> tuple[str, ...]:
    """Render one Snipstop YAML entry cleanly via Rust."""
    binding = require_rust_binding("render_snipstop_entry_yaml")
    payload: Any = binding(
        trigger,
        body,
        match_mode,
        capitalize,
        description,
        direct_tab,
        entry_indent,
    )
    if not isinstance(payload, Sequence) or isinstance(payload, str | bytes):
        raise TypeError("render_snipstop_entry_yaml returned a non-list payload")
    lines: list[str] = []
    for entry in payload:
        if not isinstance(entry, str):
            raise TypeError("render_snipstop_entry_yaml returned a non-string line")
        lines.append(entry)
    return tuple(lines)


def snipstop_lookup_trigger(
    query: str,
    *,
    config_path: str | os.PathLike[str] | None = None,
    project_dir: str | os.PathLike[str] | None = None,
) -> SnipstopLookupResult:
    """Resolve an exact or prefix trigger query through Rust."""
    binding = require_rust_binding("snipstop_lookup_trigger")
    payload: Any = binding(
        {
            "query": query,
            "config_path": os.fspath(config_path) if config_path is not None else None,
            "project_dir": os.fspath(project_dir) if project_dir is not None else None,
        }
    )
    ctx = "snipstop_lookup_trigger"
    if not isinstance(payload, Mapping):
        raise TypeError(f"{ctx} returned a non-mapping payload")
    kind = payload.get("kind")
    if kind not in _LOOKUP_KINDS:
        raise ValueError(f"{ctx} returned invalid kind {kind!r}")
    typed_kind: SnippetLookupKind = kind  # type: ignore[assignment]
    return SnipstopLookupResult(
        query=require_str(payload.get("query"), "query", context=ctx),
        kind=typed_kind,
        trigger=require_optional_str(payload.get("trigger"), "trigger", context=ctx),
        candidates=require_str_tuple(
            payload.get("candidates"), "candidates", context=ctx
        ),
        suggestions=require_str_tuple(
            payload.get("suggestions"), "suggestions", context=ctx
        ),
    )


def _upsert_request(
    *,
    config_path: str | os.PathLike[str],
    trigger: str,
    body: str,
    scope: SnippetScope,
    match_mode: SnippetMatchMode,
    project_overlay_path: str | os.PathLike[str] | None,
    capitalize: bool | None,
    description: str | None,
    direct_tab: bool | None,
    force: bool,
    strict_missing_targets: bool,
    expected_digest: str | None,
) -> dict[str, object]:
    return {
        "config_path": os.fspath(config_path),
        "project_overlay_path": (
            os.fspath(project_overlay_path)
            if project_overlay_path is not None
            else None
        ),
        "scope": scope,
        "trigger": trigger,
        "body": body,
        "match_mode": match_mode,
        "capitalize": capitalize,
        "description": description,
        "direct_tab": direct_tab,
        "force": force,
        "strict_missing_targets": strict_missing_targets,
        "expected_digest": expected_digest,
    }


def _delete_request(
    *,
    config_path: str | os.PathLike[str],
    trigger: str,
    scope: SnippetScope,
    project_overlay_path: str | os.PathLike[str] | None,
    force: bool,
    expected_digest: str | None,
) -> dict[str, object]:
    return {
        "config_path": os.fspath(config_path),
        "project_overlay_path": (
            os.fspath(project_overlay_path)
            if project_overlay_path is not None
            else None
        ),
        "scope": scope,
        "trigger": trigger,
        "force": force,
        "expected_digest": expected_digest,
    }


def _move_request(
    *,
    config_path: str | os.PathLike[str],
    from_scope: SnippetScope,
    from_trigger: str,
    to_scope: SnippetScope,
    to_trigger: str,
    project_overlay_path: str | os.PathLike[str] | None,
    force: bool,
    expected_digest: str | None,
) -> dict[str, object]:
    return {
        "config_path": os.fspath(config_path),
        "project_overlay_path": (
            os.fspath(project_overlay_path)
            if project_overlay_path is not None
            else None
        ),
        "scope": from_scope,
        "trigger": from_trigger,
        "from_scope": from_scope,
        "from_trigger": from_trigger,
        "to_scope": to_scope,
        "to_trigger": to_trigger,
        "force": force,
        "expected_digest": expected_digest,
    }


def _plan_mutation(
    binding_name: str,
    request: dict[str, object],
) -> SnipstopMutationPlan:
    binding = require_rust_binding(binding_name)
    payload: Any = binding(request)
    if not isinstance(payload, Mapping):
        raise TypeError(f"{binding_name} returned a non-mapping payload")
    raw_callers = payload.get("rewritten_callers")
    if not isinstance(raw_callers, Sequence) or isinstance(raw_callers, str | bytes):
        raise TypeError(f"{binding_name} field 'rewritten_callers' must be a list")
    rewritten: list[SnipstopRewrittenCaller] = []
    for idx, caller in enumerate(raw_callers):
        if not isinstance(caller, Mapping):
            raise TypeError(
                f"{binding_name} field 'rewritten_callers[{idx}]' must be a mapping"
            )
        rewritten.append(
            SnipstopRewrittenCaller(
                trigger=require_str(
                    caller.get("trigger"),
                    f"rewritten_callers[{idx}].trigger",
                    context=binding_name,
                ),
                scope=require_str(
                    caller.get("scope"),
                    f"rewritten_callers[{idx}].scope",
                    context=binding_name,
                ),
                replacements=require_nonneg_int(
                    caller.get("replacements"),
                    f"rewritten_callers[{idx}].replacements",
                    context=binding_name,
                ),
            )
        )
    return SnipstopMutationPlan(
        read_path=require_str(
            payload.get("read_path"), "read_path", context=binding_name
        ),
        write_path=require_str(
            payload.get("write_path"), "write_path", context=binding_name
        ),
        apply_target=require_optional_str(
            payload.get("apply_target"), "apply_target", context=binding_name
        ),
        via_chezmoi=require_bool(
            payload.get("via_chezmoi"), "via_chezmoi", context=binding_name
        ),
        use_chezmoi=require_bool(
            payload.get("use_chezmoi"), "use_chezmoi", context=binding_name
        ),
        before_digest=require_str(
            payload.get("before_digest"), "before_digest", context=binding_name
        ),
        after_digest=require_str(
            payload.get("after_digest"), "after_digest", context=binding_name
        ),
        unified_diff=require_str(
            payload.get("unified_diff"), "unified_diff", context=binding_name
        ),
        rewritten_callers=tuple(rewritten),
        inbound_callers=require_str_tuple(
            payload.get("inbound_callers"), "inbound_callers", context=binding_name
        ),
        diagnostics=require_diagnostics(
            payload.get("diagnostics"), context=binding_name
        ),
    )


def _apply_mutation(
    binding_name: str,
    request: dict[str, object],
    *,
    raise_on_conflict: bool,
) -> SnipstopMutationApplyResult:
    binding = require_rust_binding(binding_name)
    payload: Any = binding(request)
    if not isinstance(payload, Mapping):
        raise TypeError(f"{binding_name} returned a non-mapping payload")
    raw_conflict = payload.get("conflict")
    conflict: SnipstopConflict | None = None
    if raw_conflict is not None:
        if not isinstance(raw_conflict, Mapping):
            raise TypeError(
                f"{binding_name} field 'conflict' must be a mapping or null"
            )
        conflict = SnipstopConflict(
            path=require_str(
                raw_conflict.get("path"), "conflict.path", context=binding_name
            ),
            expected=require_str(
                raw_conflict.get("expected"), "conflict.expected", context=binding_name
            ),
            actual=require_str(
                raw_conflict.get("actual"), "conflict.actual", context=binding_name
            ),
        )
        if raise_on_conflict:
            raise SnippetConflictError(
                conflict.path, conflict.expected, conflict.actual
            )
    return SnipstopMutationApplyResult(
        read_path=require_str(
            payload.get("read_path"), "read_path", context=binding_name
        ),
        write_path=require_str(
            payload.get("write_path"), "write_path", context=binding_name
        ),
        apply_target=require_optional_str(
            payload.get("apply_target"), "apply_target", context=binding_name
        ),
        source_saved=require_bool(
            payload.get("source_saved"), "source_saved", context=binding_name
        ),
        written_digest=require_optional_str(
            payload.get("written_digest"), "written_digest", context=binding_name
        ),
        via_chezmoi=require_bool(
            payload.get("via_chezmoi"), "via_chezmoi", context=binding_name
        ),
        chezmoi_applied=require_bool(
            payload.get("chezmoi_applied"), "chezmoi_applied", context=binding_name
        ),
        apply_error=require_optional_str(
            payload.get("apply_error"), "apply_error", context=binding_name
        ),
        conflict=conflict,
    )


def _decode_catalog_entry(
    value: Any,
    field: str,
    *,
    context: str,
) -> SnipstopCatalogEntry:
    if not isinstance(value, Mapping):
        raise TypeError(f"{context} field {field!r} must be a mapping")
    match_mode = value.get("match_mode")
    if match_mode not in _MATCH_MODES:
        raise ValueError(
            f"{context} field {field!r} match_mode must be 'word' or 'suffix'"
        )
    typed_mode: SnippetMatchMode = match_mode  # type: ignore[assignment]
    raw_calls = value.get("calls")
    if not isinstance(raw_calls, Sequence) or isinstance(raw_calls, str | bytes):
        raise TypeError(f"{context} field {field!r}.calls must be a list")
    calls = tuple(
        require_call(item, f"{field}.calls[{idx}]", context=context)
        for idx, item in enumerate(raw_calls)
    )
    direct_tab = value.get("direct_tab")
    if direct_tab is not None and not isinstance(direct_tab, bool):
        raise TypeError(
            f"{context} field {field!r}.direct_tab must be a boolean or null"
        )
    return SnipstopCatalogEntry(
        trigger=require_str(value.get("trigger"), f"{field}.trigger", context=context),
        raw_template=require_str(
            value.get("raw_template"), f"{field}.raw_template", context=context
        ),
        composed_template=require_str(
            value.get("composed_template"),
            f"{field}.composed_template",
            context=context,
        ),
        scope=require_str(value.get("scope"), f"{field}.scope", context=context),
        origin=require_str(value.get("origin"), f"{field}.origin", context=context),
        match_mode=typed_mode,
        capitalize=require_optional_bool(
            value.get("capitalize"), f"{field}.capitalize", context=context
        ),
        description=require_optional_str(
            value.get("description"), f"{field}.description", context=context
        ),
        direct_tab=direct_tab,
        source_path=require_optional_str(
            value.get("source_path"), f"{field}.source_path", context=context
        ),
        aliases=require_str_tuple(
            value.get("aliases"), f"{field}.aliases", context=context
        ),
        outbound=require_str_tuple(
            value.get("outbound"), f"{field}.outbound", context=context
        ),
        inbound=require_str_tuple(
            value.get("inbound"), f"{field}.inbound", context=context
        ),
        calls=calls,
        required_vars=require_str_tuple(
            value.get("required_vars"), f"{field}.required_vars", context=context
        ),
        capture_eligible=require_bool(
            value.get("capture_eligible"),
            f"{field}.capture_eligible",
            context=context,
        ),
        capture_field_count=require_optional_nonneg_int(
            value.get("capture_field_count"),
            f"{field}.capture_field_count",
            context=context,
        )
        or 0,
        capture_omission_reason=require_optional_str(
            value.get("capture_omission_reason"),
            f"{field}.capture_omission_reason",
            context=context,
        ),
    )


__all__ = [
    "SNIPSTOP_WIRE_SCHEMA_VERSION",
    "SnippetConfigSource",
    "SnippetConflictError",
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
    "apply_snipstop_delete",
    "apply_snipstop_move",
    "apply_snipstop_upsert",
    "load_snipstop_catalog",
    "plan_snipstop_delete",
    "plan_snipstop_move",
    "plan_snipstop_upsert",
    "render_snipstop_entry_yaml",
    "resolve_snipstop_config_path",
    "resolve_snipstop_write_target",
    "retry_snipstop_chezmoi_apply",
    "snipstop_content_digest",
    "snipstop_lookup_trigger",
    "snipstop_wire_schema_version",
    "validate_snippet_trigger_for_mode",
]
