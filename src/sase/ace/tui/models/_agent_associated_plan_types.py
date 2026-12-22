"""Value types shared by associated-plan resolution modules."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

from sase.bead.model import TaskPlusOneEvidence
from sase.bead_type_presentation import BeadTypeValue
from sase.phase_size_presentation import PhaseSizeValue
from sase.sdd.plan_display import (
    AuthoredPlanTier as AuthoredPlanTier,
    PlanDisplay as AssociatedPlanSummary,
    PlanDisplayPhase as AssociatedPlanPhaseSummary,
    PlanDisplayTier as AssociatedPlanTier,
    PlanFileMetadata as PlanFileMetadata,
    PlanPhaseAvailability as AssociatedPlanPhaseAvailability,
)

AgentPlanRole = Literal["ordinary", "author", "phase", "task", "flag", "land"]
_InitialAgentPlanRole = Literal[
    "ordinary",
    "author",
    "phase",
    "land",
    "ambiguous",
]
PlanAssociationCacheKey = tuple[str, str, str | None, str | None, int]
PlanFileSignature = tuple[int, int]


@dataclass(frozen=True, slots=True)
class BeadSectionSummary:
    """One promoted task-type field, resolved off-thread for rendering."""

    label: str
    lines: tuple[str, ...]
    accent_color: str


@dataclass(frozen=True, slots=True)
class BeadSummary:
    """Immutable type-aware bead metadata consumed by the BEAD lane."""

    id: str
    phase_title: str | None
    description: str | None
    actual_plan_path: str | None
    display_plan_path: str | None
    plan_exists: bool
    plan_readable: bool
    epic_title: str | None
    size: PhaseSizeValue | None
    created_at: str = ""
    bead_type: BeadTypeValue = "phase"
    notes: str | None = None
    plus_one_evidence: tuple[TaskPlusOneEvidence, ...] = ()
    flag_key: str | None = None
    flag_remove_by_date: str | None = None
    flag_remove_by_release: str | None = None
    task_type: str = ""
    sections: tuple[BeadSectionSummary, ...] = ()

    @property
    def plus_one_count(self) -> int:
        """Return the derived corroboration count for task summaries."""

        return len(self.plus_one_evidence)

    @property
    def title(self) -> str | None:
        """Return the type-neutral title for the selected bead."""
        return self.phase_title


# Compatibility name retained for existing integrations and phase-focused tests.
PhaseBeadSummary = BeadSummary


@dataclass(frozen=True, slots=True)
class PlanDecisionSheetSnapshot:
    """Frozen decision sheet carried alongside a resolved PLAN.

    The sheet, decider identity, and file signatures are snapshotted when
    the plan is enriched off-thread so the render path can read the exact
    reviewed state with zero I/O. ``plan_sig`` covers the plan file itself
    and ``sibling_sig`` covers its frozen ``.plan-decisions.json`` sibling.
    """

    sheet: dict[str, Any] | None = None
    decided_by: str | None = None
    decided_via: str | None = None
    plan_sig: PlanFileSignature | None = None
    sibling_sig: PlanFileSignature | None = None


@dataclass(frozen=True, slots=True)
class AgentPlanEnrichment:
    """Independent BEAD and PLAN relationships for deferred enrichment.

    A phase row may carry both summaries: BEAD is anchored to its parent epic,
    while PLAN describes the plan authored by that phase agent. Every consumed
    path is retained so generic artifact discovery cannot duplicate either
    relationship.
    """

    role: AgentPlanRole
    phase_bead: BeadSummary | None
    associated_plan: AssociatedPlanSummary | None
    resolved_plan_paths: tuple[str, ...]
    plan_decision_sheet: PlanDecisionSheetSnapshot | None = None

    @property
    def resolved_plan_path(self) -> str | None:
        """Compatibility alias for callers that only handled one plan path."""
        return self.resolved_plan_paths[0] if self.resolved_plan_paths else None

    @property
    def bead_summary(self) -> BeadSummary | None:
        """Return the generalized bead summary."""
        return self.phase_bead


@dataclass(frozen=True, slots=True)
class PlanFileCacheEntry:
    signature: PlanFileSignature | None
    metadata: PlanFileMetadata
    expires_at: float | None = None


@dataclass(frozen=True, slots=True)
class ResolvedPlanAssociation:
    path: Path | None
    known_epic: bool = False
    role: Literal["phase", "task", "flag", "land"] | None = None
    plan_reference: str | None = None
    epic_bead_id: str | None = None
    phase_bead_id: str | None = None
    created_at: str = ""
    bead_summary: BeadSummary | None = None
    notes: str | None = None


def normalize_bead_notes(text: str | None) -> str | None:
    """Normalize persisted bead notes without flattening intentional lines."""
    if not text:
        return None
    normalized = text.replace("\r\n", "\n").replace("\r", "\n").strip()
    return normalized or None
