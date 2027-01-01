"""Compact-wire agent metadata enrichment shared by list row constructors.

Compact twin of :mod:`sase.ace.tui.models._loaders._meta_enrichment_wire`:
it mirrors every field assignment the full snapshot helper performs for
the facts the compact contract keeps, and skips the deferred detail
fields (linked repositories, output variables, status-bucket override,
held-by/hold-expiry, instruction manifests, monitor/gate command and
output payloads). Ordinary done and running rows share this adapter so
the two constructors cannot drift.

The adapter reads only compact wire dataclasses
(:mod:`sase.core.agent_scan_list_wire`) plus scalar helpers both paths
already share. It never calls the full-record Python decoder and never
builds full marker dataclasses.
"""

from __future__ import annotations

from sase.core.agent_scan_list_wire import (
    AgentArtifactListMetaWire,
    AgentArtifactListPendingQuestionWire,
    AgentArtifactListWaitingWire,
)
from sase.core.runner_slots import DEFAULT_WAIT_PRIORITY
from sase.gate_turn.state import is_real_gate_member
from sase.monitor_state import is_monitor_member_role
from sase.sdd.plan_tiers import cached_plan_tier

from ._meta_enrichment_common import (
    ACTIVE_ENRICHMENT_STATUSES,
    append_timestamp_values,
    apply_archive_source_machine,
    apply_gate_meta,
    apply_imported_source_owner,
    apply_monitor_meta,
    parent_timestamp_from_meta,
    parse_utc_to_local,
    pending_question_status_for_request_path,
    pending_review_window_active,
    plan_enrichment_status,
    refresh_agent_plan_path,
)
from ._meta_enrichment_status import apply_finalizer_status
from ..agent import Agent


