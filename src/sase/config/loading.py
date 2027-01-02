"""Low-level config source loading and merge mechanics.

Runtime cache ownership and the stable public facade remain in
``sase.config.core``.  This module contains the file/resource IO and the
deterministic merge operation used by that facade.
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Iterable
from pathlib import Path
from typing import Any, Literal

from sase._yaml_safe import yaml_safe_load_cached_text
from sase.core.rust import require_rust_binding
from sase.config.identity import AgentOwnerConfigSnapshot
from sase.config.inherited import INHERITED_LAYER_NAME, load_inherited_config
from sase.config.layers import (
    MACHINE_ONLY_TOP_LEVEL_KEYS,
    normalize_projects,
    project_only_keys_in,
    without_project_only_keys,
    without_retired_sdd_selectors,
)


log = logging.getLogger(__name__)


def _layer_input(
    *,
    name: str,
    kind: str,
    path: Path | None,
    value: dict[str, Any],
    list_strategy: Literal["concatenate", "replace"],
    exists: bool = True,
) -> dict[str, Any]:
    """Serialize one merge contribution for Rust config-domain requests."""
    return {
        "name": name,
        "kind": kind,
        "path": str(path) if path is not None else None,
        "value": without_retired_sdd_selectors(value),
        "list_strategy": list_strategy,
        "writable": path is not None and kind != INHERITED_LAYER_NAME,
        "exists": exists,
        "error": None,
    }


def _with_linked_repo_origin(
    data: dict[str, Any],
    *,
    origin_key: str | None,
    origin: str,
) -> dict[str, Any]:
    """Tag linked-repo declarations with the layer class that contributed them."""
    if origin_key is None:
        return data

    result = dict(data)
    for key in ("linked_repos", "sibling_repos"):
        entries = result.get(key)
        if isinstance(entries, list):
            result[key] = [
                {**entry, origin_key: origin} if isinstance(entry, dict) else entry
                for entry in entries
            ]

    repos = result.get("repos")
    if isinstance(repos, dict):
        linked = repos.get("linked")
        if isinstance(linked, list):
            result_repos = dict(repos)
            result_repos["linked"] = [
                {**entry, origin_key: origin} if isinstance(entry, dict) else entry
                for entry in linked
            ]
            result["repos"] = result_repos
    return result


def _with_rust_normalized_axe(
    result: dict[str, Any], layer_inputs: list[dict[str, Any]]
) -> dict[str, Any]:
    """Replace the merged AXE subtree with Rust-normalized AXE semantics."""
    if not any(
        isinstance(layer.get("value"), dict) and "axe" in layer["value"]
        for layer in layer_inputs
    ):
        return result
    binding = require_rust_binding("axe_config_compose")
    payload = binding(
        {
            "layers": layer_inputs,
            "require_descriptions": False,
            "require_description_shape": False,
            # Retired switch, accepted and ignored: the effective config
            # below is always the internal merge; only the public
            # projection (unused here) is affected.
            "routine_job_contract": True,
        }
    )
    effective = payload.get("effective_config")
    axe = effective.get("axe") if isinstance(effective, dict) else None
    if not isinstance(axe, dict):
        return result
    normalized = dict(result)
    normalized["axe"] = axe
    return normalized


def _deep_merge(
    base: dict[str, Any],
    override: dict[str, Any],
    *,
    list_strategy: Literal["concatenate", "replace"] = "concatenate",
) -> dict[str, Any]:
    """Recursively merge *override* into *base* without mutating either.

    Nested mappings merge recursively.  Lists concatenate by default or replace
    when ``list_strategy="replace"``; override scalars replace base values.
    """
    result: dict[str, Any] = dict(base)
    for key, override_val in override.items():
        if key not in result:
            result[key] = override_val
            continue

        base_val = result[key]
        if isinstance(base_val, dict) and isinstance(override_val, dict):
            result[key] = _deep_merge(
                base_val, override_val, list_strategy=list_strategy
            )
        elif isinstance(base_val, list) and isinstance(override_val, list):
            if list_strategy == "replace":
                log.debug(
                    "Merging key %r: list replace (base=%d items → override=%d items)",
                    key,
                    len(base_val),
                    len(override_val),
                )
                result[key] = override_val
            else:
                log.debug(
                    "Merging key %r: list concatenate "
                    "(base=%d items, override=%d items → %d items)",
                    key,
                    len(base_val),
                    len(override_val),
                    len(base_val) + len(override_val),
                )
                result[key] = base_val + override_val
        else:
            result[key] = override_val
    return result


def load_default_config(
    resource_files: Callable[[Any], Any],
) -> dict[str, Any]:
    """Load the bundled ``default_config.yml``, returning empty on error."""
    try:
        ref = resource_files("sase").joinpath("default_config.yml")
        data = yaml_safe_load_cached_text(ref.read_text(encoding="utf-8"))
        if isinstance(data, dict):
            return data
    except Exception:
        log.debug("Failed to load default_config.yml", exc_info=True)
    return {}


def load_yaml_file(path: Path) -> dict[str, Any] | None:
    """Load a YAML mapping, returning ``None`` on missing or invalid input."""
    try:
        data = yaml_safe_load_cached_text(path.read_text(encoding="utf-8"))
        if isinstance(data, dict):
            return data
    except Exception:
        log.debug("Failed to load YAML file: %s", path, exc_info=True)
    return None


def get_overlay_paths(config_dir: Path) -> list[Path]:
    """Return sorted overlay paths matching ``sase_*.yml``."""
    if not config_dir.is_dir():
        return []
    return sorted(config_dir.glob("sase_*.yml"))


def load_plugin_configs(
    resource_files: Callable[[Any], Any],
) -> list[dict[str, Any]]:
    """Load default config mappings from enabled config plugins."""
    from sase.main.plugin_discovery import discover_plugin_resources, is_plugin_disabled

    if is_plugin_disabled("CONFIG"):
        return []

    configs: list[dict[str, Any]] = []
    for module in discover_plugin_resources("sase_config"):
        try:
            ref = resource_files(module).joinpath("default_config.yml")
            data = yaml_safe_load_cached_text(ref.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                configs.append(data)
        except Exception:
            log.debug(
                "Failed to load plugin config from %s",
                getattr(module, "__name__", module),
                exc_info=True,
            )
    return configs


def _without_project_only_keys(
    data: dict[str, Any],
    *,
    source: str,
) -> dict[str, Any]:
    """Remove project-only keys from a non-project merge contribution."""
    present = project_only_keys_in(data)
    if not present:
        return data
    log.warning(
        "Ignoring project-only key(s) %s from non-project config source %s; "
        "each applies to a single repo, so set it in that repo's own "
        "sase/sase.yml instead of a builtin, plugin, user, or machine layer",
        ", ".join(present),
        source,
    )
    return without_project_only_keys(data)


def _without_owner_identity(
    data: dict[str, Any],
    *,
    source: str,
) -> dict[str, Any]:
    """Remove identity keys from a non-authoritative merge contribution."""
    if "id" not in data and "machine_name" not in data:
        return data
    ignored = [key for key in ("id", "machine_name") if key in data]
    log.warning(
        "Ignoring owner identity key(s) %s from non-authoritative config source %s; "
        "run `sase config init` to manage identity in the selected machine overlay",
        ", ".join(ignored),
        source,
    )
    cleaned = dict(data)
    cleaned.pop("id", None)
    cleaned.pop("machine_name", None)
    return cleaned


def _without_machine_only_keys(
    data: dict[str, Any],
    *,
    source: str,
) -> dict[str, Any]:
    """Remove the keys that a project cannot set, because each machine has its own."""
    ignored = sorted(MACHINE_ONLY_TOP_LEVEL_KEYS.intersection(data))
    if not ignored:
        return data
    log.warning(
        "Ignoring key(s) %s from project config source %s; they describe a machine, "
        "so set them in your user config or a machine overlay",
        ", ".join(ignored),
        source,
    )
    return {key: value for key, value in data.items() if key not in ignored}


def _normalize_layer(
    data: dict[str, Any],
    *,
    source: str,
) -> dict[str, Any]:
    """Normalize one authored layer to canonical macro spellings.

    Same-layer collisions propagate as actionable errors; they are never
    swallowed into an empty contribution. Retired spellings are always
    accepted.
    """
    from sase.legacy_xprompt_syntax import normalize_config_layer

    canonical, _ = normalize_config_layer(data, source=source)
    return normalize_projects(canonical, source)


def merge_config_sources(
    *,
    default_config: dict[str, Any],
    plugin_configs: Iterable[dict[str, Any]],
    user_base_path: Path,
    overlay_paths: Iterable[Path],
    selected_identity_snapshot: AgentOwnerConfigSnapshot,
    local_path: Path | None,
    yaml_loader: Callable[[Path], dict[str, Any] | None],
    linked_repo_origin_key: str | None = None,
) -> dict[str, Any]:
    """Load and merge the already-discovered config source chain.

    Each authored layer is normalized independently before merging, so a
    canonical bundled default plus an old user override stays valid and
    keeps existing layer precedence instead of becoming a both-present
    error after merging.
    """
    default_contribution = _normalize_layer(
        _without_project_only_keys(
            _without_owner_identity(default_config, source="default"),
            source="default",
        ),
        source="default",
    )
    default_contribution = _with_linked_repo_origin(
        default_contribution,
        origin_key=linked_repo_origin_key,
        origin="user",
    )
    layer_inputs = [
        _layer_input(
            name="default",
            kind="builtin",
            path=None,
            value=default_contribution,
            list_strategy="concatenate",
        )
    ]
    result = dict(default_contribution)
    log.debug("Loading layer 'default' (keys: %s)", ", ".join(result.keys()))

    for index, plugin_config in enumerate(plugin_configs, start=1):
        log.debug("Loading layer 'plugin' (keys: %s)", ", ".join(plugin_config))
        contribution = _normalize_layer(
            _without_project_only_keys(
                _without_owner_identity(plugin_config, source=f"plugin #{index}"),
                source=f"plugin #{index}",
            ),
            source=f"plugin:{index}",
        )
        contribution = _with_linked_repo_origin(
            contribution,
            origin_key=linked_repo_origin_key,
            origin="user",
        )
        layer_inputs.append(
            _layer_input(
                name=f"plugin:{index}",
                kind="plugin",
                path=None,
                value=contribution,
                list_strategy="concatenate",
            )
        )
        result = _deep_merge(result, contribution)

    user_base = yaml_loader(user_base_path)
    if user_base:
        contribution = _normalize_layer(
            _without_project_only_keys(
                _without_owner_identity(user_base, source=str(user_base_path)),
                source=str(user_base_path),
            ),
            source="user",
        )
        contribution = _with_linked_repo_origin(
            contribution,
            origin_key=linked_repo_origin_key,
            origin="user",
        )
        layer_inputs.append(
            _layer_input(
                name="user",
                kind="user",
                path=user_base_path,
                value=contribution,
                list_strategy="replace",
            )
        )
        log.debug(
            "Loading layer 'user' from %s (keys: %s) [list_strategy=replace]",
            user_base_path,
            ", ".join(user_base),
        )
        result = _deep_merge(result, contribution, list_strategy="replace")

    selected_identity: dict[str, Any] | None = None
    for overlay_path in overlay_paths:
        overlay = yaml_loader(overlay_path)
        if not overlay:
            continue
        log.debug(
            "Loading layer 'overlay:%s' from %s (keys: %s)",
            overlay_path.name,
            overlay_path,
            ", ".join(overlay),
        )
        if overlay_path == selected_identity_snapshot.selected_overlay:
            id_value = overlay.get("id")
            if isinstance(id_value, dict):
                selected_identity = dict(id_value)
            contribution = dict(overlay)
            contribution.pop("id", None)
            contribution.pop("machine_name", None)
            contribution = _without_project_only_keys(
                contribution, source=str(overlay_path)
            )
        else:
            contribution = _without_project_only_keys(
                _without_owner_identity(overlay, source=str(overlay_path)),
                source=str(overlay_path),
            )
        contribution = _normalize_layer(
            contribution,
            source=f"overlay:{overlay_path.name}",
        )
        contribution = _with_linked_repo_origin(
            contribution,
            origin_key=linked_repo_origin_key,
            origin="user",
        )
        layer_inputs.append(
            _layer_input(
                name=f"overlay:{overlay_path.name}",
                kind="overlay",
                path=overlay_path,
                value=contribution,
                list_strategy="concatenate",
            )
        )
        result = _deep_merge(result, contribution)

    project_sets_roles = False
    inherited = load_inherited_config(local_path)
    if inherited is not None:
        for problem in (inherited.error, *inherited.problems):
            if problem:
                log.warning("%s: %s", inherited.path, problem)
        layer_inputs.append(
            _layer_input(
                name=INHERITED_LAYER_NAME,
                kind=INHERITED_LAYER_NAME,
                path=inherited.path,
                value=inherited.settings,
                list_strategy="concatenate",
            )
        )
        result = _deep_merge(result, inherited.settings)
        project_sets_roles = "roles" in inherited.settings

    if local_path:
        local_config = yaml_loader(local_path)
        if local_config:
            contribution = _normalize_layer(
                _without_machine_only_keys(
                    _without_owner_identity(local_config, source=str(local_path)),
                    source=str(local_path),
                ),
                source="local",
            )
            contribution = _with_linked_repo_origin(
                contribution,
                origin_key=linked_repo_origin_key,
                origin="project",
            )
            layer_inputs.append(
                _layer_input(
                    name="local",
                    kind="local",
                    path=local_path,
                    value=contribution,
                    list_strategy="concatenate",
                )
            )
            log.debug(
                "Loading layer 'local' from %s (keys: %s) [list_strategy=concatenate]",
                local_path,
                ", ".join(local_config),
            )
            result = _deep_merge(result, contribution)
            project_sets_roles = project_sets_roles or "roles" in contribution

    # Only roles let the user override the project, inherited settings included.
    # Reapply just those fields so user nulls also mask project values.
    if project_sets_roles:
        for layer in layer_inputs:
            if layer["kind"] in ("user", "overlay") and "roles" in layer["value"]:
                result = _deep_merge(result, {"roles": layer["value"]["roles"]})

    result = without_retired_sdd_selectors(result)
    result = _with_rust_normalized_axe(result, layer_inputs)
    if selected_identity is not None:
        # Restore the raw selected identity after all ordinary merge layers.
        result["id"] = selected_identity
    return result


__all__ = [
    "get_overlay_paths",
    "load_default_config",
    "load_plugin_configs",
    "load_yaml_file",
    "merge_config_sources",
]
