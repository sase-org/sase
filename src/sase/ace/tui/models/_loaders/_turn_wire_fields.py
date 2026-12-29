"""Map full monitor and gate wire records onto the loader helpers' arguments.

The full loader, selected-row hydration, and per-turn detail extraction all
read the same facts. Keeping the mapping here means a new wire field reaches
all three together.
"""

from __future__ import annotations

from typing import Any

from sase.core.agent_scan_wire import AgentMetaWire, DoneMarkerWire
from sase.gate_turn.state import gate_prompt_requests_followup


def monitor_meta_fields(meta: AgentMetaWire) -> dict[str, Any]:
    """Return ``apply_monitor_meta`` arguments for *meta*, except the role."""
    turn = meta.agent_session_turn
    monitor_turn = turn if turn is not None and turn.kind == "monitor" else None
    monitor = monitor_turn.monitor if monitor_turn is not None else None
    return {
        "monitor_id": monitor_turn.id if monitor_turn is not None else None,
        "monitor_state": monitor_turn.state if monitor_turn is not None else None,
        "monitor_command": monitor.command if monitor is not None else None,
        "monitor_label": monitor_turn.label if monitor_turn is not None else None,
        "monitor_start_status": (
            monitor_turn.start_status if monitor_turn is not None else None
        ),
        "monitor_stop_status": (
            monitor_turn.stop_status if monitor_turn is not None else None
        ),
        "monitor_exit_code": monitor.exit_code if monitor is not None else None,
        "monitor_supervisor_identity": (
            monitor.supervisor_identity if monitor is not None else None
        ),
        "monitor_cwd": monitor.cwd if monitor is not None else None,
        "monitor_reason": monitor_turn.reason if monitor_turn is not None else None,
        "monitor_next_action": (
            monitor_turn.next_action if monitor_turn is not None else None
        ),
        "monitor_next_output": (
            monitor_turn.next_output if monitor_turn is not None else None
        ),
        "monitor_next_model": (
            monitor_turn.next_model if monitor_turn is not None else None
        ),
        "monitor_completion_ref": (
            monitor_turn.completion_ref if monitor_turn is not None else None
        ),
        "monitor_profile": (monitor_turn.profile if monitor_turn is not None else None),
        "monitor_policy_digest": (
            monitor_turn.policy_digest if monitor_turn is not None else None
        ),
        "monitor_timeout_seconds": (
            monitor_turn.timeout_seconds if monitor_turn is not None else None
        ),
        "monitor_idle_timeout_seconds": (
            monitor.idle_timeout_seconds if monitor is not None else None
        ),
        "monitor_output_truncated": (
            monitor_turn.output_truncated if monitor_turn is not None else None
        ),
        "monitor_diagnostic_manifest_ref": meta.monitor_diagnostic_manifest_ref,
        "monitor_retained_log_ref": meta.monitor_retained_log_ref,
        "continuation_monitor_result_id": meta.continuation_monitor_result_id,
        "continuation_monitor_result_ref": meta.continuation_monitor_result_ref,
        "continuation_checkpoint_ref": meta.continuation_checkpoint_ref,
        "continuation_node_ref": meta.continuation_node_ref,
        "continuation_manifest_ref": meta.continuation_manifest_ref,
        "monitor_budget_decision_path": (
            meta.continuation_budget_decision_path
            or meta.monitor_followup_budget_decision_path
        ),
        "monitor_followup_outcome": (
            monitor_turn.followup_outcome if monitor_turn is not None else None
        ),
        "monitor_followup_error": (
            monitor_turn.followup_error if monitor_turn is not None else None
        ),
        "monitor_followup_agent": (
            monitor_turn.followup_agent if monitor_turn is not None else None
        ),
        "monitor_followup_degraded_reason": (
            monitor_turn.followup_degraded_reason if monitor_turn is not None else None
        ),
        "monitor_followup_prompt_path": (
            monitor_turn.followup_prompt_path if monitor_turn is not None else None
        ),
        "monitor_host_completion_status": (
            monitor_turn.host_completion_status if monitor_turn is not None else None
        ),
        "monitor_host_completion_message": (
            monitor_turn.host_completion_message if monitor_turn is not None else None
        ),
        "monitor_host_completion_reason": (
            monitor_turn.host_completion_reason if monitor_turn is not None else None
        ),
    }


