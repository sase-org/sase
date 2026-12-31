"""Data models for deterministic bead-work owner cleanup."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Literal


type CleanupAction = Literal["BLOCKED", "PRESERVE", "KILL", "REMOVE", "RELEASE"]
type TaskSlotRole = Literal["", "worker", "swarm", "former"]


@dataclass(frozen=True)
class TaskLaunch:
    """The shape one task bead launches in: one worker, or the swarm *clan*."""

    task_id: str
    clan: str = ""
    #: Planned task swarms resume failed or missing members independently.
    swarm_owner: str | None = None


@dataclass(frozen=True)
class BeadWorkSlot:
    """One logical bead-work owner name that may block a relaunch segment."""

    slot_id: str
    owner_name: str
    expected_bead_id: str
    launch_name: str | None
    allow_populated_clan_skip: bool = False
    allowed_bead_assignees: tuple[str, ...] = ()
    #: Set for a task launch only, on the slots whose owner may have run the task
    #: in another shape. See ``_cli_work_cleanup_targets_task``.
    task_role: TaskSlotRole = ""


@dataclass(frozen=True)
class CleanupTarget:
    """One existing owner or reservation affected by forced name reuse."""

    name: str
    action: CleanupAction
    current_state: str
    detail: str
    expected_bead_id: str = ""
    slot_id: str = ""
    artifacts_dir: str = ""
    generation: str = ""
    #: This owner is held for recovery: by an active hijack, or by a restart that
    #: is bringing it back.
    held: bool = False
    #: This owner runs the same task in another shape, so nothing may launch.
    other_form: bool = False
    #: What this target's metadata said about its owner when a task launch chose
    #: it. The wipe needs the same facts again.
    evidence: str = ""
    #: This target goes with the rest of its session or clan. The bead's assignee
    #: was checked for that whole group, and none of it may be waiting.
    whole_group: bool = False
    #: The stored copy of a dismissed agent, when that is all there is of it.
    bundle_path: str = ""
    #: Dismissed copies of earlier runs under this name. They go with the name.
    stored_copies: tuple[str, ...] = ()

    @property
    def destructive(self) -> bool:
        return self.action in {"KILL", "REMOVE", "RELEASE"}

    @property
    def preserved(self) -> bool:
        return self.action == "PRESERVE"

    @property
    def blocked(self) -> bool:
        return self.action == "BLOCKED"


@dataclass(frozen=True)
class NotStarted:
    """One agent that a launch left out."""

    agent_name: str
    bead_id: str
    reason: str
    #: Something is wrong with this one. The others only wait for such an agent.
    is_cause: bool = False


@dataclass(frozen=True)
class BeadWorkLaunchSelection:
    """Immutable cleanup and replacement decision for one bead-work retry."""

    slots: tuple[BeadWorkSlot, ...]
    targets: tuple[CleanupTarget, ...]
    launch_names: frozenset[str]
    task: TaskLaunch | None = None
    #: The task's clan keeps members, so the launched ones join it.
    joins_clan: bool = False
    #: For a task: each artifact directory that this decision rests on, with its
    #: ownership facts. They must still hold when the cleanup starts.
    ownership: tuple[tuple[str, str], ...] = ()

    @property
    def destructive_targets(self) -> tuple[CleanupTarget, ...]:
        return tuple(target for target in self.targets if target.destructive)

    @property
    def preserved_names(self) -> tuple[str, ...]:
        return tuple(target.name for target in self.targets if target.preserved)

    @property
    def swarm_retries(self) -> dict[str, str]:
        """Names that now do the work of a planned swarm member."""
        if not self.task or not self.task.swarm_owner:
            return {}
        return {
            target.slot_id: target.name
            for target in self.targets
            if target.preserved and target.slot_id and target.slot_id != target.name
        }

    @property
    def held_targets(self) -> tuple[CleanupTarget, ...]:
        return tuple(target for target in self.targets if target.held)

    @property
    def running_elsewhere(self) -> tuple[CleanupTarget, ...]:
        """Owners that run the task in another shape than this launch would."""
        return tuple(
            target for target in self.targets if target.preserved and target.other_form
        )

    @property
    def blocked_targets(self) -> tuple[CleanupTarget, ...]:
        return tuple(target for target in self.targets if target.blocked)

    @property
    def has_launches(self) -> bool:
        return bool(self.launch_names)


def format_blocked_cleanup_error(blocked_targets: Sequence[CleanupTarget]) -> str:
    """Aggregate every blocker reason plus a concrete next step."""
    reasons = "\n".join(target.detail for target in blocked_targets)
    return (
        f"{reasons}\n"
        "Rerun with --dry-run to review the full cleanup preview. "
        "Dismiss the listed agent(s) in sase tui before retrying."
    )


@dataclass(frozen=True)
class CleanupPreview:
    """Read-only preview of destructive forced-reuse cleanup."""

    targets: tuple[CleanupTarget, ...]
    selection: BeadWorkLaunchSelection | None = None

    @property
    def has_destructive_targets(self) -> bool:
        return any(target.destructive for target in self.targets)
