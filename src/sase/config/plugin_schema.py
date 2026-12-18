"""Discovery, validation, and composition of plugin config schemas."""

from __future__ import annotations

import hashlib
import importlib.resources
import json
import logging
import os
import re
import tempfile
from collections.abc import Iterator, Sequence
from dataclasses import dataclass
from pathlib import Path
from types import ModuleType
from typing import Any

from sase.config.layers import DEPRECATED_TOP_LEVEL_KEYS, UNSUPPORTED_TOP_LEVEL_KEYS
from sase.core.paths import ensure_sase_directory
from sase.main.plugin_discovery import discover_plugin_resources, is_plugin_disabled


log = logging.getLogger(__name__)
PLUGIN_CONFIG_SCHEMA_FILENAME = "config.schema.json"
_ALLOWED_ROOT_KEYS = frozenset(
    {"$schema", "title", "description", "type", "properties", "definitions"}
)
_DRAFT_7_SCHEMA = "http://json-schema.org/draft-07/schema#"


@dataclass(frozen=True)
class PluginConfigSchemaDiagnostic:
    """An issue found while loading or composing one plugin schema."""

    plugin: str
    code: str
    message: str
    path: str | None = None


@dataclass(frozen=True)
class ComposedConfigSchema:
    """The core config schema with accepted plugin properties, if any."""

    schema: dict[str, Any]
    has_plugin_extensions: bool
    diagnostics: tuple[PluginConfigSchemaDiagnostic, ...]
    digest: str


def discover_plugin_config_schemas() -> tuple[
    list[tuple[str, Any]], tuple[PluginConfigSchemaDiagnostic, ...]
]:
    """Load optional ``config.schema.json`` resources from config plugins."""
    if is_plugin_disabled("CONFIG"):
        return [], ()

    schemas: list[tuple[str, Any]] = []
    diagnostics: list[PluginConfigSchemaDiagnostic] = []
    for module in discover_plugin_resources("sase_config"):
        plugin = _module_name(module)
        try:
            resource = importlib.resources.files(module).joinpath(
                PLUGIN_CONFIG_SCHEMA_FILENAME
            )
            if not resource.is_file():
                continue
            text = resource.read_text(encoding="utf-8")
            schemas.append((plugin, json.loads(text)))
        except FileNotFoundError:
            continue
        except Exception as exc:
            diagnostics.append(
                PluginConfigSchemaDiagnostic(
                    plugin=plugin,
                    code="plugin_config_schema_load_failed",
                    message=f"could not read {PLUGIN_CONFIG_SCHEMA_FILENAME}: {exc}",
                    path=PLUGIN_CONFIG_SCHEMA_FILENAME,
                )
            )
            log.debug("Could not load config schema for %s", plugin, exc_info=True)
    return schemas, tuple(diagnostics)


def compose_config_schema(
    base_schema: dict[str, Any],
    plugin_schemas: Sequence[tuple[str, Any]],
    initial_diagnostics: Sequence[PluginConfigSchemaDiagnostic] = (),
) -> ComposedConfigSchema:
    """Validate and merge plugin-owned top-level config properties."""
    diagnostics = list(initial_diagnostics)
    base_properties = base_schema.get("properties", {})
    base_definitions = base_schema.get("definitions", {})
    if not isinstance(base_properties, dict):
        base_properties = {}
    if not isinstance(base_definitions, dict):
        base_definitions = {}

    composed_properties: dict[str, Any] | None = None
    composed_definitions: dict[str, Any] | None = None
    claimed: set[str] = set()
    namespace_by_plugin: dict[str, str] = {}
    namespace_owner: dict[str, str] = {}

    for plugin, fragment in plugin_schemas:
        normalized = _validate_fragment(plugin, fragment, diagnostics)
        if normalized is None:
            continue
        properties, definitions = normalized
        namespace = namespace_by_plugin.get(plugin)
        if namespace is None:
            namespace = _allocate_namespace(
                plugin,
                namespace_owner,
                tuple(definitions),
                base_definitions,
                composed_definitions or {},
            )
            namespace_by_plugin[plugin] = namespace
        rewritten_definitions, rewritten_properties = _rewrite_fragment_refs(
            plugin, namespace, definitions, properties, diagnostics
        )
        if rewritten_definitions is None or rewritten_properties is None:
            continue

        accepted: dict[str, Any] = {}
        for key, property_schema in rewritten_properties.items():
            if key in base_properties:
                diagnostics.append(
                    _diagnostic(
                        plugin,
                        "plugin_config_schema_core_collision",
                        f"top-level key {key!r} is already defined by SASE",
                    )
                )
            elif key in UNSUPPORTED_TOP_LEVEL_KEYS or key in DEPRECATED_TOP_LEVEL_KEYS:
                diagnostics.append(
                    _diagnostic(
                        plugin,
                        "plugin_config_schema_reserved_collision",
                        f"top-level key {key!r} is reserved by SASE",
                    )
                )
            elif key in claimed:
                diagnostics.append(
                    _diagnostic(
                        plugin,
                        "plugin_config_schema_collision",
                        f"top-level key {key!r} was already claimed by an earlier plugin",
                    )
                )
            else:
                claimed.add(key)
                accepted[key] = property_schema

        if not accepted:
            continue
        if composed_properties is None:
            composed_properties = dict(base_properties)
            composed_definitions = dict(base_definitions)
        assert composed_definitions is not None
        composed_properties.update(accepted)
        composed_definitions.update(rewritten_definitions)

    has_extensions = composed_properties is not None
    if has_extensions:
        schema = dict(base_schema)
        schema["properties"] = composed_properties
        if composed_definitions:
            schema["definitions"] = composed_definitions
    else:
        schema = base_schema
    digest = hashlib.sha256(_canonical_json(schema).encode("utf-8")).hexdigest()[:16]
    return ComposedConfigSchema(
        schema=schema,
        has_plugin_extensions=has_extensions,
        diagnostics=tuple(diagnostics),
        digest=digest,
    )