def gate_meta_fields(meta: AgentMetaWire) -> dict[str, Any]:
    """Return ``apply_gate_meta`` arguments for *meta*, except the role."""
    turn = meta.agent_session_turn
    gate_turn = turn if turn is not None and turn.kind == "gate" else None
    gate = gate_turn.gate if gate_turn is not None else None
    return {
        "gate_id": gate_turn.id if gate_turn is not None else None,
        "gate_kind": gate.kind if gate is not None else None,
        "gate_state": gate_turn.state if gate_turn is not None else None,
        "gate_start_status": (
            gate_turn.start_status if gate_turn is not None else None
        ),
        "gate_stop_status": gate_turn.stop_status if gate_turn is not None else None,
        "gate_accent": gate.accent if gate is not None else None,
        "gate_output_path": gate_turn.output_path if gate_turn is not None else None,
        "gate_output_truncated": (
            gate_turn.output_truncated if gate_turn is not None else None
        ),
        "gate_creator_agent": gate.creator_agent if gate is not None else None,
        "gate_followup_agent": (
            gate_turn.followup_agent if gate_turn is not None else None
        ),
        "gate_followup_requested": (
            gate_prompt_requests_followup(gate_turn.next_action)
            if gate_turn is not None
            else None
        ),
        "gate_next_action": gate_turn.next_action if gate_turn is not None else None,
        "gate_next_fork": gate.next_fork if gate is not None else None,
        "gate_next_output": gate_turn.next_output if gate_turn is not None else None,
        "gate_next_model": gate_turn.next_model if gate_turn is not None else None,
        "gate_followup_outcome": (
            gate_turn.followup_outcome if gate_turn is not None else None
        ),
        "gate_followup_error": (
            gate_turn.followup_error if gate_turn is not None else None
        ),
        "gate_followup_degraded_reason": (
            gate_turn.followup_degraded_reason if gate_turn is not None else None
        ),
        "gate_followup_prompt_path": (
            gate_turn.followup_prompt_path if gate_turn is not None else None
        ),
        "gate_elapsed_seconds": (
            gate_turn.elapsed_seconds if gate_turn is not None else None
        ),
        "gate_label": gate_turn.label if gate_turn is not None else None,
        "gate_reason": gate_turn.reason if gate_turn is not None else None,
        "gate_timeout_seconds": (
            gate_turn.timeout_seconds if gate_turn is not None else None
        ),
        "gate_request_fingerprint": (
            gate_turn.request_fingerprint if gate_turn is not None else None
        ),
        "gate_workspace_policy": gate.workspace_policy if gate is not None else None,
        "gate_bundle_path": gate.bundle_path if gate is not None else None,
        "gate_notification_id": gate.notification_id if gate is not None else None,
        "gate_decision_path": gate.decision_path if gate is not None else None,
    }


def monitor_done_fields(done: DoneMarkerWire) -> dict[str, Any]:
    """Return ``apply_monitor_done`` arguments for a ``monitored`` marker."""
    turn = done.agent_session_turn
    done_monitor_turn = turn if turn is not None and turn.kind == "monitor" else None
    done_monitor = done_monitor_turn.monitor if done_monitor_turn is not None else None
    return {
        "monitor_state": (
            done_monitor_turn.state if done_monitor_turn is not None else None
        ),
        "monitor_exit_code": (
            done_monitor.exit_code if done_monitor is not None else None
        ),
        "status_label": done.status_label,
        "monitor_followup_outcome": (
            done_monitor_turn.followup_outcome
            if done_monitor_turn is not None
            else None
        ),
        "monitor_followup_error": (
            done_monitor_turn.followup_error if done_monitor_turn is not None else None
        ),
        "monitor_followup_agent": (
            done_monitor_turn.followup_agent if done_monitor_turn is not None else None
        ),
        "monitor_followup_degraded_reason": (
            done_monitor_turn.followup_degraded_reason
            if done_monitor_turn is not None
            else None
        ),
        "monitor_followup_prompt_path": (
            done_monitor_turn.followup_prompt_path
            if done_monitor_turn is not None
            else None
        ),
        "monitor_host_completion_status": (
            done_monitor_turn.host_completion_status
            if done_monitor_turn is not None
            else None
        ),
        "monitor_host_completion_message": (
            done_monitor_turn.host_completion_message
            if done_monitor_turn is not None
            else None
        ),
        "monitor_host_completion_reason": (
            done_monitor_turn.host_completion_reason
            if done_monitor_turn is not None
            else None
        ),
        "monitor_diagnostic_manifest_ref": done.monitor_diagnostic_manifest_ref,
        "monitor_retained_log_ref": done.monitor_retained_log_ref,
        "continuation_monitor_result_id": done.continuation_monitor_result_id,
        "continuation_monitor_result_ref": done.continuation_monitor_result_ref,
        "continuation_checkpoint_ref": done.continuation_checkpoint_ref,
        "continuation_node_ref": done.continuation_node_ref,
        "continuation_manifest_ref": done.continuation_manifest_ref,
        "monitor_budget_decision_path": (
            done.continuation_budget_decision_path
            or done.monitor_followup_budget_decision_path
        ),
    }


def gate_done_fields(done: DoneMarkerWire) -> dict[str, Any]:
    """Return ``apply_gate_done`` arguments for a ``gated`` marker."""
    turn = done.agent_session_turn
    done_gate_turn = turn if turn is not None and turn.kind == "gate" else None
    done_gate = done_gate_turn.gate if done_gate_turn is not None else None
    return {
        "gate_id": done_gate_turn.id if done_gate_turn is not None else None,
        "gate_kind": done_gate.kind if done_gate is not None else None,
        "gate_state": done_gate_turn.state if done_gate_turn is not None else None,
        "gate_elapsed_seconds": (
            done_gate_turn.elapsed_seconds if done_gate_turn is not None else None
        ),
        "gate_output_path": (
            done_gate_turn.output_path if done_gate_turn is not None else None
        ),
        "gate_output_truncated": (
            done_gate_turn.output_truncated if done_gate_turn is not None else None
        ),
        "gate_bundle_path": done_gate.bundle_path if done_gate is not None else None,
        "gate_notification_id": (
            done_gate.notification_id if done_gate is not None else None
        ),
        "status_label": done.status_label,
        "gate_followup_outcome": (
            done_gate_turn.followup_outcome if done_gate_turn is not None else None
        ),
        "gate_followup_error": (
            done_gate_turn.followup_error if done_gate_turn is not None else None
        ),
        "gate_followup_degraded_reason": (
            done_gate_turn.followup_degraded_reason
            if done_gate_turn is not None
            else None
        ),
        "gate_followup_prompt_path": (
            done_gate_turn.followup_prompt_path if done_gate_turn is not None else None
        ),
    }
