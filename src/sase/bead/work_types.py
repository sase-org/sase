"""Shared constants and launch contexts for ``sase bead work`` automation.

Wave-plan types live in :mod:`sase.bead.work_plan` next to the builder that
constructs them; prompt rendering lives in :mod:`sase.bead.work_prompt`; launch
metadata lives in :mod:`sase.bead.work_env`. This module keeps only the pieces
with no construction logic so every name here is public and freely imported
across files.

Declared-swarm compilation in :mod:`sase.bead.work_sase_swarm` produces an
ordinary :class:`ResearchPromptPlan`, so selection, forced reuse, preflight,
checkpoint, rollback, and launch reuse the existing task-bead machinery.
"""

from __future__ import annotations

from collections.abc import Collection
from dataclasses import dataclass

from sase.assigned_bead import SASE_BEAD_ID_ENV, SASE_PHASE_BEAD_ID_ENV

SASE_EPIC_PLAN_REF_ENV = "SASE_EPIC_PLAN_REF"
SASE_EPIC_PLAN_SNAPSHOT_ENV = "SASE_EPIC_PLAN_SNAPSHOT"
SASE_EPIC_BEAD_ID_ENV = "SASE_EPIC_BEAD_ID"
SASE_EPIC_CLAN_TRIBE_ENV = "SASE_EPIC_CLAN_TRIBE"
SASE_EPIC_CLAN_SUMMARY_SCRIPT_ENV = "SASE_EPIC_CLAN_SUMMARY_SCRIPT"
EPIC_CLAN_TRIBE = "epic"
EPIC_CLAN_SUMMARY_SCRIPT = "sase_clan_summary_epic"
TASK_CLAN_SUMMARY_SCRIPT = "sase_clan_summary_task"


@dataclass(frozen=True)
class VCSLaunchContext:
    """VCS launch wrapper for project-scoped epic work."""

    vcs_workflow: str
    project_name: str


@dataclass(frozen=True)
class PatchLaunchContext(VCSLaunchContext):
    """VCS launch wrapper for Patch-attached epic work."""

    changespec_name: str
    bug_id: str = ""


class EpicPlanError(ValueError):
    """Base error for epic-work-plan construction failures."""


@dataclass(frozen=True)
class ResearchPromptPlan:
    """Expanded multi-segment swarm prompt plan for one ``bob`` task.

    ``lead_name`` is the bead-bound member: the one that owns the task bead,
    becomes its assignee, and declares the clan. That is the planner when the
    swarm plans, so it is not always the ``.final`` lead researcher. The field
    keeps its name because swarm plugins read it.
    """

    clan: str
    lead_name: str
    linker_name: str | None
    segments: tuple[str, ...]
    segment_names: tuple[str, ...]
    #: The tribe that the recipe declares for the clan.
    tribe: str | None = None
    #: A task_dispatch macro supplies its own delivery and relaunch rules.
    declared: bool = True

    @property
    def former_lead_name(self) -> str | None:
        """The ``.final`` lead a planner-owned swarm took its bead over from.

        Older macros bound a planning swarm's bead to its lead, so a retry can
        find that name as the assignee. ``None`` unless the planner owns the
        bead and both members are declared.
        """
        lead = f"{self.clan}.final"
        if (
            not self.declared
            or self.lead_name != f"{self.clan}.plan"
            or lead not in self.segment_names
        ):
            return None
        return lead

    @property
    def query(self) -> str:
        """Full ``---``-joined multi-segment launch prompt."""
        return "\n---\n".join(self.segments)

    def prompt_for_launch_names(
        self, launch_names: Collection[str], *, joins_clan: bool = False
    ) -> str:
        """Return only the segments selected for *launch_names*.

        With *joins_clan*, the clan still has members from an earlier launch. It
        cannot be declared again, so its declaring segment joins it instead.
        """
        from sase.macro.directive_edit import demote_prompt_clan_declaration

        selected = set(launch_names)
        return "\n---\n".join(
            demote_prompt_clan_declaration(segment) if joins_clan else segment
            for segment, name in zip(self.segments, self.segment_names, strict=True)
            if name in selected
        )

    def tribe_handoff_env(
        self, launch_names: Collection[str], *, joins_clan: bool
    ) -> dict[str, str]:
        """Return the declared tribe for a launch in which nobody declares it."""
        if self.lead_name in launch_names and not joins_clan:
            return {}
        from sase.agent.clan_membership import clan_tribe_handoff_env

        return clan_tribe_handoff_env(self.clan, self.tribe)


__all__ = [
    "EPIC_CLAN_SUMMARY_SCRIPT",
    "EPIC_CLAN_TRIBE",
    "EpicPlanError",
    "PatchLaunchContext",
    "ResearchPromptPlan",
    "SASE_BEAD_ID_ENV",
    "SASE_EPIC_BEAD_ID_ENV",
    "SASE_EPIC_CLAN_SUMMARY_SCRIPT_ENV",
    "SASE_EPIC_CLAN_TRIBE_ENV",
    "SASE_EPIC_PLAN_REF_ENV",
    "SASE_EPIC_PLAN_SNAPSHOT_ENV",
    "SASE_PHASE_BEAD_ID_ENV",
    "TASK_CLAN_SUMMARY_SCRIPT",
    "VCSLaunchContext",
]