def materialize_config_schema(composed: ComposedConfigSchema, base_path: Path) -> Path:
    """Write a composed schema for external tools, falling back to the core file."""
    if not composed.has_plugin_extensions:
        return base_path

    target_dir: Path | None = None
    temporary_path: Path | None = None
    try:
        target_dir = Path(ensure_sase_directory("plugins")) / "config_schema"
        target_dir.mkdir(parents=True, exist_ok=True)
        target_file = target_dir / f"sase.schema.{composed.digest}.json"
        if target_file.is_file():
            return target_file

        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            dir=target_dir,
            prefix=".sase.schema.",
            suffix=".tmp",
            delete=False,
        ) as temporary:
            temporary_path = Path(temporary.name)
            temporary.write(
                json.dumps(composed.schema, indent=2, sort_keys=True) + "\n"
            )
        os.replace(temporary_path, target_file)
        temporary_path = None
        _prune_materialized_schemas(target_dir, target_file)
        return target_file
    except OSError:
        log.debug("Could not materialize composed config schema", exc_info=True)
        return base_path
    finally:
        if temporary_path is not None:
            try:
                temporary_path.unlink(missing_ok=True)
            except OSError:
                log.debug(
                    "Could not remove temporary config schema file", exc_info=True
                )


def _module_name(module: ModuleType) -> str:
    name = getattr(module, "__name__", None)
    return name if isinstance(name, str) and name else str(module)


def _diagnostic(
    plugin: str,
    code: str,
    message: str,
    path: str | None = PLUGIN_CONFIG_SCHEMA_FILENAME,
) -> PluginConfigSchemaDiagnostic:
    return PluginConfigSchemaDiagnostic(plugin, code, message, path)


def _validate_fragment(
    plugin: str,
    fragment: Any,
    diagnostics: list[PluginConfigSchemaDiagnostic],
) -> tuple[dict[str, Any], dict[str, Any]] | None:
    if not isinstance(fragment, dict):
        diagnostics.append(
            _diagnostic(
                plugin, "plugin_config_schema_invalid", "schema root must be an object"
            )
        )
        return None
    if any(not isinstance(key, str) for key in fragment):
        diagnostics.append(
            _diagnostic(
                plugin,
                "plugin_config_schema_invalid",
                "schema root keywords must be strings",
            )
        )
        return None
    forbidden = sorted(set(fragment) - _ALLOWED_ROOT_KEYS)
    if forbidden:
        diagnostics.append(
            _diagnostic(
                plugin,
                "plugin_config_schema_invalid",
                f"unsupported root keyword(s): {', '.join(forbidden)}",
            )
        )
        return None
    if "type" in fragment and fragment["type"] != "object":
        diagnostics.append(
            _diagnostic(
                plugin, "plugin_config_schema_invalid", "root type must be 'object'"
            )
        )
        return None
    properties = fragment.get("properties")
    if not isinstance(properties, dict) or not properties:
        diagnostics.append(
            _diagnostic(
                plugin,
                "plugin_config_schema_invalid",
                "properties must be a non-empty object",
            )
        )
        return None
    if any(
        not isinstance(key, str) or not key or not isinstance(value, dict)
        for key, value in properties.items()
    ):
        diagnostics.append(
            _diagnostic(
                plugin,
                "plugin_config_schema_invalid",
                "each property must have a non-empty string name and object schema",
            )
        )
        return None
    definitions = fragment.get("definitions", {})
    if not isinstance(definitions, dict) or any(
        not isinstance(key, str) or not key or not isinstance(value, dict)
        for key, value in definitions.items()
    ):
        diagnostics.append(
            _diagnostic(
                plugin,
                "plugin_config_schema_invalid",
                "definitions must map non-empty string names to object schemas",
            )
        )
        return None

    if not _validate_refs(plugin, properties, definitions, diagnostics):
        return None

    standalone: dict[str, Any] = {
        "$schema": _DRAFT_7_SCHEMA,
        "type": "object",
        "properties": properties,
        "definitions": definitions,
    }
    for key in ("title", "description"):
        if key in fragment:
            standalone[key] = fragment[key]
    try:
        from jsonschema import Draft7Validator  # type: ignore[import-untyped]
        from jsonschema.exceptions import SchemaError  # type: ignore[import-untyped]

        Draft7Validator.check_schema(standalone)
    except Exception as exc:
        if isinstance(exc, SchemaError):
            reason = str(exc.message)
        else:
            reason = str(exc)
        diagnostics.append(
            _diagnostic(
                plugin,
                "plugin_config_schema_invalid",
                f"invalid Draft-07 schema: {reason}",
            )
        )
        return None
    return properties, definitions


