"""Marker-file wire dataclasses for the agent/artifact scan facade.

Split out of :mod:`sase.core.agent_scan_wire` to keep each module under the
500-line cap. The marker wires are the per-file projections of the small JSON
markers that live inside an artifact directory (``done.json``,
``agent_meta.json``, ``running.json``, etc.). The top-level scan/record wires
and the conversion helpers live in sibling modules.

This module is the stable import path for the marker wires. The
finalizer-status summary lives in
:mod:`sase.core.agent_scan_wire_markers_finalizer` and the created-epic /
epic-follow wires live in :mod:`sase.core.agent_scan_wire_markers_epic`;
both are re-exported here. Bound-turn wait wires live in
:mod:`sase.core.agent_scan_wire_markers_wait_turn` and identity-wait
wires live in :mod:`sase.core.agent_scan_wire_markers_wait_identity`;
both are re-exported lazily so those modules stay off the TUI
first-paint import path.

See :mod:`sase.core.agent_scan_wire` for the schema-version contract and the
overall scope of the snapshot scan boundary.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from sase.core.agent_scan_wire_agent_session_turn import AgentSessionTurnWire
from sase.core.agent_scan_wire_markers_epic import (
    CreatedEpicWire,
    WaitEpicFollowEntryWire,
    created_epics_from_value,
    wait_epic_follows_from_value,
    wait_for_epics_of_from_value,
)
from sase.core.agent_scan_wire_markers_finalizer import (
    FINALIZER_STATUS_MAX_INSTANCES as FINALIZER_STATUS_MAX_INSTANCES,
    FINALIZER_STATUS_STR_CAP as FINALIZER_STATUS_STR_CAP,
    FinalizerStatusInstanceWire,
    FinalizerStatusRunnerWire,
    FinalizerStatusSummaryWire,
    finalizer_status_from_mapping,
)

if TYPE_CHECKING:
    from sase.core.agent_auto_restart_wire import AgentRecoveryWire
    from sase.core.agent_scan_wire_markers_wait_identity import (
        BareWaitWire,
        WaitIdentityTargetWire,
        bare_wait_from_payload,
        bare_wait_from_value,
        wait_identity_targets_from_payload,
        wait_identity_targets_from_value,
    )
    from sase.core.agent_scan_wire_markers_wait_turn import (
        WaitTurnBindingWire,
        wait_turn_bindings_from_payload,
        wait_turn_bindings_from_value,
    )


@dataclass(frozen=True)
class DoneMarkerWire:
    """Compact projection of ``done.json`` (one per finished agent).

    Attributes:
        outcome: ``"completed"`` / ``"failed"`` / ``"plan_rejected"`` /
            ``"epic_approved"`` / ``"epic_launch_failed"`` / ``"stopped"`` /
            ``"noop"``. ``None`` when the marker omits the field.
        finished_at: Unix epoch seconds. Float because some writers emit
            fractional seconds. ``None`` when the field is missing or
            non-numeric.
        patch_name: Patch name recorded at completion.
        cl_name: Legacy ChangeSpec/branch name recorded at completion.
        project_file: Absolute path to the project ``.gp`` file.
        workspace_num: Workspace number released on completion.
        workspace_dir: Resolved directory the agent ran in, when recorded.
        pid: PID of the agent process at completion (informational).
        model: Last LLM model recorded.
        llm_provider: Last LLM provider recorded.
        vcs_provider: VCS provider recorded.
        name: Agent name set via ``%id`` or TUI rename.
        plan_path: Path to a plan written by the agent (if any).
        diff_path: Path to a diff produced by the agent (if any).
        markdown_pdf_paths: Generated PDFs for Markdown files added or modified
            by the agent.
        image_paths: Image files added or modified by the agent.
        video_paths: Video files added or modified by the agent.
        response_path: Path to the agent response transcript.
        output_path: Path to a per-agent log/output file.
        step_output: Last step's output dict, when the agent was a
            workflow step. JSON-safe leaves only.
        error: Error message recorded for failed agents.
        traceback: Traceback recorded for failed agents.
        retried_as_timestamp: Forward pointer to the spawn-on-retry child.
        retry_chain_root_timestamp: Root of a retry chain.
        retry_error_category: Category that triggered the retry.
        approve: Auto-approve flag from launch options.
        hidden: Hidden-from-TUI flag from launch options.
        repeat_stopped: ``True`` for a repeat-chain slot that a predecessor's
            ``STOP`` output variable skipped. The marker keeps
            ``outcome: "completed"`` so ``%wait`` resolution still cascades,
            but the TUI surfaces a distinct ``STOPPED`` status.
        stopped_by: Name of the chain predecessor that set ``STOP``, when
            recorded.
        strand_stood_down: ``True`` for an automatic strand recovery that ended
            before it ran because its bead no longer needed it. The marker
            keeps ``outcome: "completed"`` so waits on the member resolve, but
            the run has no transcript and is never a session's last turn.
        stop_reason: Why SASE stopped the turn, when its bead was canceled.
        imported_transaction_key: Project-scoped journal key used to keep
            transactional imports hidden until their whole hood is complete.
        status_label: The configured stop-status label to display
            (e.g. ``MONITORED``), overriding the raw ``outcome``.
        agent_session_turn: Terminal monitor or gate-turn projection, folding the
            marker's flat ``monitor_*`` / ``gate_*`` fields (mirroring the
            running member's ``agent_meta.json::agent_session_turn``). ``None``
            when the record is neither.
    """

    outcome: str | None = None
    finished_at: float | None = None
    patch_name: str | None = None
    cl_name: str | None = None
    project_file: str | None = None
    workspace_num: int | None = None
    workspace_dir: str | None = None
    pid: int | None = None
    model: str | None = None
    llm_provider: str | None = None
    vcs_provider: str | None = None
    name: str | None = None
    plan_path: str | None = None
    diff_path: str | None = None
    markdown_pdf_paths: list[str] = field(default_factory=list)
    image_paths: list[str] = field(default_factory=list)
    video_paths: list[str] = field(default_factory=list)
    response_path: str | None = None
    output_path: str | None = None
    step_output: dict[str, Any] | None = None
    error: str | None = None
    traceback: str | None = None
    retried_as_timestamp: str | None = None
    retry_chain_root_timestamp: str | None = None
    retry_error_category: str | None = None
    approve: bool = False
    hidden: bool = False
    status_bucket: str | None = None
    repeat_stopped: bool = False
    stopped_by: str | None = None
    strand_stood_down: bool = False
    stop_reason: str | None = None
    imported_transaction_key: str | None = None
    source_machine: str | None = None
    imported_source_owner: dict[str, Any] | None = None
    status_label: str | None = None
    agent_session_turn: AgentSessionTurnWire | None = None
    recovery: AgentRecoveryWire | None = None
    monitor_diagnostic_manifest_ref: str | None = None
    monitor_retained_log_ref: str | None = None
    continuation_monitor_result_id: str | None = None
    continuation_monitor_result_ref: str | None = None
    continuation_checkpoint_ref: str | None = None
    continuation_node_ref: str | None = None
    continuation_manifest_ref: str | None = None
    continuation_budget_decision_path: str | None = None
    monitor_followup_budget_decision_path: str | None = None

    @property
    def agent_session_shell(self) -> AgentSessionTurnWire | None:
        """Deprecated alias for :attr:`agent_session_turn` (legacy sase-shell spelling)."""

        return self.agent_session_turn


@dataclass(frozen=True)
class AgentMetaWire:
    """Compact projection of ``agent_meta.json``.

    Carries the identity, scheduling, and retry-lineage fields that
    ``enrich_agent_from_meta`` and ``find_named_agent`` consult. Field
    docstrings on the source dataclasses (``Agent`` / ``RunningAgentInfo``)
    are the canonical reference for semantics.
    """

    name: str | None = None
    artifact_agent_id: str | None = None
    artifact_source_dir: str | None = None
    patch_name: str | None = None
    changespec_name: str | None = None
    cl_name: str | None = None
    bead_id: str | None = None
    plan_path: str | None = None
    sdd_prompt_path: str | None = None
    sdd_plan_path: str | None = None
    epic_plan_ref: str | None = None
    question_request_path: str | None = None
    question_response_path: str | None = None
    question_session_id: str | None = None
    epic_bead_id: str | None = None
    phase_bead_id: str | None = None
    commit_patch_name: str | None = None
    commit_changespec_name: str | None = None
    stitch_id: str | None = None
    commit_entry_id: str | None = None
    commit_result: str | None = None
    commit_diff_path: str | None = None
    parent_agent_timestamp: str | None = None
    parent_agent_name: str | None = None
    workflow_name: str | None = None
    agent_clan: str | None = None
    agent_clan_generation: str | None = None
    clan_tribe: str | None = None
    clan_summary: str | None = None
    agent_session: str | None = None
    agent_session_role: str | None = None
    agent_session_parallel: bool = False
    source_machine: str | None = None
    imported_source_owner: dict[str, Any] | None = None
    plan_chain_root: bool = False
    tribe: str | None = None
    agent_tab: str | None = None
    agent_tab_source: str | None = None
    output_variables: dict[str, Any] = field(default_factory=dict)
    output_path: str | None = None
    pid: int | None = None
    process_identity: str | None = None
    model: str | None = None
    llm_provider: str | None = None
    reasoning_effort: str | None = None
    model_alias: str | None = None
    model_pacing: dict[str, Any] | None = None
    model_alias_trail: list[str] = field(default_factory=list)
    model_alias_origin: str | None = None
    vcs_provider: str | None = None
    role_suffix: str | None = None
    parent_timestamp: str | None = None
    workspace_num: int | None = None
    workspace_dir: str | None = None
    linked_repos: list[dict[str, Any]] = field(default_factory=list)
    approve: bool = False
    auto_approve_plan_action: str | None = None
    hidden: bool = False
    plan: bool = False
    plan_approved: bool = False
    plan_action: str | None = None
    plan_committed: bool | None = None
    wait_for: list[str] = field(default_factory=list)
    wait_for_beads: list[str] = field(default_factory=list)
    wait_for_hoods: list[str] = field(default_factory=list)
    wait_duration: float | None = None
    wait_until: str | None = None
    queue_capacity: int | None = None
    queue_capacity_multiplier: float | None = None
    queue_capacity_explicit: bool = False
    wait_runners: int | None = None
    wait_runners_explicit: bool = False
    wait_priority: int | None = None
    queue_weight: float | None = None
    queue_weight_explicit: bool = False
    queue_weight_invalid: bool = False
    queue_weight_error: str | None = None
    monitor_queue_weight_overridden: bool = False
    runner_claim_owner_key: str | None = None
    wait_completed_at: str | None = None
    plan_submitted_at: list[str] = field(default_factory=list)
    epic_started_at: str | None = None
    feedback_submitted_at: list[str] = field(default_factory=list)
    questions_submitted_at: list[str] = field(default_factory=list)
    retry_started_at: list[str] = field(default_factory=list)
    run_started_at: str | None = None
    stopped_at: str | None = None
    retry_of_timestamp: str | None = None
    retry_attempt: int | None = None
    retry_chain_root_timestamp: str | None = None
    retried_as_timestamp: str | None = None
    retry_terminal: bool = False
    retry_error_category: str | None = None
    status_bucket: str | None = None
    agent_session_turn: AgentSessionTurnWire | None = None
    monitor_diagnostic_manifest_ref: str | None = None
    monitor_retained_log_ref: str | None = None
    continuation_monitor_result_id: str | None = None
    continuation_monitor_result_ref: str | None = None
    continuation_checkpoint_ref: str | None = None
    continuation_node_ref: str | None = None
    continuation_manifest_ref: str | None = None
    continuation_budget_decision_path: str | None = None
    monitor_followup_budget_decision_path: str | None = None
    turn_kind: str | None = None
    proc_id: str | None = None
    # Tolerant finalizer-execution row summary (plan §3.3 C5). Trailing so
    # existing scan payloads keep their key order; None serializes through
    # the facade but the Rust wire omits it so payloads stay byte-stable.
    finalizer_status: FinalizerStatusSummaryWire | None = None
    # Authoritative epics this run launched (`sase bead work` record phase).
    # Trailing for the same key-order stability; additive serde-default, so
    # no schema bump is needed.
    created_epics: list[CreatedEpicWire] = field(default_factory=list)
    # Effective positive `%wait(for_epic=)` armed targets (`contract` phase).
    # Trailing for the same stability; additive serde-default.
    wait_for_epics_of: list[str] = field(default_factory=list)
    # Persisted epic-follow stages (`release` phase). Trailing for the same
    # stability; additive serde-default.
    wait_epic_follows: list[WaitEpicFollowEntryWire] = field(default_factory=list)
    # Raw `%auto` argument retained from directive extraction (live-meta
    # `auto_approve_argument`). Trailing for the same key-order stability;
    # additive serde-default, so no schema bump is needed. Lets status
    # derivation tell a parked cross-tier gate (e.g. `%auto:tale` on an
    # epic plan) apart from a covered bare `%auto`.
    auto_approve_argument: str | None = None
    # Core-owned autonomy record (`agent_meta.autonomy`, `%auto` E1
    # `core_policy` phase). Trailing for the same key-order stability;
    # additive serde-default, so no schema bump is needed. Pass-through
    # dict: the record phase starts writing it and the core scanner
    # derives the legacy `approve` / `auto_approve_plan_action` fields
    # from it, so fleet facts and the gateway keep working once Python
    # stops writing legacy keys.
    autonomy: dict[str, Any] | None = None
    # Update-skew auto-restart provenance (`agent_meta.auto_restart`,
    # written on replacement rows by the healer). Trailing for the same
    # key-order stability; additive serde-default, so no schema bump is
    # needed. Tolerant pass-through dict for the Agents-tab provenance
    # block and the preserved error-report `v` file hint.
    auto_restart: dict[str, Any] | None = None
    # Compact projection of bound turn waits (`wait_tui`). Trailing additive
    # field; empty by default so existing payloads keep their key order.
    wait_turn_bindings: list[WaitTurnBindingWire] = field(default_factory=list)
    # Identity-only wait targets (`wire` phase). Trailing additive field;
    # empty by default so existing payloads keep their key order.
    wait_identity_targets: list[WaitIdentityTargetWire] = field(default_factory=list)
    # Immutable provenance for a bare `%wait`. Trailing additive; omitted
    # when absent. Synthesized from `batch_predecessor_context` when the
    # explicit record is missing.
    bare_wait: BareWaitWire | None = None
    # Escalation ancestry (`agent_meta.escalation_lineage`). Trailing
    # additive field; omitted when absent so existing payloads stay
    # byte-stable and no schema bump is needed.
    escalation_lineage: dict[str, Any] | None = None
    # Bead this turn was launched for, and the close already in force on it
    # then (`sase.agent.launch_bead`). Trailing additive fields; omitted when
    # absent so existing payloads stay byte-stable.
    launch_bead_id: str | None = None
    launch_bead_close_event: str | None = None
    # Role whose queue settings this turn runs under, and the record of a role
    # that it asked for while it ran (`sase.core.runner_slots.role_grant`).
    # Trailing additive fields; omitted when absent.
    agent_role: str | None = None
    role_grant: dict[str, Any] | None = None
    # Queue fields that the prompt gave to each role
    # (`sase.core.runner_slots.queue_roles`).
    queue_roles: dict[str, Any] | None = None
    # Queue limit that this turn took from its role
    # (`sase.core.runner_slots.role_capacity`), apart from a typed one.
    role_capacity: dict[str, Any] | None = None
    # Urgency level that someone typed for this turn or that its job gave it
    # (`sase.core.runner_slots.urgency`), and which of the two it was.
    urgency_level: int | None = None
    urgency_source: str | None = None

    @property
    def agent_session_shell(self) -> AgentSessionTurnWire | None:
        """Deprecated alias for :attr:`agent_session_turn` (legacy sase-shell spelling)."""

        return self.agent_session_turn

    @property
    def shell_kind(self) -> str | None:
        """Deprecated alias for :attr:`turn_kind`."""

        return self.turn_kind


@dataclass(frozen=True)
class RunningMarkerWire:
    """Compact projection of ``running.json`` (home-mode running marker).

    Home-mode agents (``projects/home/...``) record liveness here instead
    of via the project ``.gp`` RUNNING field. The wire keeps only the
    fields the TUI loader and CLI listing actually consume.
    """

    pid: int | None = None
    process_identity: str | None = None
    patch_name: str | None = None
    cl_name: str | None = None
    model: str | None = None
    llm_provider: str | None = None
    vcs_provider: str | None = None
    workspace_dir: str | None = None


@dataclass(frozen=True)
class WaitingMarkerWire:
    """Compact projection of ``waiting.json``.

    Overrides ``agent_meta.json`` wait fields when present. The TUI
    loader uses this to flip active pre-run/execution status to ``WAITING``
    and to display an updated wait list edited from the TUI ``w`` keymap.
    """

    patch_name: str | None = None
    cl_name: str | None = None
    waiting_for: list[str] = field(default_factory=list)
    wait_for_epics_of: list[str] = field(default_factory=list)
    wait_for_beads: list[str] = field(default_factory=list)
    wait_for_hoods: list[str] = field(default_factory=list)
    wait_duration: float | None = None
    wait_until: str | None = None
    queue_capacity: int | None = None
    queue_capacity_multiplier: float | None = None
    queue_capacity_from_role: bool = False
    # The urgency level that this agent follows. Its limit and priority above
    # are then only the last ones that were worked out.
    urgency_level: int | None = None
    urgency_capacity: bool = False
    urgency_priority: bool = False
    queue_capacity_explicit: bool = False
    wait_runners: int | None = None
    wait_runners_explicit: bool = False
    wait_priority: int | None = None
    wait_priority_explicit: bool | None = None
    queue_weight: float | None = None
    queue_weight_explicit: bool = False
    queue_weight_invalid: bool = False
    queue_weight_error: str | None = None
    slot_requested_at: str | None = None
    eligible_since: str | None = None
    held_by: str | None = None
    hold_expires_at: float | None = None
    # Persisted epic-follow stages (`release` phase). Trailing for the same
    # key-order stability as the sibling meta field; additive serde-default.
    wait_epic_follows: list[WaitEpicFollowEntryWire] = field(default_factory=list)
    # Compact projection of bound turn waits (`wait_tui`). Trailing additive.
    wait_turn_bindings: list[WaitTurnBindingWire] = field(default_factory=list)
    # Identity-only wait targets (`wire` phase). Trailing additive.
    wait_identity_targets: list[WaitIdentityTargetWire] = field(default_factory=list)


@dataclass(frozen=True)
class PendingQuestionMarkerWire:
    """Compact projection of ``pending_question.json``.

    The marker is written by ``handle_questions_flow()`` immediately
    before the response-wait poll loop begins. After a response it remains
    present until the root reacquires a runner slot; kill and exception paths
    remove it during cleanup. Its presence is the authoritative signal that
    the root has yielded capacity, independent of notification state.
    """

    session_id: str | None = None
    request_path: str | None = None
    submitted_at: str | None = None


@dataclass(frozen=True)
class WorkflowStepStateWire:
    """One step entry from ``workflow_state.json``'s ``steps`` array."""

    name: str = ""
    status: str = "pending"
    output: dict[str, Any] | None = None
    output_types: dict[str, str] | None = None
    error: str | None = None
    traceback: str | None = None


