"""Config-layer metadata and diagnostic loading.

This module describes the unmerged config source stack used by Config Center,
``sase config layers``, and doctor checks. Runtime merging and caching remain in
``sase.config.core``.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from sase._yaml_safe import yaml_safe_load_cached_text
from sase.config.inherited import INHERITED_LAYER_NAME, load_inherited_config


log = logging.getLogger(__name__)

# Top-level config keys that were once supported but have since been removed.
# Surfaced via ``sase config layers`` so users see why their entries are ignored.
UNSUPPORTED_TOP_LEVEL_KEYS: frozenset[str] = frozenset(
    {"amd_h1_title", "glossary", "workflows"}
)

# Settings that only a repo's own ``sase/sase.yml`` can supply. ``tools`` is a
# catalog of complete entries whose argv other layers must not splice; the rest
# describe that one repo, so a user or machine value would describe every repo.
PROJECT_ONLY_TOP_LEVEL_KEYS: frozenset[str] = frozenset(
    {"list_publicly", "parent", "repo_type", "summary", "tools"}
)

# The same rule for fields of one linked-repo entry. Other layers may still
# declare the entry itself.
_PROJECT_ONLY_LINKED_REPO_KEYS: frozenset[str] = frozenset(
    {"list_publicly", "relation", "repo"}
)
_LEGACY_LINKED_REPO_LIST_KEYS = ("linked_repos", "sibling_repos")

# Settings of a whole machine. A project's own file cannot set them, because every
# agent of the machine shares them.
MACHINE_ONLY_TOP_LEVEL_KEYS: frozenset[str] = frozenset({"urgency"})

# Top-level config keys that are still parsed for backward compatibility but have
# a canonical replacement. Mapped to the key callers should migrate to. Surfaced
# (non-fatally) via ``sase config layers`` and ``sase doctor`` so users get a
# nudge to migrate without breaking launched agents with repeated warnings.
DEPRECATED_TOP_LEVEL_KEYS: dict[str, str] = {
    "amd_agents_minimal_template": "memory.agents_minimal_template",
    "amd_agents_template": "memory.agents_template",
    "linked_repos": "repos.linked",
    "machine_name": "id.machine_name",
    "memory_readme_template": "memory.readme_template",
    "memory_sase_template": "memory.sase_template",
    "sibling_repos": "repos.linked",
    "tasks": "procs",
}

# Placement is provider-owned. These nested keys are recognized only so old
# configuration can be ignored with an actionable cleanup diagnostic.
RETIRED_SDD_SELECTOR_KEYS: frozenset[str] = frozenset({"storage", "version_controlled"})


def _is_project_config_layer(name: str) -> bool:
    """Return whether *name* is the project-local config layer."""
    return name == "local" or name.startswith("local:")


def _user_layer(name: str) -> bool:
    return name == "user" or name.startswith("overlay:")


def normalize_projects(data: dict[str, Any], source: str) -> dict[str, Any]:
    """Filter before merging, and let alias-only overlays extend shorthand."""
    if "projects" not in data:
        return data
    result = dict(data)
    projects = result.pop("projects")
    if _user_layer(source):
        result["projects"] = (
            {
                name: {"repo": spec} if isinstance(spec, str) else spec
                for name, spec in projects.items()
            }
            if isinstance(projects, dict)
            else projects
        )
    return result


def project_only_keys_in(data: dict[str, Any]) -> list[str]:
    """Name the keys in *data* that only a repo's own config may set."""
    found: set[str] = set(PROJECT_ONLY_TOP_LEVEL_KEYS.intersection(data))
    repos = data.get("repos")
    linked_lists = {key: data.get(key) for key in _LEGACY_LINKED_REPO_LIST_KEYS}
    linked_lists["repos.linked"] = (
        repos.get("linked") if isinstance(repos, dict) else None
    )
    for label, entries in linked_lists.items():
        for entry in entries if isinstance(entries, list) else ():
            if isinstance(entry, dict):
                found.update(
                    f"{label}[].{key}"
                    for key in _PROJECT_ONLY_LINKED_REPO_KEYS.intersection(entry)
                )
    return sorted(found)


def _without_project_only_linked_keys(entries: Any) -> Any:
    if not isinstance(entries, list):
        return entries
    return [
        {
            key: value
            for key, value in entry.items()
            if key not in _PROJECT_ONLY_LINKED_REPO_KEYS
        }
        if isinstance(entry, dict)
        else entry
        for entry in entries
    ]


