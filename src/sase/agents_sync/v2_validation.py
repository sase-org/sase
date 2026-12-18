"""Shared limits and strict validation helpers for v2 sidecar payloads."""

from __future__ import annotations

from collections.abc import Mapping
import json
from pathlib import Path, PurePosixPath
import re
from typing import Any

from sase.agents_sync.io import AgentsSyncFormatError
from sase.agents_sync.v2_models import V2ProjectIdentity, V2_SCHEMA_VERSION
from sase.core.output_variable_values import (
    MAX_OUTPUT_VARIABLE_DEPTH,
    MAX_OUTPUT_VARIABLE_ENCODED_BYTES,
    MAX_OUTPUT_VARIABLE_NODES,
    MAX_OUTPUT_VARIABLES,
    MAX_OUTPUT_VARIABLE_VALUE_BYTES,
    normalize_var_value,
)
from sase.core.agent_identity_facade import AgentOwnerIdentity, validate_agent_owner
from sase.plan_chain import (
    AGENT_SESSION_KEY,
    AGENT_SESSION_ROLE_KEY,
    LEGACY_AGENT_FAMILY_KEY,
    LEGACY_AGENT_FAMILY_ROLE_KEY,
)

MAX_JSON_BYTES = 4 * 1024 * 1024
MAX_SNAPSHOT_READ_BYTES = 16 * 1024 * 1024
MAX_TEXT_BYTES = 16 * 1024 * 1024
MAX_RUNS = 4_096
MAX_CONTAINERS = 2_048
MAX_RELATIONSHIPS = 16_384
MAX_FILES = 32_768
MAX_PAYLOAD_BYTES = 128 * 1024 * 1024

# Dedicated, larger read caps for owner manifests and legacy hood snapshots:
# - Slim owner-manifest entries (no `files` list) run ~100 bytes each, so 16384
#   hoods is roughly 2 MB, while keeping ~4.19 MB fat manifests readable until
#   re-written slim.
# - MAX_SNAPSHOT_READ_BYTES keeps legacy >4 MiB monolithic hood snapshots
#   readable for split/repair while all new snapshot writes and ordinary JSON
#   remain capped at MAX_JSON_BYTES (4 MiB) and structural limits stay intact.
MAX_MANIFEST_JSON_BYTES = 16 * 1024 * 1024
MAX_MANIFEST_HOODS = 16_384

_DIGEST_RE = re.compile(r"^[0-9a-f]{64}$")
_RUN_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")
_OUTPUT_VARIABLE_KEY_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
_VALID_COMPONENT_CACHE_LIMIT = 4096
_VALID_COMPONENT_CACHE: dict[str, None] = {}

V2_METADATA_FIELDS = frozenset(
    {
        "agent_clan",
        "agent_clan_generation",
        AGENT_SESSION_KEY,
        AGENT_SESSION_ROLE_KEY,
        # legacy agent-family spelling: pre-rename manifests still validate.
        LEGACY_AGENT_FAMILY_KEY,
        LEGACY_AGENT_FAMILY_ROLE_KEY,
        "approve",
        "bead_id",
        "patch_name",
        "changespec_name",
        "cl_name",
        "clan_summary",
        "clan_tribe",
        "created_epic_ids",
        "epic_bead_id",
        "hidden",
        "llm_provider",
        "model",
        "output_variables",
        "phase_bead_id",
        "plan",
        "reasoning_effort",
        "role_suffix",
        "tribe",
        "vcs_provider",
        "wait_for_beads",
        "workflow_name",
    }
)


def validate_component(value: object, *, label: str) -> str:
    if not isinstance(value, str) or not value:
        raise AgentsSyncFormatError(f"{label} must be a non-empty string")
    if type(value) is str and value in _VALID_COMPONENT_CACHE:
        return value
    if value in {".", ".."} or value.startswith("."):
        raise AgentsSyncFormatError(f"unsafe {label}: {value!r}")
    if len(value.encode("utf-8")) > 255:
        raise AgentsSyncFormatError(f"{label} is too long")
    if "\x00" in value or "/" in value or "\\" in value:
        raise AgentsSyncFormatError(f"unsafe {label}: {value!r}")
    if Path(value).name != value:
        raise AgentsSyncFormatError(f"unsafe {label}: {value!r}")
    if type(value) is str:
        if (
            value not in _VALID_COMPONENT_CACHE
            and len(_VALID_COMPONENT_CACHE) >= _VALID_COMPONENT_CACHE_LIMIT
        ):
            _clear_valid_component_cache()
        _VALID_COMPONENT_CACHE[value] = None
    return value


def _clear_valid_component_cache() -> None:
    """Clear cached successful path-component validations."""
    _VALID_COMPONENT_CACHE.clear()


def validate_relative_path(value: object) -> str:
    if not isinstance(value, str) or not value:
        raise AgentsSyncFormatError("publication path must be a non-empty string")
    if "\\" in value or "\x00" in value or "//" in value:
        raise AgentsSyncFormatError(f"unsafe publication path: {value!r}")
    path = PurePosixPath(value)
    if path.is_absolute() or any(part in {"", ".", ".."} for part in path.parts):
        raise AgentsSyncFormatError(f"unsafe publication path: {value!r}")
    for part in path.parts:
        if part != ".gitkeep":
            validate_component(part, label="publication path component")
    return value


def is_valid_output_variable_key(value: object) -> bool:
    """Return whether a value is a portable output-variable key."""

    return (
        isinstance(value, str) and _OUTPUT_VARIABLE_KEY_RE.fullmatch(value) is not None
    )


