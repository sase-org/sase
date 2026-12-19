"""Validated Python facade for Rust snippet catalog composition and Snipstop."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from sase.core._snippet_wire_common import (
    SNIPSTOP_WIRE_SCHEMA_VERSION,
    SnippetCall,
    SnippetCallStatus,
    SnippetConflictError,
    SnippetDiagnostic,
    SnippetSourceSpan,
    SnippetTriggerValidation,
    require_call,
    require_diagnostics,
    require_string_mapping,
    require_trigger_validation,
)
from sase.core.rust import require_rust_binding
from sase.core.snipstop_facade import (
    SnippetConfigSource,
    SnippetLookupKind,
    SnippetMatchMode,
    SnippetScope,
    SnipstopCatalogEntry,
    SnipstopCatalogResult,
    SnipstopConfigPath,
    SnipstopConflict,
    SnipstopLookupResult,
    SnipstopMutationApplyResult,
    SnipstopMutationPlan,
    SnipstopRewrittenCaller,
    SnipstopSettings,
    SnipstopWriteTarget,
    apply_snipstop_delete,
    apply_snipstop_move,
    apply_snipstop_upsert,
    load_snipstop_catalog,
    plan_snipstop_delete,
    plan_snipstop_move,
    plan_snipstop_upsert,
    render_snipstop_entry_yaml,
    resolve_snipstop_config_path,
    resolve_snipstop_write_target,
    retry_snipstop_chezmoi_apply,
    snipstop_content_digest,
    snipstop_lookup_trigger,
    snipstop_wire_schema_version,
    validate_snippet_trigger_for_mode,
)


@dataclass(frozen=True, slots=True)
class ComposedSnippetCatalog:
    """Normalized result from the shared Rust snippet catalog composer."""

    templates: dict[str, str]
    alias_provenance: dict[str, str]
    triggers: dict[str, SnippetTriggerValidation]
    calls: dict[str, tuple[SnippetCall, ...]]
    outbound: dict[str, tuple[str, ...]]
    inbound: dict[str, tuple[str, ...]]
    diagnostics: tuple[SnippetDiagnostic, ...]


_ComposedSnippetCatalog = ComposedSnippetCatalog


def compose_snippet_catalog(
    explicit_templates: Mapping[str, str],
) -> ComposedSnippetCatalog:
    """Compose explicit snippet templates through the shared Rust contract."""
    explicit = dict(explicit_templates)
    binding = require_rust_binding("compose_snippet_catalog")
    payload: Any = binding(explicit)
    if not isinstance(payload, Mapping):
        raise TypeError(
            "compose_snippet_catalog returned a non-mapping top-level payload"
        )

    ctx = "compose_snippet_catalog"
    templates = require_string_mapping(
        payload.get("templates"), "templates", context=ctx
    )
    alias_provenance = require_string_mapping(
        payload.get("alias_provenance"), "alias_provenance", context=ctx
    )
    triggers = _require_trigger_map(payload.get("triggers"))
    calls = _require_calls_map(payload.get("calls"))
    outbound = _require_string_list_mapping(payload.get("outbound"), "outbound")
    inbound = _require_string_list_mapping(payload.get("inbound"), "inbound")
    diagnostics = require_diagnostics(payload.get("diagnostics"), context=ctx)

    for alias, source in alias_provenance.items():
        if alias not in templates:
            raise ValueError(
                "compose_snippet_catalog alias provenance references missing "
                f"final template {alias!r}"
            )
        if source not in explicit:
            raise ValueError(
                "compose_snippet_catalog alias provenance references missing "
                f"explicit source {source!r}"
            )

    _require_explicit_keys(triggers, explicit, "triggers")
    _require_explicit_keys(calls, explicit, "calls")
    _require_explicit_keys(outbound, explicit, "outbound")
    _require_explicit_keys(inbound, explicit, "inbound")
    for trigger, trigger_calls in calls.items():
        for call in trigger_calls:
            if (
                call.canonical_target is not None
                and call.canonical_target not in explicit
            ):
                raise ValueError(
                    "compose_snippet_catalog call canonical target "
                    f"{call.canonical_target!r} on {trigger!r} is not explicit"
                )

    return ComposedSnippetCatalog(
        templates=templates,
        alias_provenance=alias_provenance,
        triggers=triggers,
        calls=calls,
        outbound=outbound,
        inbound=inbound,
        diagnostics=diagnostics,
    )


def validate_snippet_trigger(trigger: str) -> SnippetTriggerValidation:
    """Return the Rust trigger-shape check for a single trigger string."""
    binding = require_rust_binding("validate_snippet_trigger")
    payload: Any = binding(trigger)
    return require_trigger_validation(
        payload,
        "validate_snippet_trigger",
        context="compose_snippet_catalog",
    )


def _require_string_list_mapping(value: Any, field: str) -> dict[str, tuple[str, ...]]:
    if not isinstance(value, Mapping):
        raise TypeError(f"compose_snippet_catalog field {field!r} must be a mapping")

    normalized: dict[str, tuple[str, ...]] = {}
    for key, item in value.items():
        if not isinstance(key, str):
            raise TypeError(
                f"compose_snippet_catalog field {field!r} contains "
                f"non-string key {key!r}"
            )
        if not isinstance(item, Sequence) or isinstance(item, str | bytes):
            raise TypeError(
                f"compose_snippet_catalog field {field!r} contains "
                f"non-list value for key {key!r}"
            )
        names: list[str] = []
        for entry in item:
            if not isinstance(entry, str):
                raise TypeError(
                    f"compose_snippet_catalog field {field!r} contains "
                    f"non-string entry for key {key!r}"
                )
            names.append(entry)
        normalized[key] = tuple(names)
    return normalized


def _require_explicit_keys(
    value: Mapping[str, object], explicit: Mapping[str, str], field: str
) -> None:
    extra = sorted(key for key in value if key not in explicit)
    missing = sorted(key for key in explicit if key not in value)
    if extra:
        raise ValueError(
            f"compose_snippet_catalog field {field!r} contains unexpected "
            f"explicit key {extra[0]!r}"
        )
    if missing:
        raise ValueError(
            f"compose_snippet_catalog field {field!r} is missing explicit "
            f"key {missing[0]!r}"
        )


def _require_trigger_map(value: Any) -> dict[str, SnippetTriggerValidation]:
    if not isinstance(value, Mapping):
        raise TypeError("compose_snippet_catalog field 'triggers' must be a mapping")
    normalized: dict[str, SnippetTriggerValidation] = {}
    for key, item in value.items():
        if not isinstance(key, str):
            raise TypeError(
                "compose_snippet_catalog field 'triggers' contains "
                f"non-string key {key!r}"
            )
        normalized[key] = require_trigger_validation(
            item,
            f"triggers[{key}]",
            context="compose_snippet_catalog",
            expected_trigger=key,
        )
    return normalized


def _require_calls_map(value: Any) -> dict[str, tuple[SnippetCall, ...]]:
    if not isinstance(value, Mapping):
        raise TypeError("compose_snippet_catalog field 'calls' must be a mapping")
    normalized: dict[str, tuple[SnippetCall, ...]] = {}
    for key, item in value.items():
        if not isinstance(key, str):
            raise TypeError(
                f"compose_snippet_catalog field 'calls' contains non-string key {key!r}"
            )
        if not isinstance(item, Sequence) or isinstance(item, str | bytes):
            raise TypeError(
                f"compose_snippet_catalog field 'calls[{key}]' must be a list"
            )
        normalized[key] = tuple(
            require_call(
                entry, f"calls[{key}][{index}]", context="compose_snippet_catalog"
            )
            for index, entry in enumerate(item)
        )
    return normalized


__all__ = [
    "SNIPSTOP_WIRE_SCHEMA_VERSION",
    "ComposedSnippetCatalog",
    "SnippetCall",
    "SnippetCallStatus",
    "SnippetConfigSource",
    "SnippetConflictError",
    "SnippetDiagnostic",
    "SnippetLookupKind",
    "SnippetMatchMode",
    "SnippetScope",
    "SnippetSourceSpan",
    "SnippetTriggerValidation",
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
    "compose_snippet_catalog",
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
    "validate_snippet_trigger",
    "validate_snippet_trigger_for_mode",
]
