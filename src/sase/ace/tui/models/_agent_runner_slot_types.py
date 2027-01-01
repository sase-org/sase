"""Immutable display values and formatting for runner-slot presentation."""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from sase.config.runner_limit_override import EffectiveRunnerLimitSnapshot
from sase.core.runner_slots import DEFAULT_QUEUE_WEIGHT

from .agent import AgentType

if TYPE_CHECKING:
    from sase.core.runner_slots import CapacityQueueLane


@dataclass(frozen=True, slots=True)
class RunnerQueueEntry:
    identity: tuple[AgentType, str, str | None]
    presented_name: str
    threshold: int | None
    wait_runners_explicit: bool
    priority: int
    slot_requested_at: str | None
    status: str
    requested_weight: float = DEFAULT_QUEUE_WEIGHT
    requested_weight_explicit: bool = False
    occupied_capacity: float | None = None
    admission_limit: float | None = None
    eligible: bool = False
    blockers: tuple[dict[str, Any], ...] = ()
    parked: bool = False
    capacity_multiplier: float | None = None
    # Rust's own answers. ``None`` means the snapshot did not say, which is
    # never the same as zero units or first place.
    capacity_shortfall: float | None = None
    queue_position: int | None = None


@dataclass(frozen=True)
class RunnerCapacityHolder:
    label: str
    weight: float
    kind: str | None = None
    claim_owner_key: str | None = None


@dataclass(frozen=True)
class RunnerCapacitySnapshot:
    effective_limit: float = 0.0
    slots_in_use: int = 0
    queued_count: int = 0
    queue: tuple[RunnerQueueEntry, ...] = ()
    occupied_capacity: float | None = None
    holders: tuple[RunnerCapacityHolder, ...] = field(default=(), compare=False)
    source: str = "estimate"
    report_age_seconds: float | None = field(default=None, compare=False)
    accounting_valid: bool | None = field(default=None, compare=False)
    accounting_available: bool | None = field(default=None, compare=False)
    known_occupied_capacity: float | None = field(default=None, compare=False)
    over_limit: bool | None = field(default=None, compare=False)
    scan_current: bool | None = field(default=None, compare=False)
    claim_owner_keys: tuple[str, ...] = field(default=(), compare=False)
    claim_artifact_dirs: tuple[str, ...] = field(default=(), compare=False)
    limit_provenance: EffectiveRunnerLimitSnapshot | None = field(
        default=None, compare=False
    )
    # Splits ``queued_count`` by budget, including waiters whose row is not in
    # ``queue`` because it has not loaded yet.
    queue_lanes: tuple[CapacityQueueLane, ...] = ()
    # Waiters that something other than queue order or priority deference stops,
    # counted before unloaded rows are skipped. ``None`` when nothing judged them.
    blocked_count: int | None = None


def format_capacity_value(value: object, *, minimum_decimal: bool = True) -> str:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return "—"
    number = float(value)
    if not math.isfinite(number):
        return "—"
    absolute = abs(number)
    text = (
        f"{number:.6g}"
        if number != 0.0 and (absolute >= 1e9 or absolute < 1e-6)
        else f"{number:.12f}".rstrip("0").rstrip(".")
    )
    if text in {"", "-0"}:
        text = "0"
    if minimum_decimal and "e" not in text and "E" not in text and "." not in text:
        text += ".0"
    return text


def format_scaled_capacity(units: float | None) -> str:
    """Return units worked out from the machine limit: ``24*``, or ``?`` if unknown."""
    if units is None:
        return "?"
    return f"{format_capacity_value(units, minimum_decimal=False)}*"


def format_queue_weight_badge_value(
    value: object, *, explicit: bool = False
) -> str | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    weight = float(value)
    if not math.isfinite(weight):
        return None
    if weight == 0.0:
        return "0" if explicit else None
    if weight < 0.0 or math.isclose(
        weight, DEFAULT_QUEUE_WEIGHT, rel_tol=0.0, abs_tol=1e-9
    ):
        return None
    return format_capacity_value(weight, minimum_decimal=False)
