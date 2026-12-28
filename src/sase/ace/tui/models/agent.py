"""Agent data model for the Agents tab."""

from dataclasses import dataclass, field
from datetime import datetime
from functools import lru_cache
from pathlib import Path
from typing import Any

from sase.agent.status_buckets import REBOOT_PAUSED_STATUS
from sase.core.agent_identity_facade import (
    AgentIdentitySnapshot,
    present_agent_name,
    present_imported_agent_name,
)
from sase.core.paths import shorten_path
from sase.core.time import local_now, parse_local, to_local
from sase.duration_presentation import SECONDS_PER_DAY, format_day_hour_minute
from sase.gate_turn.state import is_real_gate_member
from sase.monitor_state import is_monitor_member_role
from sase.plan_chain import (
    PLAN_CHAIN_PLAN_SUFFIX,
    agent_session_base,
    canonical_plan_chain_suffix,
)
from sase.project_display_names import humanize_cl_name

from ._agent_state import AgentState
from .agent_attempt import AttemptRecord, load_attempt_history
from .agent_source import agent_source
from .agent_time import (
    compute_row_runtime,
    format_compact_duration,
    format_wait_until,
    row_runtime_or_wait_ticks,
    should_display_runtime_suffix,
    wait_countdown_ticks,
    wait_display_agent,
    wait_remaining_seconds,
    wait_until_target_and_reference,
)
from .agent_types import AgentChildLinkage, AgentType, LinkedRepoMetadata

__all__ = [
    "Agent",
    "AgentChildLinkage",
    "AgentType",
    "AttemptRecord",
    "LinkedRepoMetadata",
    "agent_source",
    "compute_row_runtime",
    "format_compact_duration",
    "format_wait_until",
    "is_generated_relaunch_source",
    "row_runtime_or_wait_ticks",
    "should_display_runtime_suffix",
    "wait_countdown_ticks",
    "wait_display_agent",
    "wait_remaining_seconds",
    "wait_until_target_and_reference",
    "load_attempt_history",
]


def is_generated_relaunch_source(agent: object) -> bool:
    """Return whether relaunching *agent* is machine provenance, not a new request.

    A TUI retry, kill-and-edit, or wait relaunch whose source agent belongs
    to a clan, is bound to a bead, or is a routine agent is recorded as
    ``generated``, even if the user edited it. A relaunch of a standalone
    agent stays ``typed``.
    """
    agent_clan = getattr(agent, "agent_clan", None)
    if isinstance(agent_clan, str) and agent_clan.strip():
        return True
    epic_bead_id = getattr(agent, "epic_bead_id", None)
    if isinstance(epic_bead_id, str) and epic_bead_id.strip():
        return True
    phase_bead_id = getattr(agent, "phase_bead_id", None)
    if isinstance(phase_bead_id, str) and phase_bead_id.strip():
        return True
    agent_name = getattr(agent, "agent_name", None)
    if isinstance(agent_name, str) and agent_name.strip():
        try:
            from sase.agent.bead_display import derive_agent_bead_id_from_name

            if derive_agent_bead_id_from_name(agent_name) is not None:
                return True
        except Exception:
            pass
    routine_tribes = {"chop", "job"}
    for attr in ("tribe", "clan_tribe"):
        tribe = getattr(agent, attr, None)
        if isinstance(tribe, str) and tribe.strip() in routine_tribes:
            return True
    clan_tribes = getattr(agent, "clan_tribes", None)
    if isinstance(clan_tribes, (tuple, list, set, frozenset)):
        for tribe in clan_tribes:
            if isinstance(tribe, str) and tribe.strip() in routine_tribes:
                return True
    return False


@lru_cache(maxsize=1024)
def project_file_parent_name(project_file: str | None) -> str:
    """Return ``Path(project_file).parent.name`` without rebuilding paths.

    Project files repeat across the agents of one project, so memoizing
    this pure string projection keeps per-agent classification (and every
    grouped tree build over the same roster) off ``pathlib``. Identity-only:
    never use the result as a human-facing project label.
    """
    return Path(str(project_file)).parent.name


