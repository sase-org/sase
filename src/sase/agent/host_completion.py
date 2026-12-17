"""Stable plugin API for host-owned agent completion facts."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

from sase.agent.names import find_named_agent
from sase.agent.names._lookup_artifacts import projects_root
from sase.core.agent_scan_facade import (
    default_agent_artifact_index_path,
    query_agent_artifact_index,
    scan_agent_artifact_dirs,
)
from sase.core.agent_scan_wire import AgentArtifactIndexQueryWire
from sase.core.agent_scan_wire_conversion import agent_scan_wire_to_json_dict
from sase.core.rust import require_rust_binding
from sase.plan_chain import agent_session_base

Verdict = Literal[
    "running", "needs_you", "settled", "finalizer_failed", "failed", "unknown"
]


# symvision: https://github.com/bobs-org/sase-bob.git
@dataclass(frozen=True, slots=True)
class HostCompletion:
    """One immutable host-completion observation for a named agent session."""

    verdict: Verdict
    outcome: str | None = None
    finalizer_status: str | None = None
    commits: tuple[str, ...] = ()
    artifacts: tuple[str, ...] = ()
    host: str | None = None
    model: str | None = None
    launched_at: str | None = None
    ended_at: float | None = None
    latest_turn: str | None = None


# symvision: https://github.com/bobs-org/sase-bob.git
def lookup(name: str) -> HostCompletion | None:
    """Return the host verdict for *name*, or ``None`` when it is not present.

    The artifact index provides the full session history. If the name lookup,
    history query, or any relevant artifact record is unreadable or
    incomplete, return an ``unknown`` verdict. In particular, an incomplete
    session history can never produce an optimistic ``settled`` result.
    """

    if not isinstance(name, str) or not name.strip():
        return None
    try:
        named = find_named_agent(name.strip(), include_dead=True)
    except Exception:  # noqa: BLE001 - this public API degrades to unknown.
        return _unknown()
    if named is None:
        return None

    root = projects_root()
    try:
        root_scan = scan_agent_artifact_dirs(root, [named.artifacts_dir])
    except Exception:  # noqa: BLE001 - unreadable host records are unknown.
        return _unknown()
    if (
        root_scan.stats.json_decode_errors
        or root_scan.stats.os_errors
        or len(root_scan.records) != 1
    ):
        return _unknown()

    root_record = root_scan.records[0]
    meta = root_record.agent_meta
    if meta is None:
        return _unknown()
    session_name = (
        meta.agent_session
        or (
            agent_session_base(meta.name, agent_clan=meta.agent_clan)
            if meta.name
            else None
        )
        or meta.name
        or named.name
    )

    query = AgentArtifactIndexQueryWire(
        include_active=True,
        include_recent_completed=True,
        include_full_history=True,
        active_limit=None,
        recent_completed_limit=None,
        include_hidden=True,
        freshness="revalidate",
        candidate_filter={
            "kind": "all",
            "filters": [
                {
                    "kind": "equals",
                    "field": "project",
                    "value": root_record.project_name,
                },
                {
                    "kind": "any",
                    "filters": [
                        {
                            "kind": "equals",
                            "field": "agent_name",
                            "value": session_name,
                        },
                        {
                            "kind": "equals",
                            "field": "agent_session",
                            "value": session_name,
                        },
                        {
                            "kind": "contains",
                            "field": "agent_name",
                            "value": session_name,
                        },
                    ],
                },
            ],
        },
    )
    try:
        session_scan = query_agent_artifact_index(
            default_agent_artifact_index_path(), root, query
        )
    except Exception:  # noqa: BLE001 - do not turn an index failure into success.
        return _unknown()
    completeness = session_scan.index_completeness
    if (
        completeness is None
        or not completeness.complete_history
        or not completeness.source_reconciled
        or session_scan.stats.json_decode_errors
        or session_scan.stats.os_errors
    ):
        return _unknown()

    records = [
        record
        for record in session_scan.records
        if record.agent_meta is not None
        and (
            record.agent_meta.name == session_name
            or record.agent_meta.agent_session == session_name
            or (
                record.agent_meta.name is not None
                and agent_session_base(
                    record.agent_meta.name,
                    agent_clan=record.agent_meta.agent_clan,
                )
                == session_name
            )
        )
    ]
    if not any(record.artifact_dir == root_record.artifact_dir for record in records):
        records.append(root_record)
    if not records:
        return _unknown()

    try:
        binding = require_rust_binding("host_completion_verdict")
        payload = binding(
            _rust_compatible_records(agent_scan_wire_to_json_dict(records))
        )
    except Exception:  # noqa: BLE001 - Rust/API skew or unreadable data is unknown.
        return _unknown()
    if not isinstance(payload, dict):
        return _unknown()
    verdict = payload.get("verdict")
    if verdict not in {
        "running",
        "needs_you",
        "settled",
        "finalizer_failed",
        "failed",
        "unknown",
    }:
        return _unknown()
    return HostCompletion(
        verdict=verdict,
        outcome=_optional_str(payload.get("outcome")),
        finalizer_status=_optional_str(payload.get("finalizer_status")),
        commits=_string_tuple(payload.get("commits")),
        artifacts=_string_tuple(payload.get("artifacts")),
        host=_optional_str(payload.get("host")),
        model=_optional_str(payload.get("model")),
        launched_at=_optional_str(payload.get("launched_at")),
        ended_at=(
            payload.get("ended_at")
            if isinstance(payload.get("ended_at"), int | float)
            and not isinstance(payload.get("ended_at"), bool)
            else None
        ),
        latest_turn=_optional_str(payload.get("latest_turn")),
    )


def _rust_compatible_records(payload: object) -> object:
    """Drop Python-only alias duplicates the Rust wire rejects.

    Python dual-writes ``patch_name``/``changespec_name`` and
    ``commit_patch_name``/``commit_changespec_name``; Rust models each pair
    as one field with an alias, so sending both keys is a serde
    duplicate-field error. Keep the canonical Rust field, carrying the alias
    value forward when only it is set.
    """

    if not isinstance(payload, list):
        return payload
    for record in payload:
        if not isinstance(record, dict):
            continue
        meta = record.get("agent_meta")
        if not isinstance(meta, dict):
            continue
        patch = meta.pop("patch_name", None)
        if not meta.get("changespec_name") and isinstance(patch, str) and patch:
            meta["changespec_name"] = patch
        commit_patch = meta.pop("commit_patch_name", None)
        if (
            not meta.get("commit_changespec_name")
            and isinstance(commit_patch, str)
            and commit_patch
        ):
            meta["commit_changespec_name"] = commit_patch
    return payload


def _unknown() -> HostCompletion:
    return HostCompletion(verdict="unknown")


def _optional_str(value: object) -> str | None:
    return value if isinstance(value, str) and value else None


def _string_tuple(value: object) -> tuple[str, ...]:
    if not isinstance(value, list):
        return ()
    return tuple(item for item in value if isinstance(item, str) and item)


__all__ = ["HostCompletion", "Verdict", "lookup"]
