"""Plugin-owned config schema discovery, composition, and consumption."""

from __future__ import annotations

import json
import os
import types
from pathlib import Path
from typing import Any

import pytest
from jsonschema import Draft7Validator

from sase.config import _cache
from sase.config import core as config_core
from sase.config.edit import ConfigEditOp, plan_config_edit
from sase.config.inventory import (
    build_config_inventory,
    config_field_model,
    config_schema_path,
    effective_config_schema_path,
    load_composed_config_schema,
    load_config_schema,
    reset_config_schema_cache,
)
from sase.config.plugin_schema import (
    ComposedConfigSchema,
    PluginConfigSchemaDiagnostic,
    compose_config_schema,
    materialize_config_schema,
)


def _base_schema() -> dict[str, Any]:
    return {
        "$schema": "http://json-schema.org/draft-07/schema#",
        "type": "object",
        "additionalProperties": False,
        "properties": {"timezone": {"type": "string"}},
        "definitions": {"core_item": {"type": "integer"}},
    }


def _plugin_schema() -> dict[str, Any]:
    return {
        "type": "object",
        "properties": {
            "plugin_extra": {
                "type": "object",
                "additionalProperties": False,
                "properties": {
                    "count": {"type": "integer", "minimum": 1, "default": 2},
                    "items": {"type": "array", "items": {"type": "string"}},
                    "routes": {
                        "type": "object",
                        "propertyNames": {"minLength": 1},
                        "additionalProperties": {"type": "string"},
                    },
                    "nested": {
                        "type": "object",
                        "additionalProperties": False,
                        "properties": {"name": {"type": "string"}},
                    },
                },
            }
        },
    }