@dataclass(frozen=True)
class WorkflowStateWire:
    """Compact projection of ``workflow_state.json``."""

    workflow_name: str = "unknown"
    cl_name: str | None = None
    status: str = "running"
    pid: int | None = None
    appears_as_agent: bool = False
    is_anonymous: bool = False
    hidden: bool = False
    current_step_index: int = 0
    start_time: str | None = None
    error: str | None = None
    traceback: str | None = None
    activity: str | None = None
    pdf_status: dict[str, Any] | None = None
    steps: list[WorkflowStepStateWire] = field(default_factory=list)


@dataclass(frozen=True)
class PromptStepMarkerWire:
    """Compact projection of one ``prompt_step_*.json`` marker.

    Only the fields used by ``load_workflow_agent_steps`` and parent
    workflow enrichment are carried.
    """

    file_name: str
    workflow_name: str = "unknown"
    step_name: str = "unknown"
    step_type: str = "agent"
    step_source: str | None = None
    step_index: int | None = None
    total_steps: int | None = None
    parent_step_index: int | None = None
    parent_total_steps: int | None = None
    status: str = "completed"
    hidden: bool = False
    is_pre_prompt_step: bool = False
    embedded_workflow_name: str | None = None
    artifacts_dir: str | None = None
    diff_path: str | None = None
    response_path: str | None = None
    error: str | None = None
    traceback: str | None = None
    model: str | None = None
    llm_provider: str | None = None
    reasoning_effort: str | None = None
    model_alias: str | None = None
    model_alias_trail: list[str] = field(default_factory=list)
    model_alias_origin: str | None = None
    output: dict[str, Any] | None = None
    output_types: dict[str, str] | None = None


