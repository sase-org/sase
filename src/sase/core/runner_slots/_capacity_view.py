"""Shared capacity view model for ``sase agent load`` and the TUI inspector.

This module is deliberately dependency-free (stdlib only, no Textual, no
Rich): it projects a :class:`MachineCapacityReport` plus an optional
``running_nodes`` count into typed, render-ready sections. The CLI renders
them with Rich; the capacity inspector modal renders the same sections.
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import TYPE_CHECKING, Literal

if TYPE_CHECKING:
    from ._capacity_queue_lanes import CapacityQueueLane

CAPACITY_REPORT_STALE_AFTER_SECONDS = 25.0
CAPACITY_OVERRIDE_WARNING_AFTER_SECONDS = 14 * 24 * 3600
_DEFAULT_AGENT_ROOM_ABS_TOL = 1e-9

CapacityTone = Literal["ok", "tight", "full", "over", "blocked", "unknown"]
CapacityGaugeKind = Literal["used", "over", "free", "unknown", "gap", "limit", "beyond"]
CapacityIdleTier = Literal["attention", "waiting", "inactive"]
CapacityQueueTone = Literal[
    "ready", "capacity", "held", "deferred", "never_fits", "other"
]


@dataclass(frozen=True)
class CapacityModelIdentity:
    """Recorded model facts for one capacity row.

    ``None`` on a row means unknown (an LLM row with no usable model); a
    non-LLM turn (monitor or gate) carries no identity and names its ``role``
    instead. ``qualified`` marks a slug recorded under two or more providers;
    ``planned`` marks a queued identity whose selection may change before
    admission.
    """

    model: str
    provider: str | None = None
    effort: str | None = None
    alias: str | None = None
    advisory_severity: str | None = None
    qualified: bool = False
    planned: bool = False

    @property
    def slug(self) -> str:
        """Return the display slug, provider-qualified on collision."""
        if self.qualified and self.provider:
            return f"{self.provider}/{self.model}"
        return self.model


@dataclass(frozen=True)
class CapacityHoldingRow:
    """One charged claim, shown once even when several records share it."""

    name: str
    kind: str
    charged_weight: float
    weight_source: str
    since: str | None
    authored_budget: int | None
    owner_key: str
    artifact_dir: str
    project_key: str = ""
    running_seconds: float | None = None
    rider_names: tuple[str, ...] = ()
    model: CapacityModelIdentity | None = None
    role: str | None = None


@dataclass(frozen=True)
class CapacityRiderRow:
    """A live record riding a claim charged through another member."""

    name: str
    holder_name: str
    owner_key: str
    artifact_dir: str
    holder_artifact_dir: str = ""
    project_key: str = ""
    running_seconds: float | None = None
    model: CapacityModelIdentity | None = None
    role: str | None = None


@dataclass(frozen=True)
class CapacityIdleGroup:
    """Live records holding nothing, grouped by why they hold nothing."""

    reason_code: str
    reason_label: str
    count: int
    members: tuple[str, ...]
    member_artifact_dirs: tuple[str, ...] = ()
    tier: CapacityIdleTier = "waiting"
    explanation: str = ""
    member_models: tuple[CapacityModelIdentity | None, ...] = ()
    member_roles: tuple[str | None, ...] = ()


@dataclass(frozen=True)
class CapacityQueuedRow:
    """One capacity waiter with the real blocker admission reports."""

    name: str
    queue_position: int
    requested_weight: float
    admission_limit: float
    blocker: str
    eligible: bool
    slot_requested_at: str | None
    artifact_dir: str = ""
    project_key: str = ""
    waiting_seconds: float | None = None
    tone: CapacityQueueTone = "capacity"
    blockers: tuple[str, ...] = ()
    model: CapacityModelIdentity | None = None
    role: str | None = None
    kind: str = "default"


@dataclass(frozen=True)
class CapacityVerdict:
    """Plain-English restatement of what the report already proves."""

    tone: CapacityTone
    title: str
    detail: str | None


@dataclass(frozen=True)
class CapacityLimitInfo:
    """Effective limit plus the override/config provenance behind it."""

    effective: float
    configured: float | None
    override_source: str | None
    override_created_at: float | None
    override_expires_at: float | None
    override_age_seconds: float | None
    override_long_lived: bool


@dataclass(frozen=True)
class CapacityGaugeCell:
    """One character of the capacity gauge, with kind and optional owner."""

    char: str
    kind: CapacityGaugeKind
    owner: int | None


@dataclass(frozen=True)
class MachineCapacityView:
    """Render-ready projection of one :class:`MachineCapacityReport`."""

    headline: str
    limit_line: str
    snapshot_line: str
    running_line: str | None
    over_limit_note: str | None
    riders: tuple[CapacityRiderRow, ...]
    total_charged: float
    queued: tuple[CapacityQueuedRow, ...]
    diagnostics: tuple[str, ...]
    admission_blocked: bool
    accounting_unavailable: bool
    occupied: float = 0.0
    limit: float = 0.0
    free: float = 0.0
    verdict: CapacityVerdict | None = None
    limit_info: CapacityLimitInfo | None = None
    computed_at: float = 0.0
    scan_age_seconds: float = 0.0
    scan_current: bool = True
    charged: tuple[CapacityHoldingRow, ...] = ()
    zero_weight: tuple[CapacityHoldingRow, ...] = ()
    attention_groups: tuple[CapacityIdleGroup, ...] = ()
    waiting_groups: tuple[CapacityIdleGroup, ...] = ()
    inactive_groups: tuple[CapacityIdleGroup, ...] = ()
    # Display-derived TUI counts, never inferred from claims. ``None`` when the
    # caller (the CLI) supplies no visible roster.
    running_nodes: int | None = None
    monitoring_nodes: int | None = None
    # Counted from the raw waiters: ``queued`` rows drop the authored fields.
    queue_lanes: tuple[CapacityQueueLane, ...] = ()


def default_agent_room(free: float) -> int:
    """Return whole default-weight agents that fit in *free* units.

    Applies a small float tolerance so sums like ``2.9999999999`` count as
    ``3`` instead of ``2``. Never returns a negative number.
    """
    if not math.isfinite(free) or free <= _DEFAULT_AGENT_ROOM_ABS_TOL:
        return 0
    return max(0, math.floor(free + _DEFAULT_AGENT_ROOM_ABS_TOL))


def format_capacity_duration(seconds: float | None) -> str:
    """Format a relative age at minute granularity after the first minute."""
    if seconds is None:
        return "—"
    remaining = max(0.0, float(seconds))
    if remaining < 60.0:
        return f"{int(remaining)}s"
    if remaining < 3600.0:
        return f"{int(remaining // 60.0)}m"
    if remaining < 86400.0:
        hours = int(remaining // 3600.0)
        minutes = int((remaining % 3600.0) // 60.0)
        return f"{hours}h{minutes:02d}m"
    days = int(remaining // 86400.0)
    hours = int((remaining % 86400.0) // 3600.0)
    return f"{days}d{hours:02d}h"


def capacity_view(
    report: object,
    *,
    running_nodes: int | None = None,
    monitoring_nodes: int | None = None,
    now: float | None = None,
) -> MachineCapacityView:
    """Project *report* into typed display sections.

    *report* is a :class:`MachineCapacityReport` (duck-typed so tests can
    pass doubles). *running_nodes* is the TUI's live running count and
    *monitoring_nodes* the agents it splits out as waiting on a live monitor;
    the CLI passes ``None`` and the running line is omitted. *now* defaults to
    the report's ``computed_at`` so snapshot ages stay deterministic.
    """
    from ._capacity_view_rows import project_capacity_view

    return project_capacity_view(
        report,
        running_nodes=running_nodes,
        monitoring_nodes=monitoring_nodes,
        now=now,
    )


__all__ = [
    "CAPACITY_OVERRIDE_WARNING_AFTER_SECONDS",
    "CAPACITY_REPORT_STALE_AFTER_SECONDS",
    "CapacityGaugeCell",
    "CapacityHoldingRow",
    "CapacityIdleGroup",
    "CapacityLimitInfo",
    "CapacityModelIdentity",
    "CapacityQueuedRow",
    "CapacityRiderRow",
    "CapacityTone",
    "CapacityVerdict",
    "MachineCapacityView",
    "capacity_view",
    "default_agent_room",
    "format_capacity_duration",
]
