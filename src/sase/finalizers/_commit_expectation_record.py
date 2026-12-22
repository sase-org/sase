"""The persisted commit-expectation record and the value helpers it shares.

One ``commit_expectation_status.json`` holds the core status wire dict plus a
``settlement`` block naming the project, assignment, and turns it covers.
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

from sase.finalizers.commit_expectation_core import (
    CommitExpectationStatus,
    commit_expectation_status_from_dict,
)

COMMIT_EXPECTATION_STATUS_FILENAME = "commit_expectation_status.json"
SETTLEMENT_FIELD = "settlement"
SETTLEMENT_SCHEMA_VERSION = 1


@dataclass(frozen=True)
class CommitExpectationRecord:
    """One persisted settlement: the core status plus its host bookkeeping."""

    status: CommitExpectationStatus
    assignment_id: str | None
    project: str | None
    terminal: str | None
    terminal_cause: str | None
    settled_at: str | None
    turn_artifacts_dirs: tuple[str, ...]
    assigned_bead_id: str | None
    diagnostics: tuple[str, ...]


def read_commit_expectation_record(
    artifacts_dir: str | Path,
) -> CommitExpectationRecord | None:
    """Return the persisted record for *artifacts_dir*, or ``None``.

    A missing, unreadable, or malformed record reads as ``None`` so every
    surface falls back to today's rendering.
    """
    try:
        payload = json.loads(
            (Path(artifacts_dir) / COMMIT_EXPECTATION_STATUS_FILENAME).read_text(
                encoding="utf-8"
            )
        )
    except (OSError, ValueError, UnicodeDecodeError):
        return None
    return commit_expectation_record_from_payload(payload)


def commit_expectation_record_from_payload(
    payload: object,
) -> CommitExpectationRecord | None:
    """Rehydrate an already-parsed ``commit_expectation_status.json`` payload.

    Lets callers that own a cached JSON reader (the TUI's artifact-file
    cache) skip a second disk read. A malformed payload reads as ``None``.
    """
    if not isinstance(payload, Mapping):
        return None
    settlement = payload.get(SETTLEMENT_FIELD)
    block = settlement if isinstance(settlement, Mapping) else {}
    try:
        status = commit_expectation_status_from_dict(
            {key: value for key, value in payload.items() if key != SETTLEMENT_FIELD}
        )
    except (ValueError, KeyError, TypeError):
        return None
    return CommitExpectationRecord(
        status=status,
        assignment_id=str_or_none(block.get("assignment_id")),
        project=str_or_none(block.get("project")),
        terminal=str_or_none(block.get("terminal")),
        terminal_cause=str_or_none(block.get("terminal_cause")),
        settled_at=str_or_none(block.get("settled_at")),
        turn_artifacts_dirs=str_tuple(block.get("turn_artifacts_dirs")),
        assigned_bead_id=str_or_none(block.get("assigned_bead_id")),
        diagnostics=str_tuple(block.get("diagnostics")),
    )


def now_iso() -> str:
    return datetime.now(UTC).isoformat().replace("+00:00", "Z")


def str_or_none(value: object) -> str | None:
    if isinstance(value, str) and value.strip():
        return value.strip()
    return None


def str_tuple(value: object) -> tuple[str, ...]:
    if not isinstance(value, list):
        return ()
    return tuple(item for item in value if isinstance(item, str) and item)
