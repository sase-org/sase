"""Payload decoding helpers for registry source scans."""

from __future__ import annotations

from sase.plan_chain import (
    AGENT_SESSION_IDENTITY_KEYS,
    agent_session_base,
    agent_session_parallel_value,
    agent_session_value,
)

from functools import lru_cache
import json
import os
from pathlib import Path
from typing import Any

from sase.core.paths import sase_home

PROVENANCE_FIELDS = (
    "source_owner",
    "imported_source_owner",
    "canonical_global_name",
    "imported_digest",
    "imported_snapshot_digest",
    "imported_from_machine",
)
"""The fields that tell where an imported artifact or bundle comes from."""

RELATION_FIELDS = (
    "parent_timestamp",
    "retry_of_timestamp",
    "retry_chain_root_timestamp",
)
"""The fields that link an artifact or bundle to an earlier turn."""

NAME_SOURCE_FIELDS = (
    "name",
    "workflow_name",
    "agent_name",
    "agent_clan",
    "agent_clan_generation",
    *AGENT_SESSION_IDENTITY_KEYS,
    "raw_suffix",
    "project_file",
    "artifacts_dir",
    *PROVENANCE_FIELDS,
    *RELATION_FIELDS,
    "retried_as_timestamp",
)
"""Every top-level field that the registry rebuild and the wipe catalog read.

The core caches only these fields, so any other one looks absent. Add a field
here before reading it from a scanned payload.
"""


def clan_from_payload(payload: dict[str, Any] | None) -> tuple[str, str] | None:
    if not isinstance(payload, dict):
        return None
    clan = payload.get("agent_clan")
    if not isinstance(clan, str) or not clan:
        agent_session = agent_session_value(payload)
        if (
            agent_session_parallel_value(payload) is not True
            or not isinstance(agent_session, str)
            or not agent_session
        ):
            return None
        clan = agent_session
    generation = payload.get("agent_clan_generation")
    if not isinstance(generation, str) or not generation:
        parent = payload.get("parent_timestamp")
        generation = parent if isinstance(parent, str) and parent else "legacy"
    return clan, generation


def agent_session_from_payload(payload: dict[str, Any] | None) -> str | None:
    if not isinstance(payload, dict) or agent_session_parallel_value(payload) is True:
        return None
    agent_session = agent_session_value(payload)
    return agent_session if isinstance(agent_session, str) and agent_session else None


_NAME_KEYS = ("name", "workflow_name")
_BUNDLE_NAME_KEYS = ("agent_name", "workflow_name", "name")
_OWN_NAME_KEYS = ("name",)
_BUNDLE_OWN_NAME_KEYS = ("agent_name", "name")


def owner_identity_names(
    primary: dict[str, Any] | None,
    secondary: dict[str, Any] | None = None,
    *,
    bundle: bool = False,
) -> set[str]:
    """Return the agent names an artifact or bundle owns.

    *primary* is the ``agent_meta.json`` (or dismissed-bundle) payload and
    *secondary* the ``done.json`` payload. Two stored names do not identify the
    artifact itself and are dropped, so a forced-reuse wipe of one session
    member never reaches its siblings or root through a shared name:

    * the agent-session container, which every member stores as
      ``workflow_name``; and
    * a ``done.json`` name of a *different* member of the same session, which a
      ``%auto`` chain copies into the root artifact dir when it continues
      in-process into the code step.

    The registry scan and the wipe pipeline both derive names here so the two
    cannot disagree about who owns a name.
    """
    keys = _BUNDLE_NAME_KEYS if bundle else _NAME_KEYS
    own_name = _first_name(primary, _BUNDLE_OWN_NAME_KEYS if bundle else _OWN_NAME_KEYS)
    agent_session = agent_session_from_payload(primary)

    names = _payload_names(primary, keys)
    done_names = _payload_names(secondary, keys)
    if agent_session is not None and own_name is not None:
        done_names = {
            name
            for name in done_names
            if name == own_name or agent_session_base(name) != agent_session
        }
    names |= done_names
    if agent_session is not None:
        names.discard(agent_session)
    return names


