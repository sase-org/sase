"""Resolve a multiplier or fraction to units at a machine limit.

Import this at the point of use: only a multiplier needs it, and the TUI's startup
imports :mod:`sase.macro.queue_directive`.
"""

from __future__ import annotations

import math

from sase.core.rust import require_rust_binding

from .queue_directive import QueueCapacityMultiplier, format_queue_capacity_multiplier


def queue_multiplier_units(multiplier: object, effective_limit: object) -> float | None:
    """Return the capacity units that a multiplier comes to at a machine limit.

    This is only the product, rounded up to a whole unit by the Rust core.
    Admission can still raise it to the agent's weight; see
    ``queue_admission_limit``. ``None`` when the multiplier is invalid or the
    limit is unknown or not above zero.
    """
    if isinstance(effective_limit, bool) or not isinstance(
        effective_limit, (int, float)
    ):
        return None
    limit = float(effective_limit)
    if not math.isfinite(limit) or limit <= 0.0:
        return None
    if format_queue_capacity_multiplier(multiplier) is None:
        return None
    units = require_rust_binding("resolve_queue_capacity_multiplier")(
        float(str(multiplier)), limit
    )
    return float(units) if isinstance(units, (int, float)) else None


def multiplier_capacity_preview(
    capacity: QueueCapacityMultiplier, machine_limit: float | None
) -> str | None:
    """Describe the scaled budget when this machine's limit is known."""
    units = queue_multiplier_units(capacity.value, machine_limit)
    if units is None or machine_limit is None:
        return None
    return (
        f"{capacity} of this machine's limit ({machine_limit:g}) = {units:g} units now"
    )
