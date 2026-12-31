"""Create the monitor member's artifacts directory."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from sase.continuation_capture.rollout import (
    MONITOR_CONTINUATION_PROTOCOL_FIELD,
    MONITOR_CONTINUATION_PROTOCOL_LEGACY,
)
from sase.core.runner_slots import (
    MONITOR_INHERITED_QUEUE_WEIGHT_EXPLICIT_KEY,
    MONITOR_INHERITED_QUEUE_WEIGHT_KEY,
    MONITOR_QUEUE_WEIGHT_OVERRIDDEN_KEY,
)
from sase.core.runner_slots.role_grant import (
    held_role_grant,
    without_role_grant,
)
from sase.turns.member import create_agent_session_turn_member

_MONITOR_INHERITED_METADATA_FIELDS = (
    "agent_clan",
    "agent_clan_generation",
    "agent_tab",
    "queue_weight",
    "queue_weight_explicit",
    "agent_role",
    "runner_claim_owner_key",
)


def create_monitor_member(
    project_name: str,
    base_meta: dict[str, Any],
    *,
    lane: str,
    suffix: str,
    prev_artifacts_timestamp: str,
    workspace_num: int | None,
    monitor_id: str,
    command: str,
    cwd: str,
    label: str,
    reason: str,
    next_action: str | None,
    start_status: str,
    stop_status: str,
    timeout_seconds: float,
    tail_lines: int,
    next_output: str,
    request_fingerprint: str,
    idle_timeout_seconds: float = 0.0,
    starter_agent: str | None = None,
    next_model: str | None = None,
    execution_argv: Sequence[str] | None = None,
    completion_ref: str | None = None,
    profile: str | None = None,
    policy_digest: str | None = None,
    checkpoint_ref: str | None = None,
    starter_artifacts_dir: str | None = None,
    parent_node_ids: Sequence[str] = (),
    continuation_protocol: str = MONITOR_CONTINUATION_PROTOCOL_LEGACY,
    queue_weight_override: float | None = None,
    monitor_state: str = "running",
    staged_id: str | None = None,
) -> str:
    """Create a monitor agent-session member's artifacts directory.

    Inherits ``create_followup_artifacts()``-shaped metadata from the
    selected parent artifact (model, provider, workspace, Patch/bead
    lineage, ...) so a later follow-up agent inherits it too, then layers
    on the ``monitor_*`` fields that describe the supervised command
    itself.

    ``queue_weight_override``, when given, replaces the inherited
    ``queue_weight`` with an explicitly authored value (host epic-launch
    supervision uses ``0`` so it starts without consuming weighted runner
    capacity) instead of the parent's own weight. A role granted to the
    parent works the same way, with the granted weight.
    """
    monitor_metadata: dict[str, Any] = {
        "monitor_id": monitor_id,
        "proc_id": monitor_id,
        # The selected agent's pid is not this new named proc's pid.  Keep
        # it empty until the detached supervisor reports its real pid.
        "pid": None,
        "monitor_command": command,
        "monitor_cwd": cwd,
        "monitor_label": label,
        "monitor_reason": reason,
        "monitor_start_status": start_status,
        "monitor_stop_status": stop_status,
        "monitor_timeout_seconds": timeout_seconds,
        "monitor_tail_lines": tail_lines,
        "monitor_next_output": next_output,
        "monitor_state": monitor_state,
        "monitor_settled": False,
        "monitor_request_fingerprint": request_fingerprint,
        MONITOR_CONTINUATION_PROTOCOL_FIELD: continuation_protocol,
    }
    if idle_timeout_seconds > 0:
        monitor_metadata["monitor_idle_timeout_seconds"] = idle_timeout_seconds
    if next_action:
        monitor_metadata["monitor_next_action"] = next_action
    if next_model:
        monitor_metadata["monitor_next_model"] = next_model
    if starter_agent:
        monitor_metadata["monitor_starter_agent"] = starter_agent
    if execution_argv:
        monitor_metadata["monitor_execution_argv"] = [
            str(part) for part in execution_argv
        ]
    if completion_ref:
        monitor_metadata["monitor_completion_ref"] = completion_ref
    if profile:
        monitor_metadata["monitor_profile"] = profile
    if policy_digest:
        monitor_metadata["monitor_policy_digest"] = policy_digest
    if checkpoint_ref:
        monitor_metadata["continuation_checkpoint_ref"] = checkpoint_ref
    if starter_artifacts_dir:
        monitor_metadata["monitor_starter_artifacts_dir"] = starter_artifacts_dir
    if parent_node_ids:
        monitor_metadata["continuation_parent_node_ids"] = [
            str(node_id) for node_id in parent_node_ids if str(node_id)
        ]
    if staged_id:
        monitor_metadata["monitor_staged_id"] = staged_id
    grant = held_role_grant(base_meta)
    if grant is not None:
        # The monitor runs the heavy command, so it keeps the granted units. The
        # turn after it starts from the weight and role before the grant.
        base_meta = without_role_grant(base_meta)
        if queue_weight_override is None:
            queue_weight_override = grant["weight"]
    if queue_weight_override is not None:
        monitor_metadata[MONITOR_QUEUE_WEIGHT_OVERRIDDEN_KEY] = True
        if "queue_weight" in base_meta:
            monitor_metadata[MONITOR_INHERITED_QUEUE_WEIGHT_KEY] = base_meta[
                "queue_weight"
            ]
            monitor_metadata[MONITOR_INHERITED_QUEUE_WEIGHT_EXPLICIT_KEY] = (
                base_meta.get("queue_weight_explicit") is True
            )
        monitor_metadata["queue_weight"] = queue_weight_override
        monitor_metadata["queue_weight_explicit"] = True

    return create_agent_session_turn_member(
        project_name,
        base_meta,
        agent_session=lane,
        suffix=suffix,
        prev_artifacts_timestamp=prev_artifacts_timestamp,
        workspace_num=workspace_num,
        turn_kind="monitor",
        agent_session_role="monitor",
        metadata=monitor_metadata,
        inherited_metadata_fields=_MONITOR_INHERITED_METADATA_FIELDS,
        prev_artifacts_dir=starter_artifacts_dir,
    )


__all__ = ["create_monitor_member"]
