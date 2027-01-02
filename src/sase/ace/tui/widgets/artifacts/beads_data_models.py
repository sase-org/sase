"""Immutable worker data for the Artifacts Beads pane."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any, Literal

from sase.ace.tui.relations.artifact_links import (
    ArtifactLinksSnapshot,
    empty_artifact_links_snapshot,
)
from sase.ace.patch.models import Patch
from sase.bead_flag_presentation import FlagDuePresentation
from sase.bead.model import Issue
from sase.sdd.plan_research import PlanResearchEntry
from sase.vcs_provider import IssueWire

ExternalIssueRelation = Literal["mirrored", "referenced"]


@dataclass(frozen=True)
class ExternalIssueCapabilities:
    """Warm issue-tracker capability flags for one project."""

    listing: bool = False
    reads: bool = False
    mutations: bool = False
    urls: bool = False

    @property
    def any(self) -> bool:
        """Return whether the provider exposes any issue capability."""

        return self.listing or self.reads or self.mutations or self.urls


@dataclass(frozen=True)
class ExternalIssueProjectCache:
    """Bounded cached issue-list result for one project."""

    project: str
    display_name: str
    project_file: str = ""
    cwd: str = ""
    capabilities: ExternalIssueCapabilities = field(
        default_factory=ExternalIssueCapabilities
    )
    issues: tuple[IssueWire, ...] = ()
    refreshed_at: float = 0.0
    complete: bool = False
    truncated: bool = False
    error: str = ""

    def issue_for_number(self, number: int) -> IssueWire | None:
        """Return the cached issue with *number*, when the list contained it."""

        return next((issue for issue in self.issues if issue.number == number), None)


@dataclass(frozen=True)
class ExternalIssueLink:
    """A normalized local bead to external issue relationship."""

    external_ref: str
    project: str
    display_project: str
    issue_id: str
    relation: ExternalIssueRelation
    issue: IssueWire | None = None
    stale: bool = False
    drift: bool = False
    reverse_beads: tuple[Issue, ...] = ()
    reverse_patches: tuple[Patch, ...] = ()

    @property
    def state(self) -> str:
        """Return the tracker state, or the degraded link state."""

        if self.stale:
            return "stale"
        if self.issue is None:
            return "unknown"
        return self.issue.state


@dataclass(frozen=True)
class ProjectBead:
    """A bead together with the project that owns its store."""

    project: str
    issue: Issue


@dataclass(frozen=True)
class StandingAgent:
    """One agent of a run, as the log of the standing task describes it."""

    name: str
    """The name that this machine shows."""

    facts: Mapping[str, Any]


@dataclass(frozen=True)
class StandingFacts:
    """What the log says about one standing task and its newest runs."""

    summary: Mapping[str, Any] = field(default_factory=dict)
    """The state and what needs a person. Empty until it is known."""

    runs: Mapping[str, Mapping[str, Any]] = field(default_factory=dict)
    agents: Mapping[str, tuple[StandingAgent, ...]] = field(default_factory=dict)
    """The agents of each of these runs."""

    error: str = ""
    """Why nothing is known."""


@dataclass(frozen=True)
class StandingRuns:
    """A standing task, every run on it, newest first, and what is known."""

    task: Issue
    runs: tuple[Issue, ...] = ()
    facts: StandingFacts = field(default_factory=StandingFacts)

    @property
    def state(self) -> str:
        """The state that every view of the task shows."""
        if self.facts.error:
            return "unavailable"
        return str(self.facts.summary.get("state", "open"))

    @property
    def needs_you(self) -> bool:
        """Whether something waits for a person."""
        return bool(self.facts.summary.get("needs_you"))


@dataclass(frozen=True)
class PendingTriage:
    """The pending TaskTriage gate associated with a task bead."""

    notification_id: str
    request_id: str
    created_at: str


@dataclass(frozen=True)
class BeadsSnapshot:
    """Immutable result applied to the Beads pane on the UI thread."""

    project: str | None
    projects: tuple[str, ...]
    display_names: dict[str, str]
    beads_dirs: dict[str, str | None]
    workspace_dirs: dict[str, str | None]
    tasks: tuple[ProjectBead, ...]
    epics: tuple[ProjectBead, ...]
    phases_by_epic: dict[tuple[str, str], tuple[ProjectBead, ...]]
    ready_ids: frozenset[tuple[str, str]]
    blocked_ids: frozenset[tuple[str, str]]
    plan_links: dict[tuple[str, str], str]
    triage_gates: dict[tuple[str, str], PendingTriage]
    source_key: tuple[object, ...]
    errors: dict[str, str]
    external_projects: dict[str, ExternalIssueProjectCache] = field(
        default_factory=dict
    )
    external_links: dict[tuple[str, str], tuple[ExternalIssueLink, ...]] = field(
        default_factory=dict
    )
    external_unmirrored_counts: dict[str, int] = field(default_factory=dict)
    external_source_key: tuple[object, ...] = ()
    flags: tuple[ProjectBead, ...] = ()
    flag_due: dict[tuple[str, str], FlagDuePresentation] = field(default_factory=dict)
    artifact_links: ArtifactLinksSnapshot = field(
        default_factory=empty_artifact_links_snapshot
    )
    plan_tiers: dict[tuple[str, str], str] = field(default_factory=dict)
    plan_research: dict[tuple[str, str], tuple[PlanResearchEntry, ...]] = field(
        default_factory=dict
    )
    standing: dict[tuple[str, str], StandingRuns] = field(default_factory=dict)
    """Every standing task, in the order of its section."""

    standing_read_at: float = 0.0
    """When the log was last asked, on the monotonic clock."""


__all__ = [
    "BeadsSnapshot",
    "ExternalIssueCapabilities",
    "ExternalIssueLink",
    "ExternalIssueProjectCache",
    "ExternalIssueRelation",
    "PendingTriage",
    "ProjectBead",
    "StandingAgent",
    "StandingFacts",
    "StandingRuns",
]
