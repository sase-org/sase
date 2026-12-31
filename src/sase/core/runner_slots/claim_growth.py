"""Ask core whether a running turn may hold more units."""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from typing import Any

from sase.core.agent_hold_identity import apply_hold_identity_to_capacity_records
from sase.core.agent_scan_wire import AgentArtifactRecordWire
from sase.core.rust import require_rust_binding

from ._admission_capacity_records import capacity_record_from_scan
from ._admission_types import RecordLiveness
from ._capacity_request import capacity_request


def runner_claim_growth(
    records: Iterable[AgentArtifactRecordWire],
    is_live: RecordLiveness,
    *,
    artifact_dir: str,
    weight: float,
    effective_limit: float,
    now: str,
    deference_seconds_per_step: int,
    deference_max_seconds: int,
    active_holds: Iterable[Mapping[str, Any]],
) -> dict[str, Any]:
    """Return core's decision on growing a running turn's claim to *weight*."""
    scan_records = list(records)
    capacity_records = [
        capacity_record_from_scan(record, is_live) for record in scan_records
    ]
    apply_hold_identity_to_capacity_records(capacity_records, scan_records=scan_records)
    request = capacity_request(
        capacity_records,
        effective_limit=effective_limit,
        now=now,
        deference_seconds_per_step=deference_seconds_per_step,
        deference_max_seconds=deference_max_seconds,
        candidate=None,
        active_holds=active_holds,
    )
    return require_rust_binding("decide_claim_growth")(
        {"capacity": request, "artifact_dir": artifact_dir, "weight": float(weight)}
    )


__all__ = ["runner_claim_growth"]