def without_project_only_keys(data: dict[str, Any]) -> dict[str, Any]:
    """Return *data* without the keys only a repo's own config may set."""
    if not project_only_keys_in(data):
        return data
    cleaned = {
        key: value
        for key, value in data.items()
        if key not in PROJECT_ONLY_TOP_LEVEL_KEYS
    }
    for key in _LEGACY_LINKED_REPO_LIST_KEYS:
        if key in cleaned:
            cleaned[key] = _without_project_only_linked_keys(cleaned[key])
    repos = cleaned.get("repos")
    if isinstance(repos, dict) and "linked" in repos:
        cleaned["repos"] = {
            **repos,
            "linked": _without_project_only_linked_keys(repos["linked"]),
        }
    return cleaned


def without_retired_sdd_selectors(data: dict[str, Any]) -> dict[str, Any]:
    """Return *data* without retired provider-owned SDD selector keys."""
    sdd = data.get("sdd")
    if not isinstance(sdd, dict) or not RETIRED_SDD_SELECTOR_KEYS.intersection(sdd):
        return data
    cleaned = dict(data)
    cleaned_sdd = dict(sdd)
    for key in RETIRED_SDD_SELECTOR_KEYS:
        cleaned_sdd.pop(key, None)
    cleaned["sdd"] = cleaned_sdd
    return cleaned


def _collect_retired_keys(data: dict[str, Any] | None) -> list[str]:
    if not data:
        return []
    sdd = data.get("sdd")
    if not isinstance(sdd, dict):
        return []
    return [f"sdd.{key}" for key in sorted(RETIRED_SDD_SELECTOR_KEYS) if key in sdd]


@dataclass
class ConfigLayer:
    """Describes a single layer in the config merge chain."""

    name: str
    path: str | None
    exists: bool
    list_strategy: str
    keys: list[str] = field(default_factory=list)
    data: dict[str, Any] = field(default_factory=dict)
    unsupported_keys: list[str] = field(default_factory=list)
    deprecated_keys: list[str] = field(default_factory=list)
    retired_keys: list[str] = field(default_factory=list)
    ignored_keys: list[str] = field(default_factory=list)
    present: bool | None = None
    error: str | None = None
    #: Parts of ``inherited.yml`` that have no effect, one sentence each.
    problems: list[str] = field(default_factory=list)
    #: The repo that set each inherited setting, by dotted path.
    inherited_from: dict[str, str] = field(default_factory=dict)

    def ignored_by_owner(self) -> dict[str, list[str]]:
        """Group ignored declarations by the layer that may supply them."""
        groups: dict[str, list[str]] = {}
        for key in self.ignored_keys:
            user_owned = key == "projects" or key in MACHINE_ONLY_TOP_LEVEL_KEYS
            owner = "user" if user_owned else "project"
            groups.setdefault(owner, []).append(key)
        return groups

    @property
    def loaded(self) -> bool:
        """Return whether this layer contributed config data."""
        return self.exists


def _collect_unsupported_keys(data: dict[str, Any] | None) -> list[str]:
    if not data:
        return []
    return sorted(key for key in data if key in UNSUPPORTED_TOP_LEVEL_KEYS)


def _collect_deprecated_keys(data: dict[str, Any] | None) -> list[str]:
    if not data:
        return []
    return sorted(key for key in data if key in DEPRECATED_TOP_LEVEL_KEYS)


def _collect_ignored_keys(data: dict[str, Any] | None, *, layer_name: str) -> list[str]:
    if not data:
        return []
    ignored: set[str] = set()
    if not _is_project_config_layer(layer_name):
        ignored.update(project_only_keys_in(data))
    else:
        ignored.update(MACHINE_ONLY_TOP_LEVEL_KEYS.intersection(data))
    if not _user_layer(layer_name) and "projects" in data:
        ignored.add("projects")
    return sorted(ignored)