def validate_output_variables(metadata: Mapping[str, Any], *, label: str) -> None:
    """Validate the strict output-variable shape in portable metadata."""

    if "output_variables" not in metadata:
        return
    raw = metadata["output_variables"]
    if not isinstance(raw, dict):
        raise AgentsSyncFormatError(f"{label} output_variables must be a JSON object")
    if len(raw) > MAX_OUTPUT_VARIABLES:
        raise AgentsSyncFormatError(
            f"{label} output_variables exceeds the {MAX_OUTPUT_VARIABLES} entry limit"
        )
    for key, value in raw.items():
        if not is_valid_output_variable_key(key):
            raise AgentsSyncFormatError(
                f"{label} output_variables has an invalid key: {key!r}"
            )
        try:
            normalize_var_value(key, value)
        except (TypeError, ValueError) as exc:
            raise AgentsSyncFormatError(
                f"{label} output_variables value for {key!r} is invalid: {exc}"
            ) from exc


def read_json(path: Path, label: str, *, max_bytes: int = MAX_JSON_BYTES) -> object:
    try:
        size = path.stat().st_size
        if size > max_bytes:
            raise AgentsSyncFormatError(f"{label} exceeds the byte limit")
        return json.loads(path.read_text(encoding="utf-8"))
    except AgentsSyncFormatError:
        raise
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise AgentsSyncFormatError(f"could not read {label} at {path}: {exc}") from exc


def json_from_bytes(
    payload: bytes, label: str, *, max_bytes: int = MAX_JSON_BYTES
) -> object:
    if len(payload) > max_bytes:
        raise AgentsSyncFormatError(f"{label} exceeds the byte limit")
    try:
        return json.loads(payload.decode("utf-8"))
    except (json.JSONDecodeError, UnicodeDecodeError) as exc:
        raise AgentsSyncFormatError(f"could not decode {label}: {exc}") from exc


def decode_owner_identity(value: object, label: str) -> AgentOwnerIdentity:
    row = exact_object(value, label, {"username", "machine_name"})
    owner = AgentOwnerIdentity(
        validate_component(row["username"], label="username"),
        validate_component(row["machine_name"], label="machine"),
    )
    try:
        validate_agent_owner(owner)
    except (ValueError, RuntimeError) as exc:
        raise AgentsSyncFormatError(f"invalid {label}: {exc}") from exc
    return owner


def decode_project_identity(value: object) -> V2ProjectIdentity:
    row = exact_object(value, "project identity", {"key", "name"})
    key = validate_component(row["key"], label="project key")
    name = row["name"]
    if not isinstance(name, str) or not name or "\x00" in name:
        raise AgentsSyncFormatError("project name must be a non-empty string")
    return V2ProjectIdentity(key, name)


def validate_schema(data: Mapping[str, Any], label: str) -> None:
    if data.get("schema_version") != V2_SCHEMA_VERSION:
        raise AgentsSyncFormatError(
            f"unsupported {label} schema_version "
            f"{data.get('schema_version')!r}; expected {V2_SCHEMA_VERSION}"
        )


def exact_object(value: object, label: str, keys: set[str]) -> dict[str, Any]:
    row = json_object(value, label)
    if set(row) != keys:
        raise AgentsSyncFormatError(f"{label} has an invalid shape")
    return row


def compatible_object(value: object, label: str, keys: set[str]) -> dict[str, Any]:
    """Require known keys while ignoring unknown forward-compatible keys."""

    row = json_object(value, label)
    missing = keys - set(row)
    if missing:
        raise AgentsSyncFormatError(
            f"{label} is missing required keys: {', '.join(sorted(missing))}"
        )
    return {key: row[key] for key in keys}


def json_object(value: object, label: str) -> dict[str, Any]:
    if not isinstance(value, dict) or not all(isinstance(key, str) for key in value):
        raise AgentsSyncFormatError(f"{label} must be a JSON object")
    return value


def json_list(value: object, label: str, maximum: int) -> list[Any]:
    if not isinstance(value, list):
        raise AgentsSyncFormatError(f"{label} must be a list")
    if len(value) > maximum:
        raise AgentsSyncFormatError(f"{label} exceeds the count limit")
    return value


def string_list(value: object, label: str, maximum: int) -> tuple[str, ...]:
    rows = json_list(value, label, maximum)
    if not all(isinstance(item, str) and item for item in rows):
        raise AgentsSyncFormatError(f"{label} must contain non-empty strings")
    return tuple(rows)


def validate_run_id(value: object, label: str) -> str:
    if not isinstance(value, str) or _RUN_ID_RE.fullmatch(value) is None:
        raise AgentsSyncFormatError(f"{label} is invalid")
    return value


def validate_digest(value: object, label: str) -> str:
    if not isinstance(value, str) or _DIGEST_RE.fullmatch(value) is None:
        raise AgentsSyncFormatError(f"{label} is invalid")
    return value


def nonnegative_int(value: object, label: str) -> int:
    if type(value) is not int or value < 0:
        raise AgentsSyncFormatError(f"{label} must be a non-negative integer")
    return value


def optional_string(value: object, label: str) -> str | None:
    if value is None:
        return None
    if not isinstance(value, str) or not value or "\x00" in value:
        raise AgentsSyncFormatError(f"{label} must be null or a non-empty string")
    return value


def validate_json_value(value: object, label: str) -> None:
    try:
        json.dumps(value, allow_nan=False)
    except (TypeError, ValueError) as exc:
        raise AgentsSyncFormatError(f"{label} contains a non-JSON value") from exc
