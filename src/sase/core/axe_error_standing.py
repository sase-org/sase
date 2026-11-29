"""Thin facade over the Rust axe error-digest standing-cause decider.

The Rust core owns the standing policy (hourly repeat vs. fresh row,
quiet-gap memory, and the 24-hour re-announce window). Python owns the
durable standing state file beside the digest state in the axe state dir
and the notification create/+1 calls in ``senders.notify_axe_error_digest``.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from sase.core.rust import require_rust_binding


def _wire_schema_version() -> int:
    """Return the axe error-group wire schema version from ``sase_core_rs``."""
    return int(require_rust_binding("axe_error_wire_schema_version")())


STANDING_ACTION_OPEN = "open"
STANDING_ACTION_REPEAT = "repeat"

_STANDING_ACTIONS = frozenset({STANDING_ACTION_OPEN, STANDING_ACTION_REPEAT})

#: Quiet window: a cause seen within this many seconds of its last sighting
#: is still the same standing cause instead of a new one.
QUIET_GAP_SECONDS = 3 * 3600

#: A cause that keeps failing opens one fresh row per 24 hours, even after
#: a dismissal (``decisions:digest_reminder`` = daily).
REANNOUNCE_AFTER_SECONDS = 86400


@dataclass(frozen=True)
class _CauseKey:
    """One ``(routine, job, signature)`` standing-cause key."""

    routine: str
    job: str
    signature: str


@dataclass(frozen=True)
class StandingDecision:
    """The standing decision for one digest interval plus the next memory."""

    action: str
    new_causes: tuple[_CauseKey, ...]
    repeating: tuple[_CauseKey, ...]
    dropped: tuple[_CauseKey, ...]
    next_state: tuple[Mapping[str, Any], ...]


def _parse_key(raw: Any) -> _CauseKey:
    if not isinstance(raw, dict):
        raise RuntimeError("sase_core_rs standing cause key is not a dict")
    for field in ("routine", "job", "signature"):
        value = raw.get(field)
        if not isinstance(value, str) or not value:
            raise RuntimeError(
                f"sase_core_rs standing cause key field {field!r} is not a "
                "non-empty string"
            )
    return _CauseKey(
        routine=str(raw["routine"]),
        job=str(raw["job"]),
        signature=str(raw["signature"]),
    )


def decide_digest_standing(
    groups: Sequence[Mapping[str, Any]],
    prior: Sequence[Mapping[str, Any]],
    *,
    now: str,
    new_dedup_key: str,
    quiet_gap_seconds: int = QUIET_GAP_SECONDS,
    reannounce_after_seconds: int = REANNOUNCE_AFTER_SECONDS,
) -> StandingDecision:
    """Decide whether one digest interval opens a fresh row or repeats.

    *groups* are this interval's per-cause summaries (``routine``, ``job``,
    ``signature``, ``count``, ``first_ts``, ``last_ts``); *prior* is the
    stored standing state. Returns the action plus the next memory state.
    """
    binding = require_rust_binding("decide_axe_error_digest_standing")
    raw = binding(
        {
            "schema_version": _wire_schema_version(),
            "now": now,
            "groups": [dict(group) for group in groups],
            "prior": [dict(record) for record in prior],
            "quiet_gap_seconds": int(quiet_gap_seconds),
            "reannounce_after_seconds": int(reannounce_after_seconds),
            "new_dedup_key": new_dedup_key,
        }
    )
    if not isinstance(raw, dict):
        raise RuntimeError("sase_core_rs returned a non-dict standing decision")
    if raw.get("schema_version") != _wire_schema_version():
        raise RuntimeError(
            f"sase_core_rs axe error wire is stale: {raw.get('schema_version')}"
        )
    action = raw.get("action")
    if not isinstance(action, str) or action not in _STANDING_ACTIONS:
        raise RuntimeError(
            f"sase_core_rs returned an unknown standing action: {action!r}"
        )
    next_state = raw.get("next_state")
    if not isinstance(next_state, list) or not all(
        isinstance(record, dict) for record in next_state
    ):
        raise RuntimeError("sase_core_rs standing next_state is not a list")
    return StandingDecision(
        action=action,
        new_causes=tuple(_parse_key(item) for item in raw.get("new_causes") or []),
        repeating=tuple(_parse_key(item) for item in raw.get("repeating") or []),
        dropped=tuple(_parse_key(item) for item in raw.get("dropped") or []),
        next_state=tuple(dict(record) for record in next_state),
    )


__all__ = [
    "QUIET_GAP_SECONDS",
    "REANNOUNCE_AFTER_SECONDS",
    "STANDING_ACTION_OPEN",
    "STANDING_ACTION_REPEAT",
    "StandingDecision",
    "decide_digest_standing",
]
