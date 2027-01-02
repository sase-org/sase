"""Snapshot-backed loaders for completed agents."""

from typing import Any

from sase.agent.status_buckets import (
    EPIC_APPROVED_STATUS,
    LEGEND_APPROVED_STATUS,
    stopped_marker_status,
)
from sase.core.agent_scan_wire import (
    DONE_WORKFLOW_DIR_NAMES,
    DONE_WORKFLOW_DIR_PREFIXES,
    AgentArtifactRecordWire,
    AgentArtifactScanWire,
)
from sase.gate_turn.status import DEFAULT_GATE_TURN_SETTLED_STATUS
from sase.monitor_status import (
    DEFAULT_MONITOR_STOP_STATUS,
    clamp_monitor_status_or_default,
)

from ._done_common import (
    done_extra_files,
    lazy_done_instruction_bundle_files,
    enrich_agent_revert_state,
    enrich_missing_commit_metadata,
)
from ._meta_enrichment import (
    enrich_agent_from_meta_wire,
    enrich_agent_from_prompt_markers_wire,
)
from ._meta_enrichment_status import apply_hijack_done_marker
from ._meta_enrichment_identity import (
    apply_archive_source_machine,
    apply_imported_source_owner,
)
from ._meta_enrichment_gate import apply_gate_done
from ._meta_enrichment_monitor import apply_monitor_done
from .._timestamps import parse_timestamp_14_digit
from ..agent import Agent, AgentType
from ..stopped_turn import apply_stopped_done_marker


def is_done_record(record: AgentArtifactRecordWire) -> bool:
    """Return True iff *record* lives under a workflow dir that holds done agents."""
    name = record.workflow_dir_name
    if name in DONE_WORKFLOW_DIR_NAMES:
        return True
    return any(name.startswith(p) for p in DONE_WORKFLOW_DIR_PREFIXES)


def _apply_snapshot_auto_restart(
    agent: Agent,
    done: AgentArtifactRecordWire | Any,
) -> None:
    """Project the done-wire recovery object onto a snapshot agent row.

    An in-flight recovery promotes the row from ``FAILED`` to
    ``RESTARTING``; declined and stale-pending rows keep ``FAILED`` and
    carry their dim hint through the ``recovery_*`` fields. Provenance
    for same-name replacements arrives through the meta wire.
    """
    recovery = getattr(done, "recovery", None)
    if recovery is None:
        return
    from sase.agent.auto_restart.ux import RESTARTING_STATUS, apply_recovery_to_agent

    restarted = apply_recovery_to_agent(
        agent,
        state=getattr(recovery, "state", None),
        reason=getattr(recovery, "reason", None),
        reason_text=getattr(recovery, "reason_text", None),
        requested_at=getattr(recovery, "requested_at", None),
        updated_at=getattr(recovery, "updated_at", None),
        episode_id=getattr(recovery, "episode_id", None),
    )
    if restarted == RESTARTING_STATUS and agent.status == "FAILED":
        agent.status = RESTARTING_STATUS