def load_yaml_file_with_metadata(
    path: Path,
) -> tuple[bool, dict[str, Any] | None, str | None]:
    """Load a YAML mapping and keep missing/invalid metadata separate."""
    try:
        data = yaml_safe_load_cached_text(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return False, None, None
    except Exception as exc:
        log.debug("Failed to load YAML file: %s", path, exc_info=True)
        return True, None, f"{type(exc).__name__}: {exc}"

    if data is None:
        return True, {}, None
    if isinstance(data, dict):
        return True, data, None
    return (
        True,
        None,
        f"top-level YAML value is {type(data).__name__}, expected mapping",
    )


def inherited_config_layer(
    config_path: Path | None, *, name: str = INHERITED_LAYER_NAME
) -> ConfigLayer | None:
    """Describe the settings inherited by *config_path*'s repo, if it has any.

    ``data`` holds only what the repo may inherit, because many readers use a
    layer's data without merging it.
    """
    inherited = load_inherited_config(config_path)
    if inherited is None:
        return None
    return ConfigLayer(
        name=name,
        path=str(inherited.path),
        exists=inherited.error is None,
        list_strategy="concatenate",
        keys=list(inherited.settings),
        data=inherited.settings,
        present=True,
        error=inherited.error,
        problems=list(inherited.problems),
        inherited_from=dict(inherited.sources),
    )


def load_config_layers(
    *,
    config_dir: Path,
    default_loader: Callable[[], dict[str, Any]],
    overlay_paths: list[Path],
    local_path: Path | None,
    local_fallback_path: Path,
    resource_files: Callable[[Any], Any],
) -> list[ConfigLayer]:
    """Load all config layers with metadata, without merging.

    Runtime-owned paths and loaders are injected by ``sase.config.core``. This
    keeps its longstanding patch points effective while isolating the layer
    inspection responsibility in this module.
    """
    from sase.main.plugin_discovery import discover_plugin_resources, is_plugin_disabled

    layers: list[ConfigLayer] = []

    default_data = default_loader()
    layers.append(
        ConfigLayer(
            name="default",
            path=None,
            exists=True,
            list_strategy="concatenate",
            keys=list(default_data.keys()),
            data=default_data,
            unsupported_keys=_collect_unsupported_keys(default_data),
            deprecated_keys=_collect_deprecated_keys(default_data),
            retired_keys=_collect_retired_keys(default_data),
            ignored_keys=_collect_ignored_keys(default_data, layer_name="default"),
            present=True,
        )
    )

    if not is_plugin_disabled("CONFIG"):
        for module in discover_plugin_resources("sase_config"):
            module_name = getattr(module, "__name__", str(module))
            try:
                ref = resource_files(module).joinpath("default_config.yml")
                data = yaml_safe_load_cached_text(ref.read_text(encoding="utf-8"))
                if isinstance(data, dict):
                    layers.append(
                        ConfigLayer(
                            name=f"plugin:{module_name}",
                            path=None,
                            exists=True,
                            list_strategy="concatenate",
                            keys=list(data.keys()),
                            data=data,
                            unsupported_keys=_collect_unsupported_keys(data),
                            deprecated_keys=_collect_deprecated_keys(data),
                            retired_keys=_collect_retired_keys(data),
                            ignored_keys=_collect_ignored_keys(
                                data, layer_name=f"plugin:{module_name}"
                            ),
                            present=True,
                        )
                    )
            except Exception:
                layers.append(
                    ConfigLayer(
                        name=f"plugin:{module_name}",
                        path=None,
                        exists=False,
                        list_strategy="concatenate",
                        present=True,
                        error="failed to load plugin default_config.yml",
                    )
                )

    base_path = config_dir / "sase.yml"
    user_present, user_data, user_error = load_yaml_file_with_metadata(base_path)
    layers.append(
        ConfigLayer(
            name="user",
            path=str(base_path),
            exists=user_data is not None,
            list_strategy="replace",
            keys=list(user_data.keys()) if user_data else [],
            data=user_data or {},
            unsupported_keys=_collect_unsupported_keys(user_data),
            deprecated_keys=_collect_deprecated_keys(user_data),
            retired_keys=_collect_retired_keys(user_data),
            ignored_keys=_collect_ignored_keys(user_data, layer_name="user"),
            present=user_present,
            error=user_error,
        )
    )

    for overlay_path in overlay_paths:
        overlay_present, overlay_data, overlay_error = load_yaml_file_with_metadata(
            overlay_path
        )
        layers.append(
            ConfigLayer(
                name=f"overlay:{overlay_path.name}",
                path=str(overlay_path),
                exists=overlay_data is not None,
                list_strategy="concatenate",
                keys=list(overlay_data.keys()) if overlay_data else [],
                data=overlay_data or {},
                unsupported_keys=_collect_unsupported_keys(overlay_data),
                deprecated_keys=_collect_deprecated_keys(overlay_data),
                retired_keys=_collect_retired_keys(overlay_data),
                ignored_keys=_collect_ignored_keys(
                    overlay_data, layer_name=f"overlay:{overlay_path.name}"
                ),
                present=overlay_present,
                error=overlay_error,
            )
        )

    inherited_layer = inherited_config_layer(local_path)
    if inherited_layer is not None:
        layers.append(inherited_layer)

    if local_path:
        local_present, local_data, local_error = load_yaml_file_with_metadata(
            local_path
        )
        layers.append(
            ConfigLayer(
                name="local",
                path=str(local_path),
                exists=local_data is not None,
                list_strategy="concatenate",
                keys=list(local_data.keys()) if local_data else [],
                data=local_data or {},
                unsupported_keys=_collect_unsupported_keys(local_data),
                deprecated_keys=_collect_deprecated_keys(local_data),
                retired_keys=_collect_retired_keys(local_data),
                ignored_keys=_collect_ignored_keys(local_data, layer_name="local"),
                present=local_present,
                error=local_error,
            )
        )
    else:
        layers.append(
            ConfigLayer(
                name="local",
                path=str(local_fallback_path),
                exists=False,
                list_strategy="concatenate",
                present=False,
            )
        )

    return layers