def test_schema_less_plugins_are_not_inferred_and_disabled_plugins_are_not_loaded(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from sase.config import plugin_schema

    module = types.ModuleType("schema_less_plugin")

    class MissingResource:
        def joinpath(self, _name: str) -> MissingResource:
            return self

        def is_file(self) -> bool:
            return False

    monkeypatch.setattr(plugin_schema, "is_plugin_disabled", lambda _group: False)
    monkeypatch.setattr(
        plugin_schema, "discover_plugin_resources", lambda _group: [module]
    )
    monkeypatch.setattr(
        plugin_schema.importlib.resources, "files", lambda _module: MissingResource()
    )
    schemas, diagnostics = plugin_schema.discover_plugin_config_schemas()
    composed = compose_config_schema(_base_schema(), schemas, diagnostics)
    assert schemas == []
    assert diagnostics == ()
    assert composed.has_plugin_extensions is False
    assert composed.schema is not None
    assert "plugin_extra" not in composed.schema["properties"]

    def unexpected_discovery(_group: str) -> list[types.ModuleType]:
        raise AssertionError("disabled config plugins must not be discovered")

    monkeypatch.setattr(plugin_schema, "is_plugin_disabled", lambda _group: True)
    monkeypatch.setattr(
        plugin_schema, "discover_plugin_resources", unexpected_discovery
    )
    assert plugin_schema.discover_plugin_config_schemas() == ([], ())


def test_plugin_config_disable_returns_the_bundled_schema(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("SASE_DISABLE_PLUGIN_CONFIG", "1")
    monkeypatch.setenv("SASE_DISABLE_PLUGINS", "")
    reset_config_schema_cache()
    bundled = json.loads(config_schema_path().read_text(encoding="utf-8"))
    schema = load_config_schema()
    assert schema == bundled
    assert load_config_schema() is schema
    reset_config_schema_cache()


def test_malformed_plugin_schema_resource_is_reported_and_skipped(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from sase.config import plugin_schema

    module = types.ModuleType("broken_json_plugin")

    class MalformedResource:
        def joinpath(self, _name: str) -> MalformedResource:
            return self

        def is_file(self) -> bool:
            return True

        def read_text(self, *, encoding: str) -> str:
            assert encoding == "utf-8"
            return "{ invalid json"

    monkeypatch.setattr(plugin_schema, "is_plugin_disabled", lambda _group: False)
    monkeypatch.setattr(
        plugin_schema, "discover_plugin_resources", lambda _group: [module]
    )
    monkeypatch.setattr(
        plugin_schema.importlib.resources,
        "files",
        lambda _module: MalformedResource(),
    )
    schemas, diagnostics = plugin_schema.discover_plugin_config_schemas()
    assert schemas == []
    assert len(diagnostics) == 1
    assert diagnostics[0].plugin == "broken_json_plugin"
    assert diagnostics[0].code == "plugin_config_schema_load_failed"


def test_plugin_schema_composition_is_immutable_and_draft_7_valid() -> None:
    base = _base_schema()
    original = json.loads(json.dumps(base))
    composed = compose_config_schema(base, [("plugin.alpha", _plugin_schema())])

    assert composed.has_plugin_extensions is True
    assert base == original
    assert (
        composed.schema["properties"]["plugin_extra"]
        == _plugin_schema()["properties"]["plugin_extra"]
    )
    Draft7Validator.check_schema(composed.schema)
    Draft7Validator(composed.schema).validate(
        {
            "timezone": "America/New_York",
            "plugin_extra": {
                "count": 3,
                "items": ["one"],
                "routes": {"stem": "project"},
                "nested": {"name": "value"},
            },
        }
    )


def test_plugin_schema_collisions_are_rejected_deterministically() -> None:
    fragment = {
        "properties": {
            "timezone": {"type": "string"},
            "machine_name": {"type": "string"},
            "workflows": {"type": "array"},
            "shared_key": {"type": "string"},
        }
    }
    other = {"properties": {"shared_key": {"type": "integer"}}}
    composed = compose_config_schema(
        _base_schema(), [("first", fragment), ("second", other)]
    )

    codes = [diagnostic.code for diagnostic in composed.diagnostics]
    assert "plugin_config_schema_core_collision" in codes
    assert codes.count("plugin_config_schema_reserved_collision") == 2
    assert "plugin_config_schema_collision" in codes
    assert composed.schema["properties"]["shared_key"] == {"type": "string"}


def test_plugin_definition_refs_are_namespaced_and_invalid_refs_are_rejected() -> None:
    fragment = {
        "definitions": {"payload": {"type": "string"}},
        "properties": {
            "alpha_value": {"$ref": "#/definitions/payload"},
        },
    }
    second = {
        "definitions": {"payload": {"type": "integer"}},
        "properties": {"beta_value": {"$ref": "#/definitions/payload"}},
    }
    composed = compose_config_schema(
        _base_schema(), [("same.plugin", fragment), ("same/plugin", second)]
    )
    assert composed.schema["properties"]["alpha_value"]["$ref"] == (
        "#/definitions/plugin__same_plugin__payload"
    )
    assert composed.schema["properties"]["beta_value"]["$ref"] == (
        "#/definitions/plugin__same_plugin_2__payload"
    )
    Draft7Validator(composed.schema).validate({"alpha_value": "ok", "beta_value": 4})

    invalid = compose_config_schema(
        _base_schema(),
        [
            (
                "external",
                {"properties": {"bad_ref": {"$ref": "https://example.com/schema"}}},
            ),
            (
                "dangling",
                {"properties": {"bad_ref": {"$ref": "#/definitions/missing"}}},
            ),
            (
                "core_pointer",
                {"properties": {"bad_ref": {"$ref": "#/properties/timezone"}}},
            ),
        ],
    )
    assert [diagnostic.code for diagnostic in invalid.diagnostics] == [
        "plugin_config_schema_invalid_ref",
        "plugin_config_schema_invalid_ref",
        "plugin_config_schema_invalid_ref",
    ]
    assert invalid.has_plugin_extensions is False


@pytest.mark.parametrize(
    ("plugin", "fragment", "expected_code"),
    [
        (
            "root_keyword",
            {"required": ["bad"], "properties": {"bad": {}}},
            "plugin_config_schema_invalid",
        ),
        (
            "additional_properties",
            {"additionalProperties": True, "properties": {"bad": {}}},
            "plugin_config_schema_invalid",
        ),
        (
            "invalid_type",
            {"properties": {"bad": {"type": "not-a-type"}}},
            "plugin_config_schema_invalid",
        ),
    ],
)
def test_invalid_plugin_schema_emits_a_diagnostic_without_extending_core(
    plugin: str, fragment: Any, expected_code: str
) -> None:
    composed = compose_config_schema(_base_schema(), [(plugin, fragment)])
    assert composed.has_plugin_extensions is False
    assert composed.schema is not None
    assert [diagnostic.code for diagnostic in composed.diagnostics] == [expected_code]


def test_composed_schema_cache_and_inventory_diagnostics(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from sase.config import plugin_schema

    initial = PluginConfigSchemaDiagnostic(
        plugin="broken_plugin",
        code="plugin_config_schema_load_failed",
        message="could not parse config.schema.json",
        path="config.schema.json",
    )

    def discovery() -> tuple[
        list[tuple[str, Any]], tuple[PluginConfigSchemaDiagnostic, ...]
    ]:
        return [("working_plugin", _plugin_schema())], (initial,)

    monkeypatch.setattr(plugin_schema, "discover_plugin_config_schemas", discovery)
    reset_config_schema_cache()
    first = load_composed_config_schema()
    assert load_composed_config_schema() is first
    assert load_config_schema() is first.schema

    inventory = build_config_inventory()
    assert any(
        item.code == initial.code
        and item.severity == "warning"
        and item.layer == "plugin:broken_plugin"
        for item in inventory.diagnostics
    )
    explicit = build_config_inventory(schema=first.schema)
    assert not any(item.code == initial.code for item in explicit.diagnostics)

    monkeypatch.setattr(
        plugin_schema,
        "discover_plugin_config_schemas",
        lambda: (
            [("working_plugin", {"properties": {"new_key": {"type": "boolean"}}})],
            (),
        ),
    )
    _cache.clear_config_cache()
    second = load_composed_config_schema()
    assert second is not first
    assert "new_key" in second.schema["properties"]
    reset_config_schema_cache()


def test_rust_config_surfaces_accept_valid_plugin_config_and_reject_bad_edits(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from sase.config import plugin_schema

    config_dir = tmp_path / "config"
    config_dir.mkdir()
    (config_dir / "sase.yml").write_text(
        """timezone: America/New_York
plugin_extra:
  count: 3
  items: [one]
  routes: {stem: project}
  nested: {name: user}
""",
        encoding="utf-8",
    )
    (config_dir / "sase_test.yml").write_text(
        "plugin_extra:\n  nested: {name: overlay}\n", encoding="utf-8"
    )
    monkeypatch.setattr(config_core, "CONFIG_DIR", config_dir)
    monkeypatch.setattr(
        plugin_schema,
        "discover_plugin_config_schemas",
        lambda: ([("working_plugin", _plugin_schema())], ()),
    )
    _cache.clear_config_cache()

    inventory = build_config_inventory()
    errors = [item for item in inventory.diagnostics if item.severity == "error"]
    assert errors == []
    assert inventory.schema is load_config_schema()
    fields = {item.path: item for item in config_field_model().fields}
    assert fields["plugin_extra.count"].kind == "scalar"
    assert fields["plugin_extra.items"].kind == "array"
    assert fields["plugin_extra.routes"].kind == "map"
    assert fields["plugin_extra.nested"].kind == "object"

    core_edit = plan_config_edit(
        inventory,
        "llm_provider.model_aliases.builtin.medium",
        "user",
        ConfigEditOp.set_value("contract-model"),
        use_chezmoi=False,
    )
    plugin_edit = plan_config_edit(
        inventory,
        "plugin_extra.count",
        "user",
        ConfigEditOp.set_value(4),
        use_chezmoi=False,
    )
    assert core_edit.is_valid
    assert plugin_edit.is_valid

    for field_path, value in (
        ("plugin_extra.count", "wrong type"),
        ("plugin_extra.count", 0),
        ("plugin_extra.nested.unknown", "x"),
    ):
        invalid = plan_config_edit(
            inventory,
            field_path,
            "user",
            ConfigEditOp.set_value(value),
            use_chezmoi=False,
        )
        assert invalid.is_valid is False

    reset_config_schema_cache()


def test_materialized_schema_is_cached_versioned_pruned_and_falls_back(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from sase.config import plugin_schema

    plugin_home = tmp_path / "sase-home" / "plugins"
    monkeypatch.setattr(
        plugin_schema, "ensure_sase_directory", lambda _name: str(plugin_home)
    )
    base_path = tmp_path / "core.schema.json"
    base_path.write_text("{}", encoding="utf-8")
    composed = compose_config_schema(_base_schema(), [("plugin", _plugin_schema())])
    materialized = materialize_config_schema(composed, base_path)
    assert (
        materialized
        == plugin_home / "config_schema" / f"sase.schema.{composed.digest}.json"
    )
    Draft7Validator.check_schema(json.loads(materialized.read_text(encoding="utf-8")))
    before = materialized.stat().st_mtime_ns
    assert materialize_config_schema(composed, base_path) == materialized
    assert materialized.stat().st_mtime_ns == before

    schema_dir = materialized.parent
    for index in range(5):
        stale = schema_dir / f"sase.schema.old{index}.json"
        stale.write_text("{}", encoding="utf-8")
        os.utime(stale, ns=(index + 1, index + 1))
    changed_fragment = _plugin_schema()
    changed_fragment["properties"]["plugin_extra"]["properties"]["count"]["minimum"] = 2
    changed = compose_config_schema(_base_schema(), [("plugin", changed_fragment)])
    changed_path = materialize_config_schema(changed, base_path)
    assert changed_path != materialized
    assert changed_path.is_file()
    assert len(list(schema_dir.glob("sase.schema.*.json"))) <= 4

    monkeypatch.setattr(
        plugin_schema,
        "ensure_sase_directory",
        lambda _name: (_ for _ in ()).throw(OSError("read-only")),
    )
    assert materialize_config_schema(changed, base_path) == base_path

    core_only = compose_config_schema(_base_schema(), [])
    assert materialize_config_schema(core_only, base_path) == base_path


def test_effective_schema_path_stays_bundled_without_plugin_extensions(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from sase.config import plugin_schema

    monkeypatch.setattr(
        plugin_schema, "discover_plugin_config_schemas", lambda: ([], ())
    )
    reset_config_schema_cache()
    assert effective_config_schema_path() == config_schema_path()
    reset_config_schema_cache()


def test_doctor_reports_plugin_schema_diagnostics_as_warnings(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from sase.doctor import checks_config_layers

    diagnostic = PluginConfigSchemaDiagnostic(
        plugin="broken_plugin",
        code="plugin_config_schema_invalid",
        message="unsupported root keyword: required",
        path="config.schema.json",
    )
    monkeypatch.setattr(checks_config_layers, "load_config_layers", lambda: [])
    monkeypatch.setattr(
        checks_config_layers,
        "load_composed_config_schema",
        lambda: ComposedConfigSchema(_base_schema(), False, (diagnostic,), "0" * 16),
    )
    check = checks_config_layers.check_config_layers()
    assert check.status == "WARN"
    assert check.data["problem_count"] == 1
    assert check.data["problems"] == (
        "plugin:broken_plugin (config.schema.json): unsupported root keyword: required",
    )
    assert check.details == (
        "plugin:broken_plugin (config.schema.json): unsupported root keyword: required",
    )