@dataclass(frozen=True)
class PlanPathMarkerWire:
    """Compact projection of ``plan_path.json``.

    The TUI workflow loader reads the ``plan_path`` field to surface a
    plan link on the WORKFLOW-typed agent.
    """

    plan_path: str | None = None


@dataclass(frozen=True)
class UsedMacroWire:
    """Compact projection of one launch-boundary ``macros.json`` entry.

    The scanner collapses entries by ``name``, so ``references`` counts how
    many argument variants of that name the launch prompt referenced. The
    Macro statistics rollup aggregates these in Rust; Python mirrors the
    field so scan records round-trip without dropping it.
    """

    name: str
    kind: str = "unknown"
    tags: list[str] = field(default_factory=list)
    references: int = 0


_WAIT_TURN_LAZY_EXPORTS = frozenset(
    {
        "WaitTurnBindingWire",
        "wait_turn_bindings_from_payload",
        "wait_turn_bindings_from_value",
    }
)
_WAIT_IDENTITY_LAZY_EXPORTS = frozenset(
    {
        "BareWaitWire",
        "WaitIdentityTargetWire",
        "bare_wait_from_payload",
        "bare_wait_from_value",
        "wait_identity_targets_from_payload",
        "wait_identity_targets_from_value",
    }
)


def __getattr__(name: str) -> Any:
    """Load bound-turn and identity wait wires only when a caller names them."""
    if name in _WAIT_TURN_LAZY_EXPORTS:
        from sase.core.agent_scan_wire_markers_wait_turn import (
            WaitTurnBindingWire,
            wait_turn_bindings_from_payload,
            wait_turn_bindings_from_value,
        )

        exports: dict[str, Any] = {
            "WaitTurnBindingWire": WaitTurnBindingWire,
            "wait_turn_bindings_from_payload": wait_turn_bindings_from_payload,
            "wait_turn_bindings_from_value": wait_turn_bindings_from_value,
        }
        globals().update(exports)
        return exports[name]
    if name in _WAIT_IDENTITY_LAZY_EXPORTS:
        from sase.core.agent_scan_wire_markers_wait_identity import (
            BareWaitWire,
            WaitIdentityTargetWire,
            bare_wait_from_payload,
            bare_wait_from_value,
            wait_identity_targets_from_payload,
            wait_identity_targets_from_value,
        )

        exports = {
            "BareWaitWire": BareWaitWire,
            "WaitIdentityTargetWire": WaitIdentityTargetWire,
            "bare_wait_from_payload": bare_wait_from_payload,
            "bare_wait_from_value": bare_wait_from_value,
            "wait_identity_targets_from_payload": wait_identity_targets_from_payload,
            "wait_identity_targets_from_value": wait_identity_targets_from_value,
        }
        globals().update(exports)
        return exports[name]
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


# Symvision cannot see Python's module-level lazy lookup hook.
_PACKAGE_GETATTR = __getattr__


__all__ = [
    "AgentMetaWire",
    "CreatedEpicWire",
    "DoneMarkerWire",
    "FinalizerStatusInstanceWire",
    "FinalizerStatusRunnerWire",
    "FinalizerStatusSummaryWire",
    "PendingQuestionMarkerWire",
    "PlanPathMarkerWire",
    "PromptStepMarkerWire",
    "RunningMarkerWire",
    "UsedMacroWire",
    "WaitEpicFollowEntryWire",
    "WaitIdentityTargetWire",
    "WaitTurnBindingWire",
    "WaitingMarkerWire",
    "BareWaitWire",
    "WorkflowStateWire",
    "WorkflowStepStateWire",
    "created_epics_from_value",
    "finalizer_status_from_mapping",
    "wait_epic_follows_from_value",
    "wait_for_epics_of_from_value",
    "wait_turn_bindings_from_payload",
    "wait_turn_bindings_from_value",
    "wait_identity_targets_from_payload",
    "wait_identity_targets_from_value",
    "bare_wait_from_payload",
    "bare_wait_from_value",
]