def _validate_refs(
    plugin: str,
    properties: dict[str, Any],
    definitions: dict[str, Any],
    diagnostics: list[PluginConfigSchemaDiagnostic],
) -> bool:
    valid = True
    for ref in _refs_in((properties, definitions)):
        target = _definition_ref_target(ref)
        if target is None or target not in definitions:
            diagnostics.append(
                _diagnostic(
                    plugin,
                    "plugin_config_schema_invalid_ref",
                    f"$ref {ref!r} must point to a definition declared in this plugin schema",
                )
            )
            valid = False
    return valid


def _refs_in(value: Any) -> Iterator[Any]:
    if isinstance(value, dict):
        if "$ref" in value:
            yield value["$ref"]
        for child in value.values():
            yield from _refs_in(child)
    elif isinstance(value, list):
        for child in value:
            yield from _refs_in(child)


def _definition_ref_target(ref: Any) -> str | None:
    if not isinstance(ref, str) or not ref.startswith("#/definitions/"):
        return None
    segment = ref[len("#/definitions/") :]
    if not segment or "/" in segment:
        return None
    decoded = re.sub(
        r"~[01]", lambda match: "~" if match.group(0) == "~0" else "/", segment
    )
    if re.search(r"~(?![01])", segment):
        return None
    return decoded


def _pointer_escape(value: str) -> str:
    return value.replace("~", "~0").replace("/", "~1")


def _sanitize_plugin_name(plugin: str) -> str:
    sanitized = re.sub(r"[^A-Za-z0-9_-]+", "_", plugin).strip("_")
    return sanitized or "plugin"


def _allocate_namespace(
    plugin: str,
    owners: dict[str, str],
    definition_names: tuple[str, ...],
    base_definitions: dict[str, Any],
    composed_definitions: dict[str, Any],
) -> str:
    base = _sanitize_plugin_name(plugin)
    candidate = base
    suffix = 2
    while True:
        owned_by_other = candidate in owners and owners[candidate] != plugin
        collides_with_definition = any(
            f"plugin__{candidate}__{name}" in base_definitions
            or f"plugin__{candidate}__{name}" in composed_definitions
            for name in definition_names
        )
        if not owned_by_other and not collides_with_definition:
            break
        candidate = f"{base}_{suffix}"
        suffix += 1
    owners[candidate] = plugin
    return candidate


def _rewrite_fragment_refs(
    plugin: str,
    namespace: str,
    definitions: dict[str, Any],
    properties: dict[str, Any],
    diagnostics: list[PluginConfigSchemaDiagnostic],
) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
    namespaced = {name: f"plugin__{namespace}__{name}" for name in definitions}
    if len(set(namespaced.values())) != len(namespaced):
        diagnostics.append(
            _diagnostic(
                plugin,
                "plugin_config_schema_invalid",
                "definition names collide after namespacing",
            )
        )
        return None, None

    def rewrite(value: Any) -> Any:
        if isinstance(value, dict):
            rewritten: dict[str, Any] = {}
            for key, child in value.items():
                if key == "$ref":
                    target = _definition_ref_target(child)
                    if target is None or target not in namespaced:
                        raise ValueError(
                            f"cannot rewrite invalid definition reference {child!r}"
                        )
                    rewritten[key] = (
                        f"#/definitions/{_pointer_escape(namespaced[target])}"
                    )
                else:
                    rewritten[key] = rewrite(child)
            return rewritten
        if isinstance(value, list):
            return [rewrite(child) for child in value]
        return value

    try:
        return (
            {namespaced[name]: rewrite(value) for name, value in definitions.items()},
            rewrite(properties),
        )
    except ValueError as exc:
        diagnostics.append(
            _diagnostic(plugin, "plugin_config_schema_invalid_ref", str(exc))
        )
        return None, None


def _canonical_json(value: dict[str, Any]) -> str:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def _prune_materialized_schemas(target_dir: Path, current: Path) -> None:
    try:
        candidates = [
            path
            for path in target_dir.glob("sase.schema.*.json")
            if path.is_file() and path != current
        ]
        candidates.sort(key=lambda path: path.stat().st_mtime_ns, reverse=True)
        for stale in candidates[3:]:
            try:
                stale.unlink()
            except OSError:
                log.debug("Could not prune old config schema %s", stale, exc_info=True)
    except OSError:
        log.debug("Could not inspect old config schemas", exc_info=True)
