"""Shared JSON payload helpers for the agent-name wipe pipeline."""

from __future__ import annotations

import json
from collections.abc import Mapping
from pathlib import Path
from typing import Any


def project_dir_from_artifact(path: Path) -> Path | None:
    """Return the project directory that an artifacts directory lies in."""
    parts = path.parts
    try:
        idx = parts.index("projects")
    except ValueError:
        return None
    if idx + 1 >= len(parts):
        return None
    return Path(*parts[: idx + 2])


def payload_outgoing_suffixes(payload: Mapping[str, Any] | None) -> set[str]:
    if not payload:
        return set()
    value = payload.get("retried_as_timestamp")
    return {value} if isinstance(value, str) and value else set()


def read_json_object(path: Path) -> dict[str, Any] | None:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    return data if isinstance(data, dict) else None