def build_done_agent_from_record(
    record: AgentArtifactRecordWire,
    bug_by_cl_name: dict[str, str | None],
    cl_by_cl_name: dict[str, str | None],
) -> Agent | None:
    """Snapshot-aware mirror of :func:`_load_done_agent_for_dir`."""
    if not record.has_done_marker:
        return None
    done = record.done
    if done is None:
        return None
    timestamp_str = record.timestamp
    start_time = parse_timestamp_14_digit(timestamp_str)

    cl_name = done.cl_name or "unknown"
    outcome = done.outcome or "completed"
    if outcome == "noop":
        return None
    if outcome in {"failed", "epic_launch_failed"}:
        if outcome == "failed" and done.retried_as_timestamp:
            status = "FAILED (RETRIED)"
        else:
            status = "FAILED"
        error_message = done.error or (
            "Epic launch failed" if outcome == "epic_launch_failed" else None
        )
        error_traceback = done.traceback
    elif outcome == "monitored":
        status = clamp_monitor_status_or_default(
            done.status_label, default=DEFAULT_MONITOR_STOP_STATUS
        )
        error_message = done.error
        error_traceback = None
    elif outcome == "gated":
        status = done.status_label or DEFAULT_GATE_TURN_SETTLED_STATUS
        error_message = done.error
        error_traceback = None
    elif outcome == "hijacked":
        status = "HIJACKED"
        error_message = None
        error_traceback = None
    elif stopped_status := stopped_marker_status(
        outcome,
        status_label=done.status_label,
        repeat_stopped=done.repeat_stopped,
    ):
        # A skipped repeat slot keeps ``outcome: "completed"`` for %wait
        # cascading but renders as a non-error terminal STOPPED row (checked
        # before generic completed). A canceled turn uses ``outcome:
        # "stopped"``, which never satisfies a wait.
        status = stopped_status
        error_message = None
        error_traceback = None
    elif outcome == "plan_rejected":
        status = "PLAN REJECTED"
        error_message = None
        error_traceback = None
    elif outcome == "epic_approved":
        status = EPIC_APPROVED_STATUS
        error_message = None
        error_traceback = None
    elif outcome == "legend_approved":
        status = LEGEND_APPROVED_STATUS
        error_message = None
        error_traceback = None
    else:
        status = "DONE"
        error_message = None
        error_traceback = None
    extra_files = done_extra_files(
        done.plan_path,
        done.markdown_pdf_paths,
        done.image_paths,
        done.video_paths,
    )
    instruction_bundle_files = lazy_done_instruction_bundle_files(record.artifact_dir)

    agent = Agent(
        agent_type=AgentType.RUNNING,
        cl_name=cl_name,
        project_file=done.project_file or record.project_file,
        status=status,
        start_time=start_time,
        status_bucket=done.status_bucket,
        workflow=record.workflow_dir_name,
        raw_suffix=timestamp_str,
        response_path=done.response_path,
        diff_path=done.diff_path,
        extra_files=extra_files,
        instruction_bundle_files=instruction_bundle_files,
        plan_path=done.plan_path,
        archived_plan_path=done.plan_path,
        step_output=done.step_output,
        record_shape=record.record_shape,
        index_record_dir=record.artifact_dir,
        workspace_num=done.workspace_num,
        workspace_dir=done.workspace_dir,
        bug=bug_by_cl_name.get(cl_name),
        cl_num=cl_by_cl_name.get(cl_name),
        error_message=error_message,
        error_traceback=error_traceback,
        output_path=done.output_path,
        model=done.model,
        llm_provider=done.llm_provider,
        vcs_provider=done.vcs_provider,
        agent_name=done.name,
        hidden=bool(done.hidden),
        approve=bool(done.approve),
        monitor_stop_status=status if outcome == "monitored" else None,
        gate_stop_status=status if outcome == "gated" else None,
    )

    if done.retried_as_timestamp:
        agent.retried_as_timestamp = done.retried_as_timestamp
    if done.retry_chain_root_timestamp:
        agent.retry_chain_root_timestamp = done.retry_chain_root_timestamp
    if done.retry_error_category:
        agent.retry_error_category = done.retry_error_category

    enrich_agent_from_meta_wire(
        agent,
        record.agent_meta,
        record.waiting,
        record.pending_question,
        plan_path_marker=(
            record.plan_path.plan_path if record.plan_path is not None else None
        ),
        has_done_marker=record.has_done_marker,
    )
    apply_imported_source_owner(agent, done.imported_source_owner)
    apply_archive_source_machine(agent, done.source_machine)
    done_turn = done.agent_session_turn
    done_monitor_turn = (
        done_turn if done_turn is not None and done_turn.kind == "monitor" else None
    )
    done_monitor = done_monitor_turn.monitor if done_monitor_turn is not None else None
    done_gate_turn = (
        done_turn if done_turn is not None and done_turn.kind == "gate" else None
    )
    done_gate = done_gate_turn.gate if done_gate_turn is not None else None
    if outcome == "monitored":
        apply_monitor_done(
            agent,
            monitor_state=(
                done_monitor_turn.state if done_monitor_turn is not None else None
            ),
            monitor_exit_code=(
                done_monitor.exit_code if done_monitor is not None else None
            ),
            status_label=done.status_label,
            monitor_followup_outcome=(
                done_monitor_turn.followup_outcome
                if done_monitor_turn is not None
                else None
            ),
            monitor_followup_error=(
                done_monitor_turn.followup_error
                if done_monitor_turn is not None
                else None
            ),
            monitor_followup_agent=(
                done_monitor_turn.followup_agent
                if done_monitor_turn is not None
                else None
            ),
            monitor_followup_degraded_reason=(
                done_monitor_turn.followup_degraded_reason
                if done_monitor_turn is not None
                else None
            ),
            monitor_followup_prompt_path=(
                done_monitor_turn.followup_prompt_path
                if done_monitor_turn is not None
                else None
            ),
            monitor_host_completion_status=(
                done_monitor_turn.host_completion_status
                if done_monitor_turn is not None
                else None
            ),
            monitor_host_completion_message=(
                done_monitor_turn.host_completion_message
                if done_monitor_turn is not None
                else None
            ),
            monitor_host_completion_reason=(
                done_monitor_turn.host_completion_reason
                if done_monitor_turn is not None
                else None
            ),
            monitor_diagnostic_manifest_ref=done.monitor_diagnostic_manifest_ref,
            monitor_retained_log_ref=done.monitor_retained_log_ref,
            continuation_monitor_result_id=done.continuation_monitor_result_id,
            continuation_monitor_result_ref=done.continuation_monitor_result_ref,
            continuation_checkpoint_ref=done.continuation_checkpoint_ref,
            continuation_node_ref=done.continuation_node_ref,
            continuation_manifest_ref=done.continuation_manifest_ref,
            monitor_budget_decision_path=(
                done.continuation_budget_decision_path
                or done.monitor_followup_budget_decision_path
            ),
        )
    elif outcome == "gated":
        apply_gate_done(
            agent,
            gate_id=done_gate_turn.id if done_gate_turn is not None else None,
            gate_kind=done_gate.kind if done_gate is not None else None,
            gate_state=done_gate_turn.state if done_gate_turn is not None else None,
            gate_elapsed_seconds=(
                done_gate_turn.elapsed_seconds if done_gate_turn is not None else None
            ),
            gate_output_path=(
                done_gate_turn.output_path if done_gate_turn is not None else None
            ),
            gate_output_truncated=(
                done_gate_turn.output_truncated if done_gate_turn is not None else None
            ),
            gate_bundle_path=done_gate.bundle_path if done_gate is not None else None,
            gate_notification_id=(
                done_gate.notification_id if done_gate is not None else None
            ),
            status_label=done.status_label,
            gate_followup_outcome=(
                done_gate_turn.followup_outcome if done_gate_turn is not None else None
            ),
            gate_followup_error=(
                done_gate_turn.followup_error if done_gate_turn is not None else None
            ),
            gate_followup_degraded_reason=(
                done_gate_turn.followup_degraded_reason
                if done_gate_turn is not None
                else None
            ),
            gate_followup_prompt_path=(
                done_gate_turn.followup_prompt_path
                if done_gate_turn is not None
                else None
            ),
        )
    if outcome == "hijacked":
        apply_hijack_done_marker(agent, done.recovery)
    else:
        _apply_snapshot_auto_restart(agent, done)
    enrich_agent_from_prompt_markers_wire(agent, record.prompt_steps)
    enrich_missing_commit_metadata(agent, record.artifact_dir)
    enrich_agent_revert_state(agent, record.artifact_dir)
    apply_stopped_done_marker(
        agent,
        outcome=outcome,
        status_label=done.status_label,
        repeat_stopped=done.repeat_stopped,
        stop_reason=done.stop_reason,
    )
    return agent


def load_done_agents_from_snapshot(
    snapshot: AgentArtifactScanWire,
    bug_by_cl_name: dict[str, str | None],
    cl_by_cl_name: dict[str, str | None],
) -> list[Agent]:
    """Snapshot-aware mirror of :func:`load_done_agents`.

    Iterates pre-walked artifact records from a single
    :class:`AgentArtifactScanWire` instead of re-walking the filesystem.
    """
    agents: list[Agent] = []
    for record in snapshot.records:
        if not is_done_record(record):
            continue
        agent = build_done_agent_from_record(record, bug_by_cl_name, cl_by_cl_name)
        if agent is not None:
            agents.append(agent)
    return agents
