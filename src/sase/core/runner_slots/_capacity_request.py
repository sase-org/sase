"""Build the machine view that core's capacity rules read."""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from typing import Any

from sase.core.agent_hold_identity import strip_hold_identity_scratch_fields

from ._admission_capacity_records import with_queue_capacity_alias


def capacity_request(
    records: Iterable[Mapping[str, Any]],
    *,
    effective_limit: float,
    now: str | None,
    deference_seconds_per_step: int,
    deference_max_seconds: int,
    candidate: Mapping[str, Any] | None,
    active_holds: Iterable[Mapping[str, Any]] | None,
    urgency: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Return core's view of the machine for already-projected record dicts.

    Every screen and every check gets its limits from this one view, so each
    agent that names an urgency level has the same limit everywhere.
    """
    from sase.macro.queue_directive import launch_feature_flag_keys

    records = list(records)
    if urgency is None and any(
        record.get("urgency_level") is not None
        for record in (*records, *(() if candidate is None else (candidate,)))
    ):
        from .urgency import display_urgency_state

        urgency = display_urgency_state()
    return {
        **({} if urgency is None else {"urgency": dict(urgency)}),
        "effective_limit": float(effective_limit),
        "records": [
            strip_hold_identity_scratch_fields(with_queue_capacity_alias(record))
            for record in records
        ],
        "holds": [dict(hold) for hold in active_holds or ()],
        "candidate": (
            None
            if candidate is None
            else strip_hold_identity_scratch_fields(
                with_queue_capacity_alias(candidate)
            )
        ),
        "now": now,
        "deference_seconds_per_step": int(deference_seconds_per_step),
        "deference_max_seconds": int(deference_max_seconds),
        "feature_flags": launch_feature_flag_keys(),
    }


__all__ = ["capacity_request"]
