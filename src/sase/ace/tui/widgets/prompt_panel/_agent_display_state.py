"""Shared state types for agent prompt-panel rendering."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Literal

from sase.ace.patch.models import DeltaEntry
from sase.ace.tui.artifact_reads import ArtifactReadDisplayEvent, ArtifactReadRefSpec
from sase.ace.tui.bead_touches import BeadTouchEntry
from sase.ace.tui.glossary_reads import GlossaryReadDisplayEvent
from sase.ace.tui.opened_workspaces import OpenedWorkspaceDisplayEvent
from sase.ace.tui.skill_uses import SkillUseDisplayEvent
from sase.ace.tui.llm_calls import SlowToolSource
from sase.ace.tui.llm_calls.report import SlowToolCallReportSpec
from sase.core.tool_run import ToolRunNodeSummary
from sase.memory.legacy_glossary_read_report import GlossaryReadReportSpec
from sase.memory.memory_read_report import MemoryReadReportSpec
from sase.plan_documents import PlanWorkspace
from sase.repo_inventory import RepoKind

from ...models.agent_associated_plan import (
    AssociatedPlanSummary,
    BeadSummary,
    PhaseBeadSummary,
    PlanDecisionSheetSnapshot,
)
from ..file_panel._linked_deltas import LinkedDeltaGroup
from ._artifact_files import ArtifactFilePath

if TYPE_CHECKING:
    from sase.ace.tui.memory_reads import MemoryReadDisplayEvent
    from sase.question_gate_turn.projection import NumberedQuestionRound


@dataclass
class CommitViewSpec:
    """Commit metadata needed by the in-TUI commit viewer."""

    short_sha: str
    sha: str
    repo_name: str
    cwd: str | None
    subject: str
    message: str
    diff_path: str | None
    is_primary: bool
    repo_kind: RepoKind = "linked"
    plan_workspaces: tuple[PlanWorkspace, ...] = ()
    # Epoch seconds when the commit was created; author time where available.
    created_at: int | None = None
    parent_ids: tuple[str, ...] = ()

    @property
    def is_merge(self) -> bool:
        """Whether this commit has more than one parent."""
        return len(self.parent_ids) > 1


@dataclass
class HeaderHintState:
    """Mutable file-hint state shared with hint-mode header rendering."""

    hint_counter: int
    hint_mappings: dict[int, str]
    workspace_dir: str | None
    tool_call_reports: dict[str, SlowToolCallReportSpec]
    commit_views: dict[int, CommitViewSpec] = field(default_factory=dict)
    glossary_reports: dict[str, GlossaryReadReportSpec] = field(default_factory=dict)
    memory_reports: dict[str, MemoryReadReportSpec] = field(default_factory=dict)
    artifact_read_refs: dict[str, ArtifactReadRefSpec] = field(default_factory=dict)
    memory_version_pins: dict[int, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class AgentHintRender:
    """Prompt-panel hint render result."""

    file_hints: dict[int, str]
    tool_call_reports: dict[str, SlowToolCallReportSpec]
    commit_views: dict[int, CommitViewSpec] = field(default_factory=dict)
    glossary_reports: dict[str, GlossaryReadReportSpec] = field(default_factory=dict)
    memory_reports: dict[str, MemoryReadReportSpec] = field(default_factory=dict)
    artifact_read_refs: dict[str, ArtifactReadRefSpec] = field(default_factory=dict)
    memory_version_pins: dict[int, Any] = field(default_factory=dict)
    header_enrichment_pending: bool = False


type DetailContextLane = Literal[
    "plan-bead",
    "artifacts",
    "memory",
    "glossary",
    "skills",
    "workspaces",
    "slow-tools",
    "tool-runs",
    "macros",
    "page-url",
    "wait-beads",
    "questions",
]
# The independently resolved/cached lanes inside `DetailHeaderSummary` (bead
# sase-l6.3). `plan-bead`, `artifacts`, `memory`, `glossary`, `skills`, and
# `workspaces` back the SASE CONTEXT lanes in `CONTEXT_LANE_ORDER`
# (`_agent_context.py:30`; `plan-bead` covers both PLAN and BEAD, which share
# one resolver). The remaining lanes back non-context summary fields resolved
# by the same worker (`questions` backs the QUESTIONS section, mounted
# separately from SASE CONTEXT). `bead_display` is deliberately not a lane: it is a
# cheap cache read (`cached_bead_display`), not a store parse, and its own
# dedicated worker (`start_agent_bead_display_resolve`) keeps it fresh
# independently of lane selection.
ALL_DETAIL_CONTEXT_LANES: frozenset[DetailContextLane] = frozenset(
    {
        "plan-bead",
        "artifacts",
        "memory",
        "glossary",
        "skills",
        "workspaces",
        "slow-tools",
        "tool-runs",
        "macros",
        "page-url",
        "wait-beads",
        "questions",
    }
)


@dataclass(frozen=True)
class DetailHeaderSummary:
    """Precomputed data that is too expensive for hot header rendering."""

    macros_used: list[dict[str, Any]] | None = None
    bead_display: str | None = None
    wait_bead_statuses: tuple[tuple[str, str | None], ...] | None = None
    provisional_model_alias: str | None = None
    phase_bead: PhaseBeadSummary | None = None
    associated_plan: AssociatedPlanSummary | None = None
    plan_decision_sheet: PlanDecisionSheetSnapshot | None = None
    delta_entries: list[DeltaEntry] | None = None
    linked_delta_groups: tuple[LinkedDeltaGroup, ...] = ()
    artifact_file_paths: list[ArtifactFilePath] | None = None
    artifact_reads: tuple[ArtifactReadDisplayEvent, ...] = ()
    bead_touch_entries: tuple[BeadTouchEntry, ...] = ()
    memory_reads: tuple[MemoryReadDisplayEvent, ...] = ()
    memory_version_chips: dict[str, Any] = field(default_factory=dict)
    memory_version_pins: dict[str, Any] = field(default_factory=dict)
    memory_launch_row: Any | None = None
    memory_launch_pin: Any | None = None
    glossary_reads: tuple[GlossaryReadDisplayEvent, ...] = ()
    skill_uses: tuple[SkillUseDisplayEvent, ...] = ()
    opened_workspaces: tuple[OpenedWorkspaceDisplayEvent, ...] = ()
    slow_tool_sources: tuple[SlowToolSource, ...] | None = None
    tool_run_summary: ToolRunNodeSummary | None = None
    agent_page_url: str | None = None
    # Session question rounds for the QUESTIONS section. Not a SASE CONTEXT
    # lane: `append_agent_questions_section` renders it separately.
    question_rounds: tuple[NumberedQuestionRound, ...] = ()
    # Resolved by the worker alongside each lane's content. Hot cache-key
    # lookups use the stored token and never serialize these summary fields.
    lane_content_tokens: tuple[tuple[DetailContextLane, str], ...] = field(
        default=(), repr=False, compare=False
    )
    # Lanes this instance actually resolved (attempted), as opposed to lanes
    # that were never requested. A lane in `ready_lanes` whose field is still
    # falsy resolved to "nothing" rather than "not yet resolved". Defaults to
    # every lane so a summary built without lane selection (the common case)
    # is treated as a complete, mergeable snapshot.
    ready_lanes: frozenset[DetailContextLane] = ALL_DETAIL_CONTEXT_LANES

    @property
    def bead_summary(self) -> BeadSummary | None:
        """Return the generalized bead summary behind the compatibility field."""
        return self.phase_bead
