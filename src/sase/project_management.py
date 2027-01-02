"""Project-local authorization for SASE-managed repository resources."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml  # type: ignore[import-untyped]

from sase._yaml_safe import yaml_safe_load
from sase.config import ConfigEditError, set_key

SASE_MANAGED_CONFIG_KEY = "is_sase_managed"
_REPO_TYPE_CONFIG_KEY = "repo_type"
_REPO_TYPES = ("area", "project")
_NEW_SETUP_REPO_TYPE = "project"


@dataclass(frozen=True)
class _LocalConfigResult:
    """A project-local YAML mapping or the error that made it unusable."""

    config: Mapping[str, Any]
    error: str | None = None

    @property
    def valid(self) -> bool:
        return self.error is None


@dataclass(frozen=True)
class ProjectManagementStatus:
    """Whether one repository explicitly authorizes SASE management."""

    config_path: Path
    is_sase_managed: bool
    error: str | None = None

    @property
    def valid(self) -> bool:
        return self.error is None


@dataclass(frozen=True)
class _ProjectManagementUpdate:
    """Result of setting the project-local SASE management marker."""

    changed: bool
    error: str | None = None


def load_local_config(config_path: Path) -> _LocalConfigResult:
    """Load only *config_path* as a YAML mapping, without merged defaults."""

    if not config_path.exists():
        return _LocalConfigResult({})
    try:
        data = yaml_safe_load(config_path.read_text(encoding="utf-8"))
    except yaml.YAMLError as exc:
        return _LocalConfigResult({}, f"{config_path}: failed to parse YAML: {exc}")
    except OSError as exc:
        return _LocalConfigResult({}, f"{config_path}: failed to read file: {exc}")
    if data is None:
        return _LocalConfigResult({})
    if not isinstance(data, Mapping):
        return _LocalConfigResult(
            {}, f"{config_path}: expected a YAML mapping at the top level"
        )
    return _LocalConfigResult(data)


def _repo_type_error(config: Mapping[str, Any]) -> str | None:
    """Return why *config*'s ``repo_type`` is unusable, or ``None``."""

    if _REPO_TYPE_CONFIG_KEY not in config:
        return None
    value = config[_REPO_TYPE_CONFIG_KEY]
    if isinstance(value, str) and value in _REPO_TYPES:
        return None
    return f"{_REPO_TYPE_CONFIG_KEY} must be {' or '.join(_REPO_TYPES)}, not {value!r}"


def _management_from_config(config: Mapping[str, Any]) -> tuple[bool, str | None]:
    """Answer "is this repo managed?" from one repo's own config mapping.

    A valid ``repo_type`` or ``is_sase_managed: true`` is enough. An unusable
    value for either key is an error, and an error never counts as managed.
    """

    error = _repo_type_error(config)
    if error is not None:
        return False, error
    marker = config.get(SASE_MANAGED_CONFIG_KEY, False)
    if not isinstance(marker, bool):
        return False, f"{SASE_MANAGED_CONFIG_KEY} must be a boolean"
    return marker or _REPO_TYPE_CONFIG_KEY in config, None


def repo_type_from_config(config: Mapping[str, Any]) -> tuple[str | None, str | None]:
    """Return what a repo says it is, or why its own config can't be used.

    A repo marked only with the older ``is_sase_managed: true`` is a project. An
    unmanaged repo has no type.
    """

    managed, error = _management_from_config(config)
    if error is not None:
        return None, error
    if not managed:
        return None, None
    return config.get(_REPO_TYPE_CONFIG_KEY, _NEW_SETUP_REPO_TYPE), None


def config_is_sase_managed(config: Mapping[str, Any]) -> bool:
    """Return whether a repo's own, unmerged config mapping marks it managed."""

    return _management_from_config(config)[0]


def config_text_is_sase_managed(text: str) -> bool:
    """Return whether the raw text of a repo's own ``sase.yml`` marks it managed.

    For callers that read the file from Git or a provider API. Text that is not
    a YAML mapping is not managed.
    """

    try:
        data = yaml_safe_load(text)
    except (yaml.YAMLError, ValueError):
        return False
    return isinstance(data, Mapping) and config_is_sase_managed(data)


def project_management_status(config_path: Path) -> ProjectManagementStatus:
    """Read whether a repository's own config authorizes SASE management."""

    loaded = load_local_config(config_path)
    if not loaded.valid:
        return ProjectManagementStatus(config_path, False, loaded.error)

    managed, error = _management_from_config(loaded.config)
    if error is not None:
        return ProjectManagementStatus(config_path, False, f"{config_path}: {error}")
    return ProjectManagementStatus(config_path, managed)


def managed_config_text(text: str) -> str:
    """Return ``sase.yml`` *text* marked as managed, preserving YAML comments.

    New setups get both keys, because a SASE older than ``repo_type`` reads only
    ``is_sase_managed``. An existing ``repo_type`` is kept, and text that already
    marks the repo as managed comes back unchanged.
    """

    if config_text_is_sase_managed(text):
        return text
    data = yaml_safe_load(text)
    config = data if isinstance(data, Mapping) else {}
    error = _repo_type_error(config)
    if error is not None:
        raise ConfigEditError(error)
    if _REPO_TYPE_CONFIG_KEY not in config:
        text = set_key(text, (_REPO_TYPE_CONFIG_KEY,), _NEW_SETUP_REPO_TYPE)
    return set_key(text, (SASE_MANAGED_CONFIG_KEY,), True)


def enable_sase_management(config_path: Path) -> _ProjectManagementUpdate:
    """Mark a repository as managed while preserving YAML comments."""

    loaded = load_local_config(config_path)
    if not loaded.valid:
        return _ProjectManagementUpdate(False, loaded.error)

    try:
        current_text = (
            config_path.read_text(encoding="utf-8") if config_path.exists() else ""
        )
        updated_text = managed_config_text(current_text)
    except (ConfigEditError, OSError) as exc:
        return _ProjectManagementUpdate(
            False,
            f"{config_path}: failed to mark the repository as managed: {exc}",
        )

    if updated_text == current_text:
        return _ProjectManagementUpdate(False)
    try:
        config_path.parent.mkdir(parents=True, exist_ok=True)
        config_path.write_text(updated_text, encoding="utf-8")
    except OSError as exc:
        return _ProjectManagementUpdate(
            False, f"{config_path}: failed to write file: {exc}"
        )
    return _ProjectManagementUpdate(True)


__all__ = [
    "ProjectManagementStatus",
    "SASE_MANAGED_CONFIG_KEY",
    "config_is_sase_managed",
    "config_text_is_sase_managed",
    "enable_sase_management",
    "load_local_config",
    "managed_config_text",
    "project_management_status",
    "repo_type_from_config",
]