@dataclass
class Agent(AgentState):
    """Represents a single running agent."""

    # Provenance for TUI roster-cache maintenance: True only for rows projected
    # directly from a RUNNING-field workspace claim
    # (``load_agents_from_resolved_running_claims``). Claim projections are
    # transient observations re-derived by every claim-scanning load, never
    # durable history, so the Tier-1 patch merge must not treat a cached
    # projection as authoritative. Artifact-backed rows (WORKFLOW rows,
    # home-mode ``running.json`` rows, Patch rows) always keep this False.
    from_running_claim: bool = field(default=False, compare=False, repr=False)

    def __post_init__(
        self, commit_entry_id: str | None = None
    ) -> None:  # legacy compatibility alias
        if commit_entry_id is not None and self.stitch_id is None:
            self.stitch_id = commit_entry_id
        self.refresh_raw_presented_agent_name()

    @property
    def is_agent_session_root_entry(self) -> bool:
        """Whether this top-level row anchors a persisted agent session."""
        return not self.is_workflow_child and (
            self.plan_chain_root or self.agent_session_role == "root"
        )

    @property
    def is_agent_session_container_row(self) -> bool:
        """Whether this root has at least one real agent-session member."""
        return self.is_agent_session_root_entry and bool(self.followup_agents)

    @property
    def is_plan_agent_session_root_entry(self) -> bool:
        """Whether this session root has plan-session projection semantics.

        True from root metadata recorded at promotion time (``plan_chain_root``
        or a ``--plan``-flavored ``role_suffix``), or from a plan chain the
        agent session entered later (``derived_plan_agent_session_root``, set during status
        normalization when a promoted root's members reveal a plan chain that
        started after the root was promoted).
        """
        if not self.is_agent_session_root_entry:
            return False
        if self.plan_chain_root:
            return True
        if self.derived_plan_agent_session_root:
            return True
        suffix = canonical_plan_chain_suffix(self.role_suffix)
        return self.agent_session_role == "root" and bool(
            suffix == PLAN_CHAIN_PLAN_SUFFIX
            or (suffix and suffix.startswith(f"{PLAN_CHAIN_PLAN_SUFFIX}-"))
        )

    def agent_session_reference_name(self) -> str | None:
        """Return the agent session-container name used by prompt references."""
        if not self.is_agent_session_root_entry:
            return self.agent_name
        if self.agent_session:
            return self.agent_session
        if self.agent_name:
            return (
                agent_session_base(self.agent_name, include_legacy_dash=True)
                or self.agent_name
            )
        return None

    def presented_clan_reference_name(self) -> str | None:
        """Return the local-display clan identity without external reads."""
        raw_clan = self.agent_clan
        if not raw_clan:
            return None
        if self.is_clan_container:
            return self.presented_agent_name or raw_clan
        raw_name = self.agent_name or ""
        presented_name = self.presented_identity_name or raw_name
        prefix = f"{raw_clan}."
        if raw_name.startswith(prefix):
            suffix = raw_name[len(raw_clan) :]
            if suffix and presented_name.endswith(suffix):
                return presented_name[: -len(suffix)]
        return raw_clan

    def presented_agent_session_reference_name(self) -> str | None:
        """Return the local-display agent session identity without external reads."""
        raw_agent_session = self.agent_session
        if not raw_agent_session:
            return self.presented_agent_name or self.agent_session_reference_name()
        raw_name = self.agent_name or ""
        presented_name = self.presented_identity_name or raw_name
        if raw_name.startswith(raw_agent_session):
            suffix = raw_name[len(raw_agent_session) :]
            if suffix and presented_name.endswith(suffix):
                return presented_name[: -len(suffix)]
        if self.is_agent_session_root_entry and presented_name:
            return presented_name
        return raw_agent_session

    def refresh_raw_presented_agent_name(self) -> None:
        """Refresh the presentation source without config or selector I/O."""
        self.presented_identity_name = self.agent_name
        if self.is_agent_session_root_entry:
            self.presented_agent_name = self.agent_session_reference_name()
        elif self.is_clan_container and self.agent_clan:
            self.presented_agent_name = self.agent_clan
        else:
            self.presented_agent_name = self.agent_name

    def refresh_presented_agent_name(
        self,
        identity: AgentIdentitySnapshot | None = None,
    ) -> None:
        """Refresh the final local presentation from one identity snapshot."""
        snapshot = identity or AgentIdentitySnapshot.current()
        self.refresh_raw_presented_agent_name()
        present = (
            present_imported_agent_name
            if self.imported_source_owner is not None
            else present_agent_name
        )
        if self.presented_agent_name:
            self.presented_agent_name = present(
                self.presented_agent_name,
                snapshot,
            )
        if self.presented_identity_name:
            self.presented_identity_name = present(
                self.presented_identity_name,
                snapshot,
            )
        self.waiting_for = [
            present_agent_name(name, snapshot) for name in self.waiting_for
        ]
        self.waiting_for_hoods = [
            present_agent_name(name, snapshot) for name in self.waiting_for_hoods
        ]

    @property
    def effective_workspace_num(self) -> int | None:
        """Workspace number considering meta_workspace from step_output.

        Workflow step agents may store their workspace number in
        ``step_output["meta_workspace"]`` rather than in :attr:`workspace_num`.
        This property mirrors the display logic in ``_build_header_text``.
        """
        meta_ws = None
        if self.step_output and isinstance(self.step_output, dict):
            raw = self.step_output.get("meta_workspace")
            if raw is not None:
                try:
                    meta_ws = int(raw)
                except (ValueError, TypeError):
                    pass
        if meta_ws is not None:
            return meta_ws
        return self.workspace_num

    def get_display_type(self, *, is_expanded: bool = False) -> str:
        """Compute display type with optional fold-state context.

        When collapsed: always [agent].
        When expanded: [workflow] for anonymous, [<workflow_name>] for named.
        """
        if self.appears_as_agent:
            if not is_expanded:
                return "agent"
            if self.is_anonymous:
                return "workflow"
            return self.workflow if self.workflow else "agent"
        if self.is_gate:
            return "gate"
        if self.is_named_proc:
            return "proc"
        if self.is_workflow_child and self.step_type:
            return self.step_type
        if self.agent_type == AgentType.RUNNING:
            return "agent"
        return "agent"

    @property
    def display_type(self) -> str:
        """Human-readable agent type for display (default: collapsed context)."""
        return self.get_display_type(is_expanded=False)

    @property
    def display_name(self) -> str:
        """Name to show in list display.

        Top-level workflow entries show the workflow name (e.g. "refresh_cl_desc")
        instead of the Patch name, since that's what the user cares about.
        """
        if self.is_clan_container and self.agent_clan:
            return self.presented_agent_name or self.agent_clan
        if self.is_named_proc:
            return (
                self.proc_label
                or self.presented_agent_name
                or self.agent_name
                or self.proc_id
                or "named proc"
            )
        if self.is_gate:
            return (
                self.gate_label
                or self.gate_kind
                or self.presented_agent_name
                or self.agent_name
                or self.gate_id
                or "gate turn"
            )
        if (
            self.agent_type == AgentType.WORKFLOW
            and not self.appears_as_agent
            and not self.is_workflow_child
            and self.workflow
        ):
            return self.workflow
        if self.is_project_agent and self.project_display_name:
            return self.project_display_name
        return humanize_cl_name(self.cl_name)

    @property
    def display_label(self) -> str:
        """Combined label for list display: Type + name."""
        return f"[{self.display_type}] {self.display_name}"

    @property
    def display_status(self) -> str:
        """Presentation status label."""
        if self.status == "HIJACKED" and self.paused_for_reboot:
            return REBOOT_PAUSED_STATUS
        return self.status

    @property
    def is_monitor(self) -> bool:
        """Whether this row is the monitor member, not the starter back-reference."""
        return is_monitor_member_role(self.agent_session_role, self.role_suffix)

    @property
    def is_gate(self) -> bool:
        """Whether this row is the durable gate-turn member."""
        return is_real_gate_member(self.agent_session_role, self.gate_id)

    @property
    def is_named_proc(self) -> bool:
        """Whether this row projects one stand-alone durable named proc."""
        return self.agent_type == AgentType.NAMED_PROC

    @property
    def start_time_display(self) -> str:
        """Formatted start time for display."""
        if self.start_time is None:
            return "Unknown"
        return self.start_time.strftime("%Y-%m-%d %H:%M:%S")

    def _epic_follow_milestones(self) -> list[tuple[datetime | None, str, str]]:
        """Return one `↪EPIC` timeline milestone per followed epic.

        Each milestone reads `↪EPIC | <since> | <epic> ← <target>` from the
        mirrored `wait_epic_follows` stage. Entries without a recorded
        `since` sort after the timed milestones with an `Unknown` time.
        """
        # Imported lazily to keep the TUI startup closure lean.
        from sase.core.wait_epic_follow_view import epic_follow_views

        milestones: list[tuple[datetime | None, str, str]] = []
        for view in epic_follow_views(self):
            if view.state != "following":
                continue
            moment: datetime | None = None
            if isinstance(view.since, (int, float)) and view.since > 0:
                parsed = parse_local(float(view.since))
                moment = to_local(parsed) if parsed is not None else None
            for epic_id in view.epic_ids:
                milestones.append((moment, "↪EPIC", f"{epic_id} ← {view.target}"))
        return milestones

    @property
    def timestamps_display(self) -> str:
        """Multi-timestamp display for the metadata panel.

        Each timestamp on its own line, with subsequent lines indented
        to align with the first (matching the width of ``Timestamps: ``).

        - START is the launch/artifact timestamp for agents that did not wait
        - WAIT replaces START once an agent enters a pre-run wait phase
        - RUN is the actual execution timestamp when known
        - DONE shown for completed agents
        - ↪EPIC marks each epic a `%wait(for_epic=)` target was followed into
        """
        parts: list[str] = []
        fmt = "%Y-%m-%d %H:%M:%S"
        # Pad tag to 5 chars so timestamps align.
        tag_width = 5

        def _fmt(tag: str, ts: str, extra: str | None = None) -> str:
            line = f"{tag.ljust(tag_width)} | {ts}"
            if extra:
                line += f" | {extra}"
            return line

        first_tag = (
            "WAIT"
            if self.wait_start_time is not None or self.status in {"WAITING", "QUEUED"}
            else "START"
        )
        first_time = self.wait_start_time or self.start_time
        parts.append(
            _fmt(first_tag, first_time.strftime(fmt) if first_time else "Unknown")
        )
        if self.run_start_time is not None:
            parts.append(_fmt("RUN", self.run_start_time.strftime(fmt)))

        # Collect remaining timestamps and sort chronologically
        middle: list[tuple[datetime, str, str | None]] = []
        for pt in self.plan_times:
            middle.append((pt, "PLAN", None))
        for ft in self.feedback_times:
            middle.append((ft, "FBACK", None))
        for qt in self.questions_times:
            middle.append((qt, "QUEST", None))
        for rt in self.retry_times:
            middle.append((rt, "RETRY", None))
        if self.code_time is not None:
            middle.append((self.code_time, "CODE", None))
        if self.epic_time is not None:
            middle.append((self.epic_time, "EPIC", None))
        timeless: list[tuple[str, str | None]] = []
        for follow_ts, follow_tag, follow_extra in self._epic_follow_milestones():
            if follow_ts is None:
                timeless.append((follow_tag, follow_extra))
            else:
                middle.append((follow_ts, follow_tag, follow_extra))
        middle.sort(key=lambda t: t[0])
        for ts, tag, preset_extra in middle:
            extra = preset_extra
            if tag == "FBACK" and extra is None:
                path = self.feedback_plan_paths.get(ts)
                if path:
                    extra = shorten_path(path)
            parts.append(_fmt(tag, ts.strftime(fmt), extra))
        for tag, extra in timeless:
            parts.append(_fmt(tag, "Unknown", extra))

        if self.stop_time is not None:
            parts.append(_fmt("DONE", self.stop_time.strftime(fmt)))

        # Indent subsequent lines by width of "Timestamps: " (12 chars)
        indent = " " * 12
        return ("\n" + indent).join(parts)

    @property
    def start_time_short(self) -> str:
        """Short formatted start time (HH:MM) for list display."""
        if self.start_time is None:
            return "?"
        return self.start_time.strftime("%H:%M")

    @property
    def start_time_compact(self) -> str:
        """Compact formatted start time (e.g. 'Apr 12 20:25') for sidebar use."""
        if self.start_time is None:
            return "?"
        return self.start_time.strftime("%b %d %H:%M")

    @property
    def duration_display(self) -> str:
        """Display how long the agent has been running."""
        if self.start_time is None:
            return "?"
        end = self.stop_time or local_now()
        delta = end - self.start_time
        total_seconds = int(delta.total_seconds())
        if total_seconds >= SECONDS_PER_DAY:
            return format_day_hour_minute(total_seconds, pad=False, trim_zero=False)
        hours, remainder = divmod(total_seconds, 3600)
        minutes, seconds = divmod(remainder, 60)
        if hours > 0:
            return f"{hours}h{minutes}m"
        elif minutes > 0:
            return f"{minutes}m{seconds}s"
        else:
            return f"{seconds}s"

    @property
    def all_files(self) -> list[str]:
        """All displayable file paths (diff + extras) for multi-file panel."""
        files: list[str] = []
        if self.diff_path:
            files.append(self.diff_path)
        files.extend(self.extra_files)
        return files

    @property
    def identity(self) -> tuple["AgentType", str, str | None]:
        """Unique identifier for this agent instance."""
        if self.is_clan_container and self.agent_clan:
            return (
                AgentType.RUNNING,
                f"clan:{self.agent_clan}",
                self.agent_clan_generation,
            )
        if self.is_imported_agent_session_container and self.agent_session:
            return (
                AgentType.RUNNING,
                f"imported-session:{self.agent_session}",
                self.raw_suffix,
            )
        if self.is_remote_agent_session_container and self.agent_session:
            origin = self.fleet_origin_alias or ""
            return (
                AgentType.RUNNING,
                f"remote-session:{origin}:{self.agent_session}",
                self.raw_suffix,
            )
        return (self.agent_type, self.cl_name, self.raw_suffix)

    @property
    def is_retry_attempt(self) -> bool:
        """True when this agent is a retry of an earlier failed attempt."""
        return self.retry_attempt > 0

    @property
    def is_retried_parent(self) -> bool:
        """True when this agent failed but was retried by a downstream child."""
        return self.retried_as_timestamp is not None

    @property
    def child_linkage(self) -> AgentChildLinkage:
        """Classify this row's parent linkage.

        Workflow steps carry ``parent_workflow`` and render as workflow
        children. Session members/follow-ups carry only ``parent_timestamp`` and
        render under the parent agent without being workflow steps.
        """
        if self.parent_workflow is not None:
            return AgentChildLinkage.WORKFLOW_STEP
        if self.parent_timestamp is not None:
            return AgentChildLinkage.AGENT_SESSION_MEMBER
        return AgentChildLinkage.ROOT

    @property
    def is_child_row(self) -> bool:
        """True when this row is any kind of child in the Agents tab."""
        return self.child_linkage is not AgentChildLinkage.ROOT

    @property
    def is_workflow_step_child(self) -> bool:
        """True when this row is a child step of a workflow row."""
        return self.child_linkage is AgentChildLinkage.WORKFLOW_STEP

    @property
    def is_agent_session_member_child(self) -> bool:
        """True when this row is a session/follow-up child row."""
        return self.child_linkage is AgentChildLinkage.AGENT_SESSION_MEMBER

    @property
    def is_workflow_child(self) -> bool:
        """Historical alias for rows folded under another row.

        This remains true for both workflow-step children and session-member
        children so existing fold/navigation behavior is preserved. New code
        that needs the child kind should use :attr:`child_linkage`.
        """
        return self.is_child_row

    @property
    def is_agent_entry(self) -> bool:
        """Check if this entry represents an agent process (with tools support).

        Agent entries run an LLM agent and may have tool-call artifacts:
        RUNNING agents, plus WORKFLOW entries that appear as agents
        and workflow child steps of type ``agent``.
        """
        if self.is_clan_container:
            return False
        if self.is_monitor:
            return False
        if self.is_gate:
            return False
        if self.is_named_proc:
            return False
        if self.agent_type == AgentType.RUNNING:
            return True
        if self.agent_type == AgentType.WORKFLOW:
            if self.appears_as_agent:
                return True
            if self.is_workflow_child and self.step_type == "agent":
                return True
        return False

    @property
    def is_project_agent(self) -> bool:
        """Check if this agent runs against a project (not a specific Patch)."""
        if self.is_clan_container:
            return False
        if not self.project_file:
            return False
        return self.cl_name == project_file_parent_name(self.project_file)

    @property
    def project_label(self) -> str | None:
        """Return the human-facing project label for this agent, if any.

        The single sanctioned key-to-label fallback for agents: ``project_display_name``
        when set, otherwise a memory-only ``project_display_name_for`` lookup of the
        canonical key derived from ``project_file``. Agents without a ``project_file``
        return ``None``. Unknown keys (for example a deleted project's history)
        resolve to the key through ``ProjectDisplaySnapshot.label_for``.
        """
        if self.project_display_name:
            return self.project_display_name
        if not self.project_file:
            return None
        from sase.project_display_names import project_display_name_for

        return project_display_name_for(project_file_parent_name(self.project_file))

    # --- Delegated to agent_artifacts module ---

    def get_artifacts_dir(self) -> str | None:
        """Get the artifacts directory path for this agent."""
        from sase.ace.tui.models.artifact_files import get_artifacts_dir

        return get_artifacts_dir(self)

    def extract_artifacts_timestamp(self) -> str | None:
        """Extract and convert timestamp from raw_suffix to artifacts format."""
        from sase.ace.tui.models.artifact_files import extract_artifacts_timestamp

        return extract_artifacts_timestamp(self)

    def get_raw_prompt_content(self) -> str | None:
        """Get the raw raw_prompt content (before preprocessing/expansion)."""
        from sase.ace.tui.models.artifact_files import get_raw_prompt_content

        return get_raw_prompt_content(self)

    def get_live_reply_content(self) -> str | None:
        """Get the live reply content for running agents."""
        from sase.ace.tui.models.artifact_files import get_live_reply_content

        return get_live_reply_content(self)

    def get_timestamped_reply_chunks(self) -> list[tuple[str, str]] | None:
        """Load live reply split into timestamped chunks."""
        from sase.ace.tui.models.artifact_files import get_timestamped_reply_chunks

        return get_timestamped_reply_chunks(self)

    def get_response_content(self) -> str | None:
        """Get the response content for DONE agents."""
        from sase.ace.tui.models.artifact_files import get_response_content

        return get_response_content(self)

    def get_chat_response_content(self) -> str | None:
        """Get response content from agent_meta.json chat_path."""
        from sase.ace.tui.models.artifact_files import get_chat_response_content

        return get_chat_response_content(self)

    # --- Delegated to agent_bundle module ---

    def to_bundle_dict(self) -> dict[str, Any]:
        """Serialize this Agent to a dict for bundle persistence."""
        from sase.ace.tui.models.agent_bundle import to_bundle_dict

        return to_bundle_dict(self)

    @staticmethod
    def from_bundle_dict(
        data: dict[str, Any],
        *,
        synthesize_missing_name: bool = True,
    ) -> "Agent":
        """Reconstruct an Agent from a bundle dict."""
        from sase.ace.tui.models.agent_bundle import from_bundle_dict

        return from_bundle_dict(data, synthesize_missing_name=synthesize_missing_name)
