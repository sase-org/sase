"""Data models for project-scoped agent inventory."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from sase._interruptions import PublicationDrainTimedOut
from sase.agents_sync.models import CommitRecord
from sase.core.agent_identity_facade import (
    AgentSessionNameKind,
    AgentOwnerIdentity,
    AgentIdentitySnapshot,
    parse_agent_session_name,
)
from sase.agents_sync.publication_hoods import publication_hood

_LOCAL_IDENTITY = AgentIdentitySnapshot.unconfigured()


@dataclass(frozen=True, slots=True)
class InventoryRelationship:
    kind: str
    target: str
    target_kind: str
    required: bool = False
    target_owner: AgentOwnerIdentity | None = None


@dataclass(frozen=True, slots=True)
class InventoryLaneCommitHistory:
    """Primary commit history attributed to one lane-valued footer label."""

    local_name: str
    is_agent_session: bool
    commits: tuple[CommitRecord, ...]


@dataclass(frozen=True, slots=True)
class InventoryRun:
    source_run_id: str
    local_name: str
    global_name: str
    state: str
    started_at: str | None
    finished_at: str | None
    dismissed_at: str | None
    metadata: tuple[tuple[str, Any], ...]
    commits: tuple[CommitRecord, ...]
    prompt_bytes: bytes | None
    chat_bytes: bytes | None
    agent_session_name: str | None
    clan_name: str | None
    relationships: tuple[InventoryRelationship, ...]
    timestamp: str
    embedded_workflows_bytes: bytes | None = None
    prompt_steps_bytes: bytes | None = None
    source_label: str | None = None


@dataclass(frozen=True, slots=True)
class ProjectHoodInventory:
    owner: AgentOwnerIdentity
    project_key: str
    runs: tuple[InventoryRun, ...]
    diagnostics: tuple[str, ...] = ()
    primary_remote_url: str | None = None
    primary_repo_name: str | None = None
    lane_commits: tuple[InventoryLaneCommitHistory, ...] = ()
    _selection_exclusions: frozenset[str] = field(
        default_factory=frozenset,
        init=False,
        compare=False,
        repr=False,
    )
    _publication_hood_cache: dict[str, str] = field(
        default_factory=dict,
        init=False,
        compare=False,
        repr=False,
    )

    def hood_runs(self, hood: str) -> tuple[InventoryRun, ...]:
        selected: list[InventoryRun] = []
        for run in self.runs:
            if run.source_run_id in self._selection_exclusions:
                continue
            try:
                in_hood = self._publication_hood(run.local_name) == hood
            except PublicationDrainTimedOut:
                raise
            except Exception as exc:  # noqa: BLE001 - defensive history boundary.
                self._record_selection_exclusion(run, exc)
                continue
            if in_hood:
                selected.append(run)
        return tuple(selected)

    def eligible_hoods(self) -> tuple[str, ...]:
        hoods: set[str] = set()
        for run in self.runs:
            if not run.commits or run.source_run_id in self._selection_exclusions:
                continue
            try:
                hoods.add(self._publication_hood(run.local_name))
            except PublicationDrainTimedOut:
                raise
            except Exception as exc:  # noqa: BLE001 - defensive history boundary.
                self._record_selection_exclusion(run, exc)
        for history in self.lane_commits:
            if (
                not history.is_agent_session
                or not history.commits
                or not self._agent_session_lane_has_member(history.local_name)
            ):
                continue
            try:
                hoods.add(self._publication_hood(history.local_name))
            except PublicationDrainTimedOut:
                raise
            except Exception:
                continue
        return tuple(sorted(hoods))

    def agent_session_lane_commits(
        self,
        hood: str,
    ) -> tuple[InventoryLaneCommitHistory, ...]:
        """Return commit-bearing agent-session lanes selected by *hood*."""

        selected: list[InventoryLaneCommitHistory] = []
        for history in self.lane_commits:
            if not history.is_agent_session or not history.commits:
                continue
            try:
                in_hood = self._publication_hood(history.local_name) == hood
            except PublicationDrainTimedOut:
                raise
            except Exception:
                continue
            if in_hood:
                selected.append(history)
        return tuple(selected)

    def _agent_session_lane_has_member(self, lane: str) -> bool:
        for run in self.runs:
            try:
                parsed = parse_agent_session_name(run.local_name)
            except PublicationDrainTimedOut:
                raise
            except Exception:
                continue
            if (
                parsed.kind is AgentSessionNameKind.MEMBER
                and parsed.agent_session_name == lane
            ):
                return True
        return False

    def _publication_hood(self, local_name: str) -> str:
        cached = self._publication_hood_cache.get(local_name)
        if cached is None:
            cached = publication_hood(local_name, _LOCAL_IDENTITY)
            self._publication_hood_cache[local_name] = cached
        return cached

    def _record_selection_exclusion(self, run: InventoryRun, exc: Exception) -> None:
        source = run.source_label or run.source_run_id
        reason = str(exc) or type(exc).__name__
        diagnostic = f"{source}: excluded from agent hood inventory: {reason}"
        object.__setattr__(
            self,
            "_selection_exclusions",
            self._selection_exclusions | {run.source_run_id},
        )
        if diagnostic in self.diagnostics:
            return
        object.__setattr__(
            self,
            "diagnostics",
            tuple(dict.fromkeys((*self.diagnostics, diagnostic))),
        )
