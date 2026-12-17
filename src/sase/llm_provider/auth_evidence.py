"""Offline credential-file evidence shared by provider readiness checks."""

from __future__ import annotations

import os
import re
from collections.abc import Mapping
from pathlib import Path
from typing import Any

_ENV_REF_RE = re.compile(r"\$(\w+)|\$\{([^}]+)\}")


def normalize_auth_evidence_metadata(value: object) -> dict[str, Any]:
    """Normalize provider auth evidence metadata to stable, typed values."""
    if not isinstance(value, Mapping):
        value = {}
    return {
        "credential_paths": tuple(
            dict.fromkeys(_metadata_list(value.get("credential_paths")))
        ),
        "api_key_env_vars": tuple(
            dict.fromkeys(_metadata_list(value.get("api_key_env_vars")))
        ),
        "auth_not_required": value.get("auth_not_required") is True,
    }


def _metadata_list(value: object) -> list[str]:
    if isinstance(value, str):
        return [value]
    if isinstance(value, (list, tuple)):
        return [item for item in value if isinstance(item, str)]
    return []


def expand_evidence_path(
    pattern: str,
    *,
    env: Mapping[str, str],
    cwd: Path | None = None,
) -> Path | None:
    """Expand a path pattern offline; relative paths need an explicit cwd."""
    unresolved = False

    def replace(match: re.Match[str]) -> str:
        nonlocal unresolved
        name = match.group(1) or match.group(2) or ""
        value = env.get(name)
        if value is None:
            unresolved = True
            return match.group(0)
        return value

    expanded = _ENV_REF_RE.sub(replace, pattern)
    if unresolved:
        return None
    if expanded == "~" or expanded.startswith("~/"):
        home = env.get("HOME")
        expanded = f"{home}{expanded[1:]}" if home else os.path.expanduser(expanded)
    else:
        expanded = os.path.expanduser(expanded)
    path = Path(expanded)
    if not path.is_absolute():
        return cwd / path if cwd is not None else None
    return path


def has_credential_path_evidence(
    metadata: Mapping[str, Any], *, env: Mapping[str, str] | None = None
) -> bool:
    """Return whether an absolute credential file from auth metadata exists."""
    auth = normalize_auth_evidence_metadata(metadata.get("auth_evidence"))
    env = os.environ if env is None else env
    for pattern in auth["credential_paths"]:
        path = expand_evidence_path(pattern, env=env)
        if path is not None:
            try:
                if path.is_file():
                    return True
            except OSError:
                continue
    return False
