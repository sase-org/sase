"""Type definitions for agent notification actions."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from sase.macro.queue_directive import QueueCapacity
    from sase.notifications import Notification

    from ...modals.plan_approval_modal import PlanApprovalChoice
    from ...models.agent import AgentType


@dataclass
class PlanFeedbackContext:
    """Context stored while the user writes plan feedback via PromptInputBar."""

    notification_id: str
    response_path: Path
    agent_identity: tuple[AgentType, str, str | None] | None
    plan_file: str
    notification: Notification | None = None
    carries: tuple[str, ...] = ()
    decision_inputs: dict[str, dict[str, object]] | None = None
    review_revision: int | None = None


@dataclass
class ApprovePromptContext:
    """Context stored while the user edits the coder prompt via PromptInputBar."""

    notification: Notification
    plan_file: str
    commit_plan: bool
    run_coder: bool
    current_prompt: str
    coder_model: str | None = None
    wait_spec: str | None = None
    capacity: QueueCapacity | None = None
    weight: float | None = None
    urgency: int | None = None
    choice: PlanApprovalChoice | None = None
