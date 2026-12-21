"""Internal wait-dependency resolution records."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

from sase.core.dismissed_agent_completion import (
    FAILURE_OUTCOMES,
    IDENTITY_SUCCESS_OUTCOMES,
    KNOWN_DONE_OUTCOMES,
    SUCCESS_OUTCOME,
    WAIT_SUCCESS_OUTCOMES,
    ArchivedAgentCompletion,
)

HANDOFF_TERMINAL_STEP_STATUSES = frozenset({"completed", "skipped"})
SUCCESSFUL_TURN_FOLLOWUP_OUTCOMES = frozenset({"launched", "launched-degraded"})


@dataclass(frozen=True)
class WaitCandidate:
    timestamp: str
    is_resolved: bool
    is_done: bool
    is_failed: bool = False
    name: str = ""
    project_name: str = ""
    artifact_dir: str = ""
    outcome: str | None = None
    has_done_marker: bool = False
    hijack_successor: str | None = None
    hijack_recovery_state: str | None = None


@dataclass(frozen=True)
class ArtifactCandidate:
    name: str
    timestamp: str
    project_name: str
    artifact_dir: str
    parent_timestamp: str | None
    agent_session_name: str | None
    is_resolved: bool
    is_done: bool
    is_identity_success: bool
    is_failed: bool = False
    is_queued: bool = False
    # ``is_queued`` means the artifact has a pre-run ``waiting.json`` marker (a
    # dependency wait or a runner-slot queue). ``is_dependency_parked`` is the
    # subset still behind its own dependency barrier.
    is_dependency_parked: bool = False
    clan_name: str | None = None
    clan_generation: str | None = None
    clan_tribe: str | None = None
    archived_completion: ArchivedAgentCompletion | None = None
    outcome: str | None = None
    has_done_marker: bool = False
    turn_followup_agent: str | None = None
    # Raw turn follow-up outcome (``"launched"``, ``"not-launchable"``, ...)
    # for monitor/gate turn members, even when no follow-up agent name was
    # recorded. Terminal-blocker detection uses it to spare a monitor whose
    # follow-up launched from a false "can never self-resolve" alert.
    turn_followup_outcome: str | None = None
    turn_member_kind: str | None = None
    # Readopted-monitor evidence carried from marker files at index time so
    # session queries can pair a failed starter with its monitor child
    # without extra I/O. ``finished_at`` is the starter's Unix completion
    # time from ``done.json``; the ``monitor_*`` raw fields describe the
    # terminal monitor marker itself (not the effective outcome, which maps
    # ``stopped`` to success). ``None`` means the fact was absent.
    finished_at: float | None = None
    monitor_id: str | None = None
    monitor_state: str | None = None
    monitor_settled: bool | None = None
    monitor_exit_code: int | None = None
    monitor_next_action: str | None = None
    monitor_completion_ref: str | None = None
    monitor_followup_error: str | None = None
    # Epic-follow facts carried on the hot path (no extra I/O at collect
    # time). ``recorded_epic_ids`` is the authoritative ``created_epics``
    # list; ``legacy_epic_bead_id`` is the pre-feature back-fill, honored
    # only for non-worker rows; ``is_epic_worker`` marks phase/land rows
    # whose inherited ``epic_bead_id`` must never count as launched.
    recorded_epic_ids: tuple[str, ...] = ()
    legacy_epic_bead_id: str | None = None
    is_epic_worker: bool = False
    # Hijack recovery following: the resolved ``recovery.successor`` for an
    # ``outcome: hijacked`` marker plus its ``recovery.state``. Only
    # ``resolved`` successors are followed; pending/expired hijacks stay
    # parked. Populated from ``done.json`` at index time (no extra I/O).
    hijack_successor: str | None = None
    hijack_recovery_state: str | None = None
    # Imported or foreign-machine rows never get local receiver-launch probes.
    remote: bool = False


@dataclass(frozen=True)
class TribeCandidate:
    """The canonical next complete entity for one tribe wait target."""

    tribe: str
    kind: Literal["agent", "clan"]
    name: str
    timestamp: str
    members: tuple[ArtifactCandidate, ...]
    generation: str | None = None


@dataclass(frozen=True)
class AgentSessionCandidate:
    timestamp: str
    is_resolved: bool
    is_done: bool
    is_identity_success: bool = False
    is_failed: bool = False
    # Every declared hand-off has its successor and no member may still run or
    # change its outcome. Only ``agent_session_candidate_for_root`` computes it.
    is_settled: bool = False


@dataclass(frozen=True)
class WaitDependencyStatus:
    state: str
    blocked_on: tuple[str, ...] = ()
    diagnostics: tuple[str, ...] = ()

    @property
    def resolved(self) -> bool:
        return self.state == "resolved"


@dataclass(frozen=True)
class SubmittedPlanArtifact:
    """A planner-phase artifact whose plan is submitted and awaiting review.

    ``plan_path`` is the proposed plan file. ``planner_row_name`` is the
    canonical ``<base>--plan`` row name the TUI shows for this artifact, used
    both as the ``%wait`` alias and the cross-agent ``agents[...]`` Jinja key.
    """

    plan_path: str
    planner_row_name: str
    base_name: str
