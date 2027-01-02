"""Public data model for gateless ``sase plan approve`` runs."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal

from sase.plan_placement import CoderPlacement, PlacementMode

if TYPE_CHECKING:
    from sase.main.plan_direct_approval_recovery import CoderRecovery, PriorCoder
    from sase.main.plan_pending_diagnosis import PlanGateHistory

DirectApprovalKind = Literal["tale", "commit", "approve", "epic", "legend"]
DirectApprovalLocation = Literal["scratch", "proposal", "committed"]
RetiredGateState = Literal["orphaned", "expired"]


@dataclass(frozen=True)
class BeadWorkBinding:
    """What ``sase bead work`` settled before it asks for a tale's coder.

    The task bead is checked and open, so the coder starts on exactly that bead,
    even when an earlier coder finished its work on the plan.
    """

    bead_id: str
    source: Path
    """The plan whose approval history counts: the proposal, when there is one."""
    approved: bool = False
    plan_file: Path | None = None
    """The approved copy, which the coder, its model and its answers come from."""
    recovery: CoderRecovery | None = None
    """The approval, when only the plan archive knows about it."""
    receipt_is_foreign: bool = False
    """The receipt at this plan's place belongs to another plan. Leave it alone."""
    earlier_agents: tuple[str, ...] = ()
    """Agents that already worked on the bead, for the coder to know about."""
    close_event: str | None = None
    before_spawn: Callable[[], None] | None = None
    """Runs before each attempt to start the coder, and raises to stop them all."""

    @property
    def content(self) -> Path:
        return self.plan_file or self.source


@dataclass(frozen=True)
class DirectApprovalRequest:
    selector: str
    kind: DirectApprovalKind | None = None
    kind_explicit: bool = False
    coder_model: str | None = None
    coder_prompt: str | None = None
    wait: object = None
    urgency: int | None = None
    project: str | None = None
    cwd: Path | None = None
    decide: tuple[str, ...] = ()
    bead_work: BeadWorkBinding | None = None


@dataclass(frozen=True)
class RetiredGate:
    notification_id: str
    state: RetiredGateState
    bundle_path: Path | None = None
    action_data: dict[str, str] | None = None


@dataclass(frozen=True)
class DirectApprovalPlan:
    request: DirectApprovalRequest
    kind: DirectApprovalKind
    source_path: Path
    location: DirectApprovalLocation
    name: str
    title: str | None
    size: str | None
    project: str
    project_tag: str
    planner: str | None
    gate: RetiredGate | None
    placement: CoderPlacement
    model_directive: str
    bead: str | None = None
    predicted_plan_ref: str = ""
    coder_prompt_preview: str = ""
    recovery: CoderRecovery | None = None
    decide_values: dict[str, Any] = field(default_factory=dict)
    decide_rows: tuple[dict[str, Any], ...] = ()
    decide_sheet: dict[str, Any] | None = None
    decide_definitions: tuple[dict[str, Any], ...] = ()


@dataclass(frozen=True)
class DirectApprovalRefusal:
    code: str
    header: str
    detail_lines: tuple[str, ...] = ()
    hints: tuple[str, ...] = ()
    running: PriorCoder | None = None
    """The coder that is why nothing starts, when there is one."""


class DirectApprovalRefused(Exception):
    def __init__(self, refusal: DirectApprovalRefusal) -> None:
        super().__init__(refusal.header)
        self.refusal = refusal


__all__ = [
    "BeadWorkBinding",
    "CoderPlacement",
    "DirectApprovalKind",
    "DirectApprovalLocation",
    "DirectApprovalPlan",
    "DirectApprovalRefusal",
    "DirectApprovalRefused",
    "DirectApprovalRequest",
    "PlacementMode",
    "RetiredGate",
    "RetiredGateState",
]
