"""Load, resolve, and look up the Snipstop catalog through Rust.

Split out of :mod:`sase.core.snipstop_facade` to keep each module under
the 500-line cap. YAML mutations live in
:mod:`sase.core.snipstop_mutations`. The public import path remains
:mod:`sase.core.snipstop_facade`.
"""

from __future__ import annotations

import os
from collections.abc import Mapping, Sequence
from typing import Any

from sase.core._snippet_wire_common import (
    SNIPSTOP_WIRE_SCHEMA_VERSION,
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
from sase.core._snipstop_models import (
    SnippetConfigSource,
    SnippetLookupKind,
    SnippetMatchMode,
    SnipstopCatalogEntry,
    SnipstopCatalogResult,
    SnipstopConfigPath,
    SnipstopLookupResult,
    SnipstopSettings,
    SnipstopWriteTarget,
)
from sase.core.rust import require_rust_binding

_CONFIG_SOURCES = frozenset({"explicit", "env_var", "xdg_config_home", "default_home"})
_LOOKUP_KINDS = frozenset({"exact", "alias", "prefix", "ambiguous", "not_found"})
_MATCH_MODES = frozenset({"word", "suffix"})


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
    "load_snipstop_catalog",
    "render_snipstop_entry_yaml",
    "resolve_snipstop_config_path",
    "resolve_snipstop_write_target",
    "snipstop_content_digest",
    "snipstop_lookup_trigger",
    "snipstop_wire_schema_version",
    "validate_snippet_trigger_for_mode",
]
