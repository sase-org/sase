"""Host-completion records shared by the lookup, verdict, and research modules."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Literal

Verdict = Literal[
    "running", "needs_you", "settled", "finalizer_failed", "failed", "unknown"
]
Recovery = Literal["pending", "active", "none", "unknown"]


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
    waiting: bool = False
    pending_gate_id: str | None = None
    pending_notification_id: str | None = None
    pending_gate_kind: str | None = None
    recovery: Recovery | None = None


@dataclass(frozen=True, slots=True)
class ResearchReportRecord:
    """One durable explicit canonical research report owned by an agent."""

    artifact_id: str
    ref: str
    label: str
    agent_name: str
    source_path: str | None = None


@dataclass(frozen=True, slots=True)
class ResearchClanStatus:
    """Summary completion and canonical-report state for one research clan."""

    clan: str
    lead_name: str
    lead: HostCompletion | None = None
    linker_name: str | None = None
    linker: HostCompletion | None = None
    researchers: dict[str, HostCompletion] = field(default_factory=dict)
    canonical_report: ResearchReportRecord | None = None


def unknown_completion() -> HostCompletion:
    return HostCompletion(verdict="unknown")


def optional_str(value: object) -> str | None:
    return value if isinstance(value, str) and value else None
