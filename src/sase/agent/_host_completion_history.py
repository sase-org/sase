"""Full-history reads of the agent artifact index."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

from sase.agent.names._lookup_artifacts import projects_root
from sase.core.agent_scan_facade import (
    default_agent_artifact_index_path,
    query_agent_artifact_index,
)
from sase.core.agent_scan_wire import AgentArtifactIndexQueryWire


def query_history_records(filters: Sequence[Mapping[str, Any]]) -> list[Any] | None:
    """The full history that matches any of *filters*; ``None`` when incomplete."""
    query = AgentArtifactIndexQueryWire(
        include_active=True,
        include_recent_completed=True,
        include_full_history=True,
        active_limit=None,
        recent_completed_limit=None,
        include_hidden=True,
        freshness="revalidate",
        candidate_filter=(
            dict(filters[0])
            if len(filters) == 1
            else {"kind": "any", "filters": [dict(item) for item in filters]}
        ),
    )
    try:
        scan = query_agent_artifact_index(
            default_agent_artifact_index_path(), projects_root(), query
        )
    except Exception:  # noqa: BLE001 - do not turn an index failure into success.
        return None
    return list(scan.records) if _snapshot_is_complete(scan) else None


def _snapshot_is_complete(scan: object) -> bool:
    completeness = getattr(scan, "index_completeness", None)
    stats = getattr(scan, "stats", None)
    if completeness is None or stats is None:
        return False
    return bool(
        completeness.complete_history
        and completeness.source_reconciled
        and not stats.json_decode_errors
        and not stats.os_errors
    )