def _payload_names(payload: dict[str, Any] | None, keys: tuple[str, ...]) -> set[str]:
    if not isinstance(payload, dict):
        return set()
    return {
        value for key in keys if isinstance((value := payload.get(key)), str) and value
    }


def _first_name(payload: dict[str, Any] | None, keys: tuple[str, ...]) -> str | None:
    if not isinstance(payload, dict):
        return None
    for key in keys:
        value = payload.get(key)
        if isinstance(value, str) and value:
            return value
    return None


def artifact_owner(
    *,
    project_name: str,
    workflow_name: str,
    artifact_dir: str,
    state: str,
) -> dict[str, Any]:
    suffix = os.path.basename(artifact_dir)
    return {
        "source": "artifact",
        "project_name": project_name,
        "workflow_dir": workflow_name,
        "raw_suffix": suffix,
        "artifacts_dir": artifact_dir,
        "state": state,
        "created_at": suffix,
    }


def bundle_owner(path: str, bundle: dict[str, Any]) -> dict[str, Any]:
    suffix = _str_or_none(bundle.get("raw_suffix")) or Path(path).stem
    return {
        "source": "dismissed_bundle",
        "project_name": _project_name_from_bundle(bundle),
        "workflow_dir": "ace-run",
        "raw_suffix": suffix,
        "artifacts_dir": _str_or_none(bundle.get("artifacts_dir")),
        "bundle_path": path,
        "state": "dismissed",
        "created_at": suffix,
    }


def _project_name_from_bundle(bundle: dict[str, Any]) -> str | None:
    project_file = bundle.get("project_file")
    if isinstance(project_file, str) and project_file:
        return _parent_name(project_file)
    artifacts_dir = bundle.get("artifacts_dir")
    if isinstance(artifacts_dir, str) and artifacts_dir:
        parts = Path(artifacts_dir).parts
        try:
            idx = parts.index("projects")
        except ValueError:
            return None
        if idx + 1 < len(parts):
            return parts[idx + 1]
    return None


@lru_cache(maxsize=1024)
def _parent_name(path: str) -> str:
    """Return the name of *path*'s directory. Many bundles share one project file."""
    return Path(path).parent.name


def _str_or_none(value: object) -> str | None:
    return value if isinstance(value, str) and value else None


def stat_present(path: Path | str) -> os.stat_result | None:
    """Stat *path*, returning ``None`` only when it certainly does not exist.

    Raises:
        OSError: If it cannot be told. A dangling link is an unreadable file.
    """
    try:
        return os.stat(path)
    except (FileNotFoundError, NotADirectoryError):
        if os.path.lexists(path):
            raise
        return None


def read_present_json_object(path: Path) -> dict[str, Any] | None:
    """Read one object, telling an unreadable file from a missing one.

    Raises:
        OSError: If the file may exist but could not be read.
    """
    if stat_present(path) is None:
        return None
    raw = path.read_bytes()
    try:
        data = json.loads(raw.decode("utf-8"))
    except ValueError:
        return None
    return data if isinstance(data, dict) else None


def read_json_object(path: Path) -> dict[str, Any] | None:
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, json.JSONDecodeError):
        return None
    return data if isinstance(data, dict) else None


def load_dismissed_suffixes() -> set[str]:
    path = sase_home() / "dismissed_agents.json"
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, json.JSONDecodeError):
        return set()
    if not isinstance(data, list):
        return set()
    suffixes: set[str] = set()
    for entry in data:
        raw_suffix: object | None = None
        if isinstance(entry, list) and len(entry) == 3:
            raw_suffix = entry[2]
        elif isinstance(entry, dict):
            raw_suffix = entry.get("raw_suffix")
        if isinstance(raw_suffix, str):
            suffixes.add(raw_suffix)
    return suffixes
