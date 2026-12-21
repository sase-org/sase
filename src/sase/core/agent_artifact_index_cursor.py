"""Thin Python facade for the agent artifact index content cursor."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from sase.core.agent_artifact_index_lock import agent_artifact_index_operation_lock
from sase.core.agent_scan_index import default_agent_artifact_index_path
from sase.core.rust import require_rust_binding

AGENT_ARTIFACT_INDEX_CHANGES_SINCE_WIRE_SCHEMA_VERSION = 1
AGENT_ARTIFACT_INDEX_CHANGE_QUERY_LIMIT = 257


@dataclass(frozen=True, slots=True)
class AgentArtifactIndexChangeCursor:
    """Position in one epoch of the content-only artifact-index change log."""

    epoch: str
    seq: int


@dataclass(frozen=True, slots=True)
class AgentArtifactIndexChanges:
    """Bounded changes read from the persistent agent artifact index."""

    cursor: AgentArtifactIndexChangeCursor
    artifact_dirs: tuple[Path, ...]
    deleted_dirs: tuple[Path, ...]
    dismissed_changed: bool
    overflow: bool


def _validate_wire_schema_version() -> None:
    actual = int(require_rust_binding("changes_since_wire_schema_version")())
    if actual != AGENT_ARTIFACT_INDEX_CHANGES_SINCE_WIRE_SCHEMA_VERSION:
        raise RuntimeError(
            "agent artifact index changes-since wire schema mismatch: "
            f"expected {AGENT_ARTIFACT_INDEX_CHANGES_SINCE_WIRE_SCHEMA_VERSION}, "
            f"got {actual}"
        )


def _wire_string_list(payload: Mapping[str, Any], key: str) -> tuple[Path, ...]:
    value = payload.get(key)
    if not isinstance(value, list) or any(not isinstance(item, str) for item in value):
        raise ValueError(f"invalid changes-since field {key!r}")
    return tuple(Path(item).expanduser() for item in value)


def query_agent_artifact_index_changes_since(
    cursor: AgentArtifactIndexChangeCursor | None,
    *,
    index_path: Path | str | None = None,
    limit: int = AGENT_ARTIFACT_INDEX_CHANGE_QUERY_LIMIT,
) -> AgentArtifactIndexChanges:
    """Read exact index changes after *cursor* through the required Rust binding.

    Passing ``None`` reads the current epoch and head. Consumers use that form
    after a Tier 1 load to anchor the next change query.
    """
    index = (
        Path(index_path).expanduser()
        if index_path is not None
        else default_agent_artifact_index_path()
    )
    start = cursor or AgentArtifactIndexChangeCursor(epoch="", seq=0)
    with agent_artifact_index_operation_lock():
        _validate_wire_schema_version()
        rust_query = require_rust_binding("changes_since")
        payload = rust_query(str(index), start.epoch, start.seq, int(limit))
    if not isinstance(payload, Mapping):
        raise ValueError("invalid changes-since response")
    schema_version = payload.get("schema_version")
    if type(schema_version) is not int:
        raise ValueError("invalid changes-since schema_version")
    if schema_version != AGENT_ARTIFACT_INDEX_CHANGES_SINCE_WIRE_SCHEMA_VERSION:
        raise RuntimeError(
            "agent artifact index changes-since response schema mismatch: "
            f"expected {AGENT_ARTIFACT_INDEX_CHANGES_SINCE_WIRE_SCHEMA_VERSION}, "
            f"got {schema_version}"
        )
    epoch = payload.get("epoch")
    head = payload.get("head")
    dismissed_changed = payload.get("dismissed_changed")
    overflow = payload.get("overflow")
    if not isinstance(epoch, str) or type(head) is not int or head < 0:
        raise ValueError("invalid changes-since cursor")
    if type(dismissed_changed) is not bool or type(overflow) is not bool:
        raise ValueError("invalid changes-since flags")
    return AgentArtifactIndexChanges(
        cursor=AgentArtifactIndexChangeCursor(epoch=epoch, seq=head),
        artifact_dirs=_wire_string_list(payload, "artifact_dirs"),
        deleted_dirs=_wire_string_list(payload, "deleted_dirs"),
        dismissed_changed=dismissed_changed,
        overflow=overflow,
    )


__all__ = [
    "AGENT_ARTIFACT_INDEX_CHANGE_QUERY_LIMIT",
    "AGENT_ARTIFACT_INDEX_CHANGES_SINCE_WIRE_SCHEMA_VERSION",
    "AgentArtifactIndexChangeCursor",
    "AgentArtifactIndexChanges",
    "query_agent_artifact_index_changes_since",
]
