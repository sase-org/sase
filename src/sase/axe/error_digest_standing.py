"""Durable standing-cause memory for axe error digests.

The standing state file lives beside the digest state in the axe state dir.
It holds the decider's next-state records plus the last processed interval
id (so a crash-recovery retry of the same interval stays a no-op). Reads
and writes run under the error lock; an unreadable file yields ``None`` so
the caller can fail toward notifying.
"""

from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Any

_logger = logging.getLogger(__name__)

STANDING_STATE_FILENAME = "error_digest_standing.json"
STANDING_STATE_SCHEMA_VERSION = 1


def _standing_state_path() -> Path:
    """Return the path of the digest standing-state file."""
    from sase.axe.state import axe_state_dir

    return axe_state_dir() / STANDING_STATE_FILENAME


def load_standing_state() -> dict[str, Any] | None:
    """Load the standing state, or ``None`` when missing or unreadable."""
    from sase.axe._state_scheduler_shared import hold_error_lock

    try:
        with hold_error_lock():
            path = _standing_state_path()
            try:
                text = path.read_text(encoding="utf-8")
            except FileNotFoundError:
                return {"records": [], "last_interval_id": None}
            except OSError as exc:
                _logger.warning("Could not read error-digest standing state: %s", exc)
                return None
            try:
                raw = json.loads(text)
            except ValueError as exc:
                _logger.warning("Could not parse error-digest standing state: %s", exc)
                return None
            return _normalize_state(raw)
    except Exception as exc:  # noqa: BLE001 - fail toward notifying
        _logger.warning("Could not load error-digest standing state: %s", exc)
        return None


def save_standing_state(
    records: list[dict[str, Any]], last_interval_id: str | None
) -> bool:
    """Persist the next standing state; ``False`` when the write failed."""
    from sase.axe._state_scheduler_shared import hold_error_lock
    from sase.core.atomic_json import write_json_value_atomic

    try:
        with hold_error_lock():
            write_json_value_atomic(
                _standing_state_path(),
                {
                    "schema_version": STANDING_STATE_SCHEMA_VERSION,
                    "records": [dict(record) for record in records],
                    "last_interval_id": last_interval_id,
                },
            )
    except Exception as exc:  # noqa: BLE001 - the notify already landed
        _logger.warning("Could not write error-digest standing state: %s", exc)
        return False
    return True


def _normalize_state(raw: Any) -> dict[str, Any] | None:
    if not isinstance(raw, dict):
        _logger.warning("Error-digest standing state is not an object")
        return None
    records = raw.get("records", [])
    if not isinstance(records, list) or not all(
        isinstance(record, dict) for record in records
    ):
        _logger.warning("Error-digest standing state records are not a list")
        return None
    last_interval_id = raw.get("last_interval_id")
    if last_interval_id is not None and not isinstance(last_interval_id, str):
        _logger.warning("Error-digest standing state interval id is not a str")
        return None
    return {
        "records": [dict(record) for record in records],
        "last_interval_id": last_interval_id,
    }


def groups_for_decider(record: dict[str, Any]) -> list[dict[str, Any]]:
    """Project one pending digest record's groups into decider input shape."""
    groups = record.get("groups")
    if not isinstance(groups, list):
        return []
    projected: list[dict[str, Any]] = []
    for group in groups:
        if not isinstance(group, dict):
            continue
        routine = group.get("routine")
        job = group.get("job")
        signature = group.get("signature")
        if not (
            isinstance(routine, str)
            and isinstance(job, str)
            and isinstance(signature, str)
        ):
            continue
        first_ts = group.get("first_ts")
        last_ts = group.get("last_ts")
        if not (isinstance(first_ts, str) and isinstance(last_ts, str)):
            continue
        try:
            count = int(group.get("count") or 0)
        except (TypeError, ValueError):
            continue
        projected.append(
            {
                "routine": routine,
                "job": job,
                "signature": signature,
                "count": count,
                "first_ts": first_ts,
                "last_ts": last_ts,
            }
        )
    return projected


def most_recent_dedup_key(
    prior: list[dict[str, Any]],
    repeating: list[Any],
) -> str | None:
    """Return the dedup key of the most recently announced repeating cause.

    Falls back to ``None`` when no repeating cause maps to a prior record.
    """
    from sase.core.time import parse_local

    wanted = set()
    for key in repeating:
        routine = getattr(key, "routine", None)
        job = getattr(key, "job", None)
        signature = getattr(key, "signature", None)
        if isinstance(routine, str) and isinstance(job, str):
            wanted.add((routine, job, signature if isinstance(signature, str) else ""))
    best_key: str | None = None
    best_when: Any = None
    for record in prior:
        if not isinstance(record, dict):
            continue
        triple = (
            record.get("routine"),
            record.get("job"),
            record.get("signature"),
        )
        if triple not in wanted:
            continue
        dedup_key = record.get("dedup_key")
        if not isinstance(dedup_key, str) or not dedup_key:
            continue
        announced_at = record.get("announced_at")
        when = parse_local(announced_at) if isinstance(announced_at, str) else None
        if when is None:
            if best_key is None:
                best_key = dedup_key
            continue
        if best_when is None or when > best_when:
            best_when = when
            best_key = dedup_key
    return best_key


def open_note_for(base_note: str, *, new_count: int, total_causes: int) -> str:
    """Mark an opening digest row with how many causes are new."""
    if total_causes <= 0 or new_count >= total_causes:
        return base_note
    return f"{base_note} ({new_count} new)"


def repeat_note_for(record: dict[str, Any]) -> str:
    """Render the one-line 'still failing' +1 note for a repeat interval."""
    total = record.get("total")
    try:
        total_count = int(total or 0)
    except (TypeError, ValueError):
        total_count = 0
    groups = record.get("groups")
    cause_count = len(groups) if isinstance(groups, list) else 0
    digest_name = record.get("digest_name")
    if isinstance(digest_name, str) and digest_name:
        return (
            f"still failing: {total_count} "
            f"{'error' if total_count == 1 else 'errors'} from "
            f"{cause_count} {'cause' if cause_count == 1 else 'causes'} "
            f"(see {digest_name})"
        )
    return (
        f"still failing: {total_count} "
        f"{'error' if total_count == 1 else 'errors'} from "
        f"{cause_count} {'cause' if cause_count == 1 else 'causes'}"
    )


__all__ = [
    "STANDING_STATE_FILENAME",
    "STANDING_STATE_SCHEMA_VERSION",
    "groups_for_decider",
    "load_standing_state",
    "most_recent_dedup_key",
    "open_note_for",
    "repeat_note_for",
    "save_standing_state",
]