def _compact_valid_multiplier(value: object) -> float | None:
    """Return *value* when it is a valid persisted multiplier, else None.

    Compact-local mirror of the full-wire helper: importing the private
    original across files would trip the unused-symbol linter.
    """
    if value is None or isinstance(value, bool):
        return None
    try:
        numeric = float(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return None
    from sase.macro.queue_directive import format_queue_capacity_multiplier

    try:
        formatted = format_queue_capacity_multiplier(numeric)
    except Exception:
        return None
    return numeric if formatted is not None else None


def _compact_meta_has_wait_directive(meta: AgentArtifactListMetaWire) -> bool:
    """Mirror ``wire_meta_has_wait_directive`` over compact meta facts."""

    return (
        bool(meta.wait_for)
        or bool(meta.wait_for_beads)
        or bool(meta.wait_for_hoods)
        or meta.wait_duration is not None
        or bool(meta.wait_until)
        or meta.queue_capacity is not None
        or meta.queue_capacity_multiplier is not None
        or meta.wait_priority is not None
        or meta.queue_weight_explicit
    )


def _compact_root_agent_session_name(
    meta: AgentArtifactListMetaWire,
) -> str | None:
    """Return the session-root name when *meta* identifies a plan-chain root."""
    from sase.plan_chain import PLAN_CHAIN_PLAN_SUFFIX, canonical_plan_chain_suffix

    role_suffix = canonical_plan_chain_suffix(meta.role_suffix)
    is_root = (
        meta.plan_chain_root
        or meta.agent_session_role == "root"
        or role_suffix == PLAN_CHAIN_PLAN_SUFFIX
    )
    if not is_root:
        return None
    if meta.agent_session:
        return meta.agent_session
    if meta.name:
        return meta.name
    return None


def _apply_compact_workflow_child_identity(
    agent: Agent,
    meta: AgentArtifactListMetaWire,
) -> None:
    """Derive concrete session identity for the main agent workflow step.

    Compact twin of
    :func:`sase.ace.tui.models._loaders._meta_enrichment_identity.apply_workflow_child_identity_from_meta_wire`:
    the compact wire carries every field that helper reads
    (``role_suffix``, ``plan_chain_root``, ``agent_session_role``,
    ``agent_session``, ``name``), so the derivation matches the full path.
    """
    from sase.plan_chain import (
        PLAN_CHAIN_PLAN_SUFFIX,
        agent_session_phase_name,
        agent_session_role_for_suffix,
        canonical_plan_chain_suffix,
    )

    from ._meta_enrichment_identity import is_main_workflow_agent_step

    if not is_main_workflow_agent_step(agent):
        return
    session_name = _compact_root_agent_session_name(meta)
    if session_name is None:
        return
    child_suffix = (
        canonical_plan_chain_suffix(meta.role_suffix) or PLAN_CHAIN_PLAN_SUFFIX
    )
    child_name = agent_session_phase_name(session_name, child_suffix)
    agent.agent_name = child_name
    agent.agent_session = session_name
    agent.agent_session_role = agent_session_role_for_suffix(child_suffix)
    agent.role_suffix = child_suffix


def enrich_agent_from_compact_meta(
    agent: Agent,
    meta: AgentArtifactListMetaWire | None,
    waiting: AgentArtifactListWaitingWire | None,
    pending_question: AgentArtifactListPendingQuestionWire | None = None,
    *,
    plan_path_marker: str | None = None,
    workflow_child: bool = False,
    has_done_marker: bool = False,
) -> None:
    """Apply compact list facts onto *agent* (snapshot-wire semantics).

    Mirrors :func:`enrich_agent_from_meta_wire` for every kept field,
    including the ``workflow_child`` identity split for prompt-step rows.
    Deferred fields keep their ``Agent`` defaults so selected-record
    hydration (the workflow-cutover phase) can restore them later.
    """
    from sase._plan_gate_metadata import recorded_auto_covers_plan
    from sase.agent.auto_restart.ux import apply_provenance_to_agent

    # Imported lazily to keep sase.core.wait_epic_follow_view out of TUI startup.
    from sase.core.wait_epic_follow_view import epic_follow_views

    if plan_path_marker:
        agent.archived_plan_path = plan_path_marker
        agent.plan_path = plan_path_marker

    if meta is None:
        from ..agent_workspace_retention import load_agent_workspace_retention

        agent.workspace_retention = load_agent_workspace_retention(
            agent.get_artifacts_dir()
        )
        refresh_agent_plan_path(agent)
        agent.refresh_raw_presented_agent_name()
        return

    agent.runner_slot_yielded = pending_question is not None
    from ..agent_commit_expectation import load_agent_commit_expectation
    from ..agent_workspace_retention import load_agent_workspace_retention

    artifacts_dir = agent.get_artifacts_dir()
    agent.workspace_retention = load_agent_workspace_retention(artifacts_dir)
    agent.commit_expectation = load_agent_commit_expectation(artifacts_dir)
    agent.process_identity = meta.process_identity
    agent.runner_claim_owner_key = meta.runner_claim_owner_key

    if meta.model:
        agent.model = meta.model
    if meta.llm_provider:
        agent.llm_provider = meta.llm_provider
    if meta.reasoning_effort:
        agent.reasoning_effort = meta.reasoning_effort
    if meta.model_alias:
        agent.model_alias = meta.model_alias
    agent.model_pacing = meta.model_pacing
    if meta.vcs_provider:
        agent.vcs_provider = meta.vcs_provider
    if meta.workspace_dir:
        agent.workspace_dir = meta.workspace_dir
    if meta.plan_path:
        agent.archived_plan_path = meta.plan_path
    if meta.sdd_plan_path:
        agent.sdd_plan_path = meta.sdd_plan_path
    if meta.epic_plan_ref:
        agent.epic_plan_ref = meta.epic_plan_ref
    if meta.bead_id:
        agent.bead_id = meta.bead_id
    if meta.epic_bead_id:
        agent.epic_bead_id = meta.epic_bead_id
    if meta.phase_bead_id:
        agent.phase_bead_id = meta.phase_bead_id
    if meta.created_epics:
        agent.created_epic_ids = tuple(
            entry.bead_id for entry in meta.created_epics if entry.bead_id
        )
    if not agent.diff_path and meta.commit_diff_path:
        agent.diff_path = meta.commit_diff_path
    if not workflow_child and meta.name:
        agent.agent_name = meta.name
    if meta.tribe:
        agent.tribe = meta.tribe
    if meta.agent_tab:
        agent.agent_tab = meta.agent_tab
    if meta.wait_for:
        agent.waiting_for = list(meta.wait_for)
    if meta.wait_for_beads:
        agent.waiting_for_beads = list(meta.wait_for_beads)
    if meta.wait_for_hoods:
        agent.waiting_for_hoods = list(meta.wait_for_hoods)
    if meta.wait_for_epics_of:
        agent.wait_for_epics_of = list(meta.wait_for_epics_of)
    if meta.wait_epic_follows:
        agent.wait_epic_follows = list(epic_follow_views(meta.wait_epic_follows))
    if meta.wait_turn_bindings:
        agent.wait_turn_bindings = list(meta.wait_turn_bindings)
    if meta.wait_identity_targets:
        agent.wait_identity_targets = list(meta.wait_identity_targets)
    if meta.bare_wait is not None:
        agent.bare_wait = meta.bare_wait
    agent.queue_weight = meta.queue_weight
    agent.queue_weight_explicit = meta.queue_weight_explicit
    agent.queue_weight_invalid = meta.queue_weight_invalid
    agent.queue_weight_error = meta.queue_weight_error
    agent.agent_role = meta.agent_role
    agent.role_grant = meta.role_grant
    agent.queue_roles = meta.queue_roles
    from ._meta_enrichment_identity import is_main_workflow_agent_step

    auto_action = meta.auto_approve_plan_action or None
    meta_auto_approved = agent.approve or bool(meta.approve) or bool(auto_action)
    if meta_auto_approved:
        meta_auto_approved = recorded_auto_covers_plan(
            auto_action,
            meta.auto_approve_argument,
            meta.plan_path,
        )
    apply_meta_approve = not workflow_child or is_main_workflow_agent_step(agent)
    if apply_meta_approve and auto_action:
        agent.auto_approve_plan_action = auto_action
        agent.approve = True
    if meta.plan_action:
        agent.plan_action = meta.plan_action
    if meta.plan_committed is not None:
        agent.plan_committed = meta.plan_committed
    refresh_agent_plan_path(agent)
    if apply_meta_approve and meta.approve:
        agent.approve = True
    if meta.hidden:
        agent.hidden = True
    if not workflow_child and meta.role_suffix:
        agent.role_suffix = meta.role_suffix
    if not workflow_child:
        if meta.agent_session:
            agent.agent_session = meta.agent_session
        if meta.agent_session_role:
            agent.agent_session_role = meta.agent_session_role
        apply_imported_source_owner(agent, meta.imported_source_owner)
        apply_archive_source_machine(agent, meta.source_machine)
        if meta.agent_clan:
            agent.agent_clan = meta.agent_clan
        if meta.agent_clan_generation:
            agent.agent_clan_generation = meta.agent_clan_generation
        if meta.clan_tribe:
            agent.clan_tribe = meta.clan_tribe
        if meta.clan_summary:
            agent.clan_summary = meta.clan_summary
        agent.agent_session_parallel = meta.agent_session_parallel
    if not workflow_child and meta.plan_chain_root:
        agent.plan_chain_root = True
    if workflow_child:
        _apply_compact_workflow_child_identity(agent, meta)
    if agent.parent_timestamp is None:
        parent_timestamp = parent_timestamp_from_meta(
            agent,
            meta.parent_timestamp,
            workflow_child=workflow_child,
        )
        if parent_timestamp is not None:
            agent.parent_timestamp = parent_timestamp
    if meta.workspace_num is not None and agent.workspace_num is None:
        agent.workspace_num = meta.workspace_num

    if meta.retry_of_timestamp:
        agent.retry_of_timestamp = meta.retry_of_timestamp
    if meta.retry_attempt is not None:
        agent.retry_attempt = meta.retry_attempt
    if meta.retry_chain_root_timestamp:
        agent.retry_chain_root_timestamp = meta.retry_chain_root_timestamp
    if meta.retried_as_timestamp:
        agent.retried_as_timestamp = meta.retried_as_timestamp
    if meta.retry_terminal:
        agent.retry_terminal = True
    if meta.retry_error_category:
        agent.retry_error_category = meta.retry_error_category

    append_timestamp_values(meta.plan_submitted_at, agent.plan_times)
    if meta.epic_started_at:
        try:
            agent.epic_time = parse_utc_to_local(meta.epic_started_at)
        except ValueError:
            pass
    feedback_times = append_timestamp_values(
        meta.feedback_submitted_at, agent.feedback_times
    )
    if meta.plan_path:
        for timestamp in feedback_times:
            agent.feedback_plan_paths[timestamp] = meta.plan_path
    append_timestamp_values(meta.questions_submitted_at, agent.questions_times)
    if meta.question_request_path:
        agent.question_request_path = meta.question_request_path
    if meta.question_response_path:
        agent.question_response_path = meta.question_response_path
    if meta.question_session_id:
        agent.question_session_id = meta.question_session_id
    for ts in meta.retry_started_at:
        try:
            agent.retry_times.append(parse_utc_to_local(ts))
        except ValueError:
            continue
    if meta.run_started_at:
        try:
            agent.run_start_time = parse_utc_to_local(meta.run_started_at)
            if agent.status == "STARTING":
                agent.status = "RUNNING"
        except ValueError:
            pass
    elif meta.wait_completed_at and agent.status == "STARTING":
        agent.status = "RUNNING"
    if meta.stopped_at:
        try:
            agent.stop_time = parse_utc_to_local(meta.stopped_at)
        except ValueError:
            pass

    if meta.wait_completed_at or (
        _compact_meta_has_wait_directive(meta)
        and (
            agent.run_start_time is not None
            or agent.stop_time is not None
            or agent.status not in ACTIVE_ENRICHMENT_STATUSES
        )
    ):
        agent.wait_start_time = agent.start_time

    # waiting.json overrides active display states and updates wait fields.
    # The compact waiting wire carries no legacy ``wait_runners`` aliases
    # and no held-by/hold-expiry facts (filesystem overlay owns those);
    # otherwise the override mirrors the full-wire helper exactly.
    if waiting is not None and agent.status in ACTIVE_ENRICHMENT_STATUSES:
        agent.status = "WAITING"
        agent.wait_start_time = agent.start_time
        if waiting.waiting_for:
            agent.waiting_for = list(waiting.waiting_for)
        if waiting.wait_for_beads:
            agent.waiting_for_beads = list(waiting.wait_for_beads)
        if waiting.wait_for_hoods:
            agent.waiting_for_hoods = list(waiting.wait_for_hoods)
        if waiting.wait_for_epics_of:
            agent.wait_for_epics_of = list(waiting.wait_for_epics_of)
        if waiting.wait_epic_follows:
            agent.wait_epic_follows = list(epic_follow_views(waiting.wait_epic_follows))
        if waiting.wait_turn_bindings:
            agent.wait_turn_bindings = list(waiting.wait_turn_bindings)
        if waiting.wait_identity_targets:
            agent.wait_identity_targets = list(waiting.wait_identity_targets)
        if waiting.wait_duration is not None:
            agent.wait_duration = waiting.wait_duration
        if waiting.wait_until:
            agent.wait_until = waiting.wait_until
        if waiting.queue_capacity is not None:
            agent.set_queue_capacity(
                waiting.queue_capacity,
                explicit=waiting.queue_capacity_explicit,
            )
        else:
            waiting_multiplier = _compact_valid_multiplier(
                waiting.queue_capacity_multiplier
            )
            if waiting_multiplier is not None:
                agent.set_queue_capacity(None, multiplier=waiting_multiplier)
            else:
                agent.set_queue_capacity(
                    None,
                    explicit=waiting.queue_capacity_explicit,
                )
        agent.wait_priority = waiting.wait_priority
        agent.wait_priority_explicit = (
            waiting.wait_priority_explicit
            if waiting.wait_priority_explicit is not None
            else (
                waiting.wait_priority is not None
                and waiting.wait_priority != DEFAULT_WAIT_PRIORITY
            )
        )
        if waiting.queue_weight is not None or waiting.queue_weight_invalid:
            agent.queue_weight = waiting.queue_weight
            agent.queue_weight_explicit = waiting.queue_weight_explicit
            agent.queue_weight_invalid = waiting.queue_weight_invalid
            agent.queue_weight_error = waiting.queue_weight_error
        agent.slot_requested_at = waiting.slot_requested_at

    if agent.wait_duration is None and meta.wait_duration is not None:
        agent.wait_duration = meta.wait_duration
    if agent.wait_until is None and meta.wait_until:
        agent.wait_until = meta.wait_until
    if (
        agent.queue_capacity is None
        and agent.queue_capacity_multiplier is None
        and type(meta.queue_capacity) is int
        and meta.queue_capacity >= 0
    ):
        agent.set_queue_capacity(
            meta.queue_capacity,
            explicit=meta.queue_capacity_explicit,
        )
    elif agent.queue_capacity is None and agent.queue_capacity_multiplier is None:
        meta_multiplier = _compact_valid_multiplier(meta.queue_capacity_multiplier)
        if meta_multiplier is not None:
            agent.set_queue_capacity(None, multiplier=meta_multiplier)
    if (
        agent.wait_priority is None
        and type(meta.wait_priority) is int
        and meta.wait_priority >= 0
    ):
        agent.wait_priority = meta.wait_priority
        agent.wait_priority_explicit = True

    # pending_question.json: marker presence flips active rows to QUESTION,
    # or ANSWERED once the user's question_response.json has landed. A
    # simultaneous waiting marker wins because it means the answered root
    # is queued to reacquire its runner slot before resuming.
    if pending_question is not None and agent.status in ACTIVE_ENRICHMENT_STATUSES:
        agent.status = pending_question_status_for_request_path(
            pending_question.request_path
        )

    if meta.plan:
        plan_submitted = bool(meta.plan_submitted_at)
        eligible = agent.status in ACTIVE_ENRICHMENT_STATUSES
        if not eligible and agent.status == "DONE":
            # The compact turn projection only exposes gate_id-style
            # window facts for turn rows, so those two window conditions
            # are tolerantly treated as absent here; the stopped_at,
            # done-marker, and pid-liveness conditions still bound the
            # window (see pending_review_window_active docstring).
            eligible = pending_review_window_active(
                plan_submitted=plan_submitted,
                plan_approved=meta.plan_approved,
                plan_action=meta.plan_action,
                auto_approved=meta_auto_approved,
                gate_id=None,
                gate_member_agent_name=None,
                stopped_at=meta.stopped_at,
                has_done_marker=has_done_marker,
                pid=agent.pid,
            )
        if eligible:
            plan_status = plan_enrichment_status(
                plan_approved=meta.plan_approved,
                plan_action=meta.plan_action,
                plan_submitted=plan_submitted,
                auto_approved=meta_auto_approved,
                plan_tier=(
                    cached_plan_tier(meta.plan_path)
                    if (
                        (
                            plan_submitted
                            and not meta.plan_approved
                            and not meta_auto_approved
                        )
                        or (meta.plan_approved and meta.plan_action == "epic")
                        or meta.plan_action == "epic_failed"
                    )
                    else None
                ),
                plan_committed=meta.plan_committed,
            )
            if plan_status is not None:
                agent.status = plan_status

    turn = meta.agent_session_turn
    monitor_turn = turn if turn is not None and turn.kind == "monitor" else None
    monitor = monitor_turn.monitor if monitor_turn is not None else None
    gate_turn = turn if turn is not None and turn.kind == "gate" else None
    gate = gate_turn.gate if gate_turn is not None else None

    apply_monitor_meta(
        agent,
        monitor_id=monitor_turn.id if monitor_turn is not None else None,
        monitor_state=monitor_turn.state if monitor_turn is not None else None,
        monitor_command=None,
        monitor_label=monitor_turn.label if monitor_turn is not None else None,
        monitor_start_status=(
            monitor_turn.start_status if monitor_turn is not None else None
        ),
        monitor_stop_status=(
            monitor_turn.stop_status if monitor_turn is not None else None
        ),
        monitor_exit_code=monitor.exit_code if monitor is not None else None,
        monitor_supervisor_identity=(
            meta.process_identity
            if meta is not None and monitor_turn is not None
            else None
        ),
        monitor_cwd=None,
        monitor_reason=None,
        monitor_next_action=None,
        monitor_next_output=None,
        monitor_next_model=None,
        monitor_completion_ref=None,
        monitor_profile=None,
        monitor_policy_digest=None,
        monitor_timeout_seconds=None,
        monitor_idle_timeout_seconds=None,
        monitor_output_truncated=None,
        monitor_diagnostic_manifest_ref=None,
        monitor_retained_log_ref=None,
        continuation_monitor_result_id=None,
        continuation_monitor_result_ref=None,
        continuation_checkpoint_ref=None,
        continuation_node_ref=None,
        continuation_manifest_ref=None,
        monitor_budget_decision_path=None,
        monitor_followup_outcome=(
            monitor_turn.followup_outcome if monitor_turn is not None else None
        ),
        monitor_followup_error=(
            monitor_turn.followup_error if monitor_turn is not None else None
        ),
        monitor_followup_agent=(
            monitor_turn.followup_agent if monitor_turn is not None else None
        ),
        monitor_followup_degraded_reason=(
            monitor_turn.followup_degraded_reason if monitor_turn is not None else None
        ),
        monitor_followup_prompt_path=None,
        monitor_host_completion_status=(
            monitor_turn.host_completion_status if monitor_turn is not None else None
        ),
        monitor_host_completion_message=None,
        monitor_host_completion_reason=None,
        monitor_member=is_monitor_member_role(
            agent.agent_session_role,
            agent.role_suffix,
        ),
    )
    apply_gate_meta(
        agent,
        gate_id=gate_turn.id if gate_turn is not None else None,
        gate_kind=gate.kind if gate is not None else None,
        gate_state=gate_turn.state if gate_turn is not None else None,
        gate_start_status=(gate_turn.start_status if gate_turn is not None else None),
        gate_stop_status=gate_turn.stop_status if gate_turn is not None else None,
        gate_accent=gate.accent if gate is not None else None,
        gate_output_path=None,
        gate_output_truncated=None,
        gate_creator_agent=None,
        gate_followup_agent=(
            gate_turn.followup_agent if gate_turn is not None else None
        ),
        gate_followup_requested=(
            gate_turn.followup_requested if gate_turn is not None else None
        ),
        gate_next_action=None,
        gate_next_fork=None,
        gate_next_output=None,
        gate_next_model=None,
        gate_followup_outcome=(
            gate_turn.followup_outcome if gate_turn is not None else None
        ),
        gate_followup_error=(
            gate_turn.followup_error if gate_turn is not None else None
        ),
        gate_followup_degraded_reason=(
            gate_turn.followup_degraded_reason if gate_turn is not None else None
        ),
        gate_followup_prompt_path=None,
        gate_elapsed_seconds=None,
        gate_label=gate_turn.label if gate_turn is not None else None,
        gate_reason=None,
        gate_timeout_seconds=None,
        gate_request_fingerprint=None,
        gate_workspace_policy=None,
        gate_bundle_path=gate.bundle_path if gate is not None else None,
        gate_notification_id=gate.notification_id if gate is not None else None,
        gate_decision_path=None,
        gate_member=is_real_gate_member(
            agent.agent_session_role,
            gate_turn.id if gate_turn is not None else None,
        ),
    )
    if gate_turn is not None and gate_turn.id:
        try:
            from sase.core.agent_scan_wire_agent_session_turn import (
                gate_failure_to_dict,
            )
            from sase.gate_turn.execution_failure import (
                apply_member_failure_to_agent,
            )

            wire_failure = (
                gate_failure_to_dict(gate.failure) if gate is not None else None
            )
            # Compact projection carries the same wire failure; no per-row
            # filesystem fallback.
            apply_member_failure_to_agent(agent, wire_failure)
        except Exception:
            pass

    apply_finalizer_status(agent, meta.finalizer_status)

    apply_provenance_to_agent(agent, meta.auto_restart)

    from ..agent_escalation_presentation import apply_lineage_from_meta

    apply_lineage_from_meta(agent, {"escalation_lineage": meta.escalation_lineage})

    agent.refresh_raw_presented_agent_name()
