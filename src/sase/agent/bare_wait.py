"""Immutable bare ``%wait`` provenance for the run-agent runner.

A bare ``%w`` is resolved once, recorded with how it was resolved, and never
re-resolved for display. The runner writes one ``bare_wait`` record into
``agent_meta.json``; refresh re-execs reuse it verbatim instead of running a
fresh lookup.
"""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path
from typing import Any

BARE_WAIT_SCHEMA_VERSION = 1
BARE_WAIT_RULE_PREVIOUS_PROMPT = "previous_prompt"
BARE_WAIT_RULE_LATEST_NAMED = "latest_named"
_BARE_WAIT_VALID_RULES = frozenset(
    {BARE_WAIT_RULE_PREVIOUS_PROMPT, BARE_WAIT_RULE_LATEST_NAMED}
)


def _is_valid_bare_wait_rule(rule: object) -> bool:
    """Return whether *rule* is a known bare-wait resolution rule."""
    return isinstance(rule, str) and rule in _BARE_WAIT_VALID_RULES


def coerce_preserved_bare_wait(value: object) -> dict[str, Any] | None:
    """Return a verbatim copy of a preserved ``bare_wait`` record, or None.

    Unknown ``rule`` values are dropped. At least one of ``name`` /
    ``artifact_dir`` must be present, matching the data contract.
    """
    if not isinstance(value, Mapping):
        return None
    rule = value.get("rule")
    if not _is_valid_bare_wait_rule(rule):
        return None
    name = value.get("name")
    artifact_dir = value.get("artifact_dir")
    if not (isinstance(name, str) and name):
        name = None
    if not (isinstance(artifact_dir, str) and artifact_dir):
        artifact_dir = None
    if name is None and artifact_dir is None:
        return None
    record: dict[str, Any] = {
        "schema_version": BARE_WAIT_SCHEMA_VERSION,
        "rule": rule,
    }
    if name is not None:
        record["name"] = name
    if artifact_dir is not None:
        record["artifact_dir"] = artifact_dir
    for key in ("project_name", "timestamp"):
        field = value.get(key)
        if isinstance(field, str) and field:
            record[key] = field
    return record


def bare_wait_from_predecessor(
    predecessor: Mapping[str, Any],
    *,
    resolved_name: str | None = None,
) -> dict[str, Any] | None:
    """Build a ``previous_prompt`` record from a batch predecessor context."""
    artifact_dir = predecessor.get("artifact_dir")
    if not isinstance(artifact_dir, str) or not artifact_dir:
        return None
    name = predecessor.get("name")
    if not (isinstance(name, str) and name):
        name = (
            resolved_name
            if (isinstance(resolved_name, str) and resolved_name)
            else None
        )
    if name is None:
        # Artifact identity alone still identifies the target.
        pass
    record: dict[str, Any] = {
        "schema_version": BARE_WAIT_SCHEMA_VERSION,
        "rule": BARE_WAIT_RULE_PREVIOUS_PROMPT,
        "artifact_dir": artifact_dir,
    }
    if name is not None:
        record["name"] = name
    for key in ("project_name", "timestamp"):
        field = predecessor.get(key)
        if isinstance(field, str) and field:
            record[key] = field
    return record


def read_predecessor_name(artifact_dir: str) -> str | None:
    """Read one predecessor ``agent_meta.json`` name without waiting.

    A single non-blocking read: missing files, invalid JSON, or a missing
    ``name`` all return None. Never waits for the predecessor to boot.
    """
    import json

    try:
        with open(Path(artifact_dir) / "agent_meta.json", encoding="utf-8") as f:
            data = json.load(f)
    except (FileNotFoundError, NotADirectoryError, json.JSONDecodeError, OSError):
        return None
    if not isinstance(data, dict):
        return None
    name = data.get("name")
    return name if isinstance(name, str) and name else None


def _launch_timestamp_for_artifact_dir(artifact_dir: str | Path) -> str | None:
    """Return the launch-format timestamp for one artifact directory."""
    raw = Path(artifact_dir).name
    if "_" in raw:
        return raw or None
    if len(raw) == 14 and raw.isdigit():
        return f"{raw[2:8]}_{raw[8:]}"
    return raw or None


def _project_name_for_artifact_dir(artifact_dir: str | Path) -> str | None:
    """Return the project key for one artifact directory, or None."""
    try:
        from sase.core.agent_artifact_paths import parse_agent_artifact_path
    except Exception:
        return None
    try:
        info = parse_agent_artifact_path(artifact_dir)
    except Exception:
        return None
    if info is None or not info.project_name:
        return None
    return info.project_name


def _bare_wait_from_latest_named(
    *,
    name: str,
    artifact_dir: str,
    project_name: str | None = None,
    timestamp: str | None = None,
) -> dict[str, Any]:
    """Build a ``latest_named`` record for one resolved agent."""
    record: dict[str, Any] = {
        "schema_version": BARE_WAIT_SCHEMA_VERSION,
        "rule": BARE_WAIT_RULE_LATEST_NAMED,
        "name": name,
        "artifact_dir": artifact_dir,
    }
    if isinstance(project_name, str) and project_name:
        record["project_name"] = project_name
    if isinstance(timestamp, str) and timestamp:
        record["timestamp"] = timestamp
    return record


def resolve_latest_named_bare_wait(
    *,
    exclude_artifacts_dir: str | Path | None = None,
) -> dict[str, Any] | None:
    """Resolve the single-launch bare-wait target once, with its artifact ref.

    Uses the same candidate rules as ``get_most_recent_agent_name`` and never
    selects the waiter's own directory. Returns None when no named agent
    exists, letting the caller fall through to the standard error path.
    """
    from sase.agent.names._lookup_named import get_most_recent_agent_ref

    ref = get_most_recent_agent_ref(exclude_artifacts_dir=exclude_artifacts_dir)
    if ref is None:
        return None
    name, artifact_dir = ref
    return _bare_wait_from_latest_named(
        name=name,
        artifact_dir=artifact_dir,
        project_name=_project_name_for_artifact_dir(artifact_dir),
        timestamp=_launch_timestamp_for_artifact_dir(artifact_dir),
    )


__all__ = [
    "BARE_WAIT_RULE_LATEST_NAMED",
    "BARE_WAIT_RULE_PREVIOUS_PROMPT",
    "BARE_WAIT_SCHEMA_VERSION",
    "bare_wait_from_predecessor",
    "coerce_preserved_bare_wait",
    "read_predecessor_name",
    "resolve_latest_named_bare_wait",
]
