"""Settle monitor follow-up ownership and write terminal markers."""

from __future__ import annotations

from contextlib import AbstractContextManager, nullcontext
from typing import Any

from sase.agent._user_kill_intent import read_recorded_scratch_key
from sase.axe.agent_meta import write_agent_meta_atomic
from sase.axe.run_agent_exec_markers import write_done_marker_and_update_index
from sase.bead.epic_launch_handoff import publish_deferred_monitor_completion
from sase.core.agent_artifact_index_lifecycle import (
    update_agent_artifact_index_for_marker_mutation,
)
from sase.monitor_interrupt import INTERRUPT_META_FIELD
from sase.monitor_state import monitor_state_bucket
from sase.monitor_status import clamp_monitor_status_or_default
from sase.procs.store import get_proc
from sase.turns.followup import wait_for_followup_started
from sase.turns.settlement import stamp_turn_finished_at
from sase.workflows.utils import get_project_file_path

from ._proc_adapter_helpers import (
    capture_from_log,
    command_ended_at,
    member_publication,
    monitor_state_from_reason,
    read_meta,
    require_member,
    utc_now_iso,
)
from .followup import launch_followup_agent
from .launch_evidence import FollowupLaunchEvidence, await_followup_launch_evidence
from .models import TERMINAL_MONITOR_STATES, MonitorState
from .output import OutputCapture
from .request import DEFAULT_STOP_STATUS
from .settlement import (
    finalize_monitor_workflow_state,
    project_name_from_artifacts_dir,
    settle_claim_and_followup,
    settle_interrupted_launch,
    settle_monitor_commit_expectation,
    touch_monitor_refresh_pulse,
)


def _settle_followup_serialized(
    artifacts_dir: str,
    meta: dict[str, Any],
    *,
    evidence: FollowupLaunchEvidence | None,
    monitor_state: MonitorState,
    exit_code: int | None,
    elapsed_seconds: float,
    capture: OutputCapture,
    timeout_kind: str | None,
    project_name: str | None,
    transfer_from_pid: int | None,
) -> Any:
    """Settle the follow-up under the monitor lane when it can be resolved."""
    lane = meta.get("agent_session")
    lane_lock: AbstractContextManager[None] = nullcontext()
    if (
        isinstance(project_name, str)
        and project_name
        and isinstance(lane, str)
        and lane
    ):
        from sase.agent.hijack.locks import acquire_monitor_lane_lock

        lane_lock = acquire_monitor_lane_lock(project_name, lane)
    from .hijack_settlement import monitor_hijack_pending

    with lane_lock:
        live = require_member(artifacts_dir, meta["monitor_id"])
        if live.get("monitor_followup_outcome") and not monitor_hijack_pending(
            artifacts_dir, live
        ):
            meta.update(live)
            return None
        if evidence is not None and not monitor_hijack_pending(artifacts_dir, meta):
            interrupted = settle_interrupted_launch(
                artifacts_dir, meta, evidence, project_name=project_name
            )
            if interrupted is not None:
                return interrupted
        return settle_claim_and_followup(
            artifacts_dir,
            meta,
            monitor_state=monitor_state,
            exit_code=exit_code,
            elapsed_seconds=elapsed_seconds,
            capture=capture,
            timeout_kind=timeout_kind,
            project_name=project_name,
            transfer_from_pid=transfer_from_pid,
            launch_followup=launch_followup_agent,
        )


def settle_monitor_followup(state: dict[str, Any]) -> None:
    """Launch or suppress ``--next`` and write the terminal agent-session markers."""
    artifacts_dir = state.get("artifacts_dir")
    if not isinstance(artifacts_dir, str) or not artifacts_dir:
        state["followup_outcome"] = None
        return
    monitor_id = state.get("proc_id")
    live = read_meta(artifacts_dir, monitor_id)
    monitor_id = monitor_id or live.get("monitor_id")
    cached = state.get("monitor_meta")
    if (
        not isinstance(cached, dict)
        or not monitor_id
        or cached.get("monitor_id") != monitor_id
        or cached.get("proc_id") not in (None, monitor_id)
    ):
        cached = {}
    # The checkpoint fills gaps only. A newer launch or hijack on disk wins.
    meta = {**cached, **live}
    if cached.get("monitor_tool_run_joined") is True:
        meta["monitor_tool_run_joined"] = True
    if meta:
        state["monitor_meta"] = meta
    _cleanup_command(state, meta)
    if live:
        with member_publication(artifacts_dir, monitor_id):
            _publish_followup(state, artifacts_dir, meta)
            return

    from ._settlement_retention import settle_missing_member_claim

    state["followup_outcome"] = (
        state.get("followup_outcome")
        or meta.get("monitor_followup_outcome")
        or ("launched" if meta.get("monitor_followup_agent") else "suppressed")
    )
    if state["followup_outcome"] not in {
        "launched",
        "launched-degraded",
        "hijacked",
        "host-completed",
    }:
        state["followup_outcome"] = "suppressed"
    if state["followup_outcome"] != "hijacked":
        error = settle_missing_member_claim(
            artifacts_dir,
            meta,
            claim=state.get("workspace_claim"),
            supervisor_pid=_transfer_pid(state),
        )
        if error:
            state["monitor_cleanup_error"] = error


def _cleanup_command(state: dict[str, Any], meta: dict[str, Any]) -> None:
    """Reclaim starter scratch and monitor-owned runs even after member loss."""
    policy = state.get("followup")
    if isinstance(policy, dict):
        for key in ("monitor_starter_artifacts_dir", "workspace_dir"):
            if policy.get(key):
                meta.setdefault(key, policy[key])
    monitor_id = str(state.get("proc_id") or meta.get("monitor_id") or "")
    proc = get_proc(monitor_id) if monitor_id else None
    tags = proc.tags if proc else ()
    if any(tag.startswith("tool-run-join:") for tag in tags):
        meta["monitor_tool_run_joined"] = True
    _cleanup_starter_cargo_target(meta)
    if meta.get("monitor_tool_run_joined") is True or not monitor_id:
        return
    owned = {
        tag.removeprefix("tool-run:") for tag in tags if tag.startswith("tool-run:")
    }
    run_id = meta.get("monitor_tool_run_id")
    if isinstance(run_id, str) and run_id:
        owned.add(run_id)
    if len(owned) == 1 and (run_id := owned.pop()):
        from sase.tool.settlement import settle_monitor_tool_run

        settle_monitor_tool_run(run_id, monitor_id, state)


def _publish_followup(
    state: dict[str, Any], artifacts_dir: str, meta: dict[str, Any]
) -> None:
    monitor_state = state.get("monitor_state")
    if monitor_state not in TERMINAL_MONITOR_STATES:
        monitor_state = meta.get("monitor_state")
    if monitor_state not in TERMINAL_MONITOR_STATES:
        monitor_state = monitor_state_from_reason(
            str(state.get("termination_reason") or ""),
            status=str(state.get("status") or ""),
        )
    monitor_state = str(monitor_state)
    meta["monitor_state"] = monitor_state
    exit_code = state.get("monitor_exit_code")
    if not isinstance(exit_code, int):
        exit_code = meta.get("monitor_exit_code", state.get("exit_code"))
        exit_code = exit_code if isinstance(exit_code, int) else None
    elapsed = float(state.get("monitor_elapsed_seconds") or 0.0)
    timeout_kind = state.get("monitor_timeout_kind")
    if not isinstance(timeout_kind, str):
        timeout_kind = meta.get("monitor_timeout_kind")
        timeout_kind = timeout_kind if isinstance(timeout_kind, str) else None
    log_path = str(state.get("log_path") or meta.get("monitor_output_path") or "")
    capture = capture_from_log(log_path)
    project_name = project_name_from_artifacts_dir(artifacts_dir)
    transfer_from_pid = _transfer_pid(state)

    from .hijack_settlement import monitor_hijack_pending

    hijack_pending = monitor_hijack_pending(artifacts_dir, meta)
    recorded = meta.get("monitor_followup_outcome") or state.get("followup_outcome")
    if recorded and not hijack_pending:
        state["followup_outcome"] = recorded
        meta["monitor_followup_outcome"] = recorded
    else:
        # A resumed settlement may find a follow-up that its dead predecessor
        # had already dispatched. This caller cannot defer to a later pass, so
        # it waits for the evidence, outside the lane lock.
        evidence = (
            None
            if hijack_pending
            else await_followup_launch_evidence(
                artifacts_dir, meta, project_name=project_name
            )
        )
        if evidence is not None and evidence.verdict == "launched":
            state["followup_outcome"] = "launched"
        require_member(artifacts_dir, meta["monitor_id"])
        followup_settlement = _settle_followup_serialized(
            artifacts_dir,
            meta,
            evidence=evidence,
            monitor_state=monitor_state,  # type: ignore[arg-type]
            exit_code=exit_code,
            elapsed_seconds=elapsed,
            capture=capture,
            timeout_kind=timeout_kind,
            project_name=project_name,
            transfer_from_pid=transfer_from_pid,
        )
        followup_error = followup_settlement.error if followup_settlement else None
        followup_launch = (
            followup_settlement.launch_result if followup_settlement else None
        )
        if followup_launch is not None and followup_launch.launched:
            state["followup_outcome"] = "launched"
        if (
            followup_launch is not None
            and followup_launch.launched
            and followup_launch.artifacts_dir
        ):
            wait_for_followup_started(
                followup_launch.artifacts_dir,
                followup_launch.pid,
            )
        state["followup_error"] = followup_error
        state["followup_outcome"] = meta.get("monitor_followup_outcome") or state.get(
            "followup_outcome"
        )

        if getattr(followup_settlement, "hijack_handled", False):
            if getattr(followup_settlement, "hijack_settled", False):
                state["followup_outcome"] = "hijacked"
                require_member(artifacts_dir, meta["monitor_id"])
                finalize_monitor_workflow_state(artifacts_dir)
                touch_monitor_refresh_pulse(project_name)
                publish_deferred_monitor_completion(
                    artifacts_dir,
                    outcome={
                        "monitor_state": monitor_state,
                        "settled_at": utc_now_iso(),
                        "hijack_id": followup_settlement.hijack_id,
                    },
                )
            return

    if not meta.get("stopped_at"):
        meta["stopped_at"] = command_ended_at(
            state,
            meta=meta,
            proc=get_proc(str(state.get("proc_id") or meta.get("monitor_id") or "")),
        )
    require_member(artifacts_dir, meta["monitor_id"])
    meta["monitor_settled"] = True
    write_agent_meta_atomic(
        artifacts_dir,
        meta,
        create_parents=False,
        index_updater=update_agent_artifact_index_for_marker_mutation,
    )

    raw_stop = meta.get("monitor_stop_status")
    stop_status = clamp_monitor_status_or_default(
        raw_stop if isinstance(raw_stop, str) else None,
        default=DEFAULT_STOP_STATUS,
    )
    done_marker: dict[str, Any] = {
        "outcome": "monitored",
        "name": meta.get("name"),
        "cl_name": meta.get("cl_name"),
        "workspace_dir": meta.get("workspace_dir"),
        "workspace_num": meta.get("workspace_num"),
        "monitor_state": monitor_state,
        "monitor_exit_code": exit_code,
        "monitor_elapsed_seconds": elapsed,
        "status_label": stop_status,
        "status_bucket": monitor_state_bucket(monitor_state),
        "response_path": state.get("response_path"),
    }
    if project_name:
        done_marker["project_file"] = get_project_file_path(project_name)
    error = state.get("monitor_error") or state.get("followup_error")
    if error:
        done_marker["error"] = error
    followup_error = state.get("followup_error")
    if followup_error:
        done_marker["monitor_followup_error"] = followup_error
    for key in (
        "monitor_followup_outcome",
        "monitor_followup_agent",
        "monitor_followup_degraded_reason",
        "monitor_followup_canceled_reason",
        "monitor_followup_prompt_path",
        "monitor_worktree_recovery_diff_path",
        "monitor_id",
        INTERRUPT_META_FIELD,
        "monitor_host_completion_status",
        "monitor_host_completion_message",
        "monitor_host_completion_reason",
        "monitor_host_completion_reasons",
    ):
        if meta.get(key):
            done_marker[key] = meta[key]
    timeout_kind = state.get("monitor_timeout_kind")
    timeout_message = state.get("monitor_timeout_message")
    if timeout_kind:
        done_marker["monitor_timeout_kind"] = timeout_kind
        if timeout_message:
            done_marker["monitor_timeout_message"] = timeout_message
    for key in (
        "monitor_diagnostic_manifest_path",
        "monitor_diagnostic_manifest_ref",
        "monitor_retained_log_metadata_path",
        "monitor_retained_log_ref",
        "continuation_monitor_result_id",
        "continuation_monitor_result_ref",
        "continuation_monitor_result_path",
        "continuation_monitor_result_sha256",
        "continuation_monitor_result_node_id",
        "continuation_monitor_result_node_ref",
        "continuation_monitor_result_manifest_ref",
        "continuation_monitor_result_manifest_path",
        "continuation_node_id",
        "continuation_node_ref",
        "continuation_manifest_ref",
        "continuation_manifest_path",
    ):
        if meta.get(key):
            done_marker[key] = meta[key]
    for key in (
        "monitor_termination_reason",
        "monitor_rearmed_after_reboot",
    ):
        if meta.get(key):
            done_marker[key] = meta[key]
    require_member(artifacts_dir, meta["monitor_id"])
    stamp_turn_finished_at(done_marker)
    write_done_marker_and_update_index(artifacts_dir, done_marker, create_parents=False)
    require_member(artifacts_dir, meta["monitor_id"])
    finalize_monitor_workflow_state(artifacts_dir)
    settle_monitor_commit_expectation(artifacts_dir)
    touch_monitor_refresh_pulse(project_name)
    publish_deferred_monitor_completion(
        artifacts_dir,
        outcome={
            "monitor_state": monitor_state,
            "settled_at": utc_now_iso(),
        },
    )
    if (
        monitor_state == "lost"
        and str(state.get("termination_reason") or "") == "reboot"
    ):
        _post_proc_reboot_lost_notice(
            artifacts_dir,
            meta,
            project_name=project_name,
            followup_error=state.get("followup_error")
            if isinstance(state.get("followup_error"), str)
            else None,
        )


def _post_proc_reboot_lost_notice(
    artifacts_dir: str,
    meta: dict[str, Any],
    *,
    project_name: str | None,
    followup_error: str | None,
) -> None:
    """Post one notice for a proc-backed monitor lost to a reboot."""
    try:
        from datetime import datetime
        from uuid import uuid4

        from sase.core.time import get_timezone
        from sase.notifications.models import Notification, normalize_notification_tags
        from sase.notifications.store import load_notifications, upsert_notification

        from .naming import short_monitor_id

        monitor_id = str(meta.get("monitor_id") or "")
        if not monitor_id or not project_name:
            return
        dedup_key = f"reboot-lost:{project_name}:{monitor_id}"
        for row in load_notifications(include_dismissed=True):
            if row.sender == "monitor" and row.dedup_key == dedup_key:
                return
        short_id = short_monitor_id(monitor_id)
        recovery = f"sase monitor resume {short_id}"
        command = str(meta.get("monitor_command") or "unknown")
        notes = [
            f"Monitor {short_id} lost to a reboot",
            f"Command `{command}` never reported an outcome",
            f"Recover with `{recovery}`",
        ]
        if followup_error:
            notes.append(f"Follow-up: {followup_error}")
        action_data: dict[str, str] = {}
        lane = str(meta.get("agent_session") or "").strip()
        member = str(meta.get("name") or "").strip()
        if lane and member:
            action_data = {"cl_name": lane, "agent_name": member}
        now = datetime.now(get_timezone()).isoformat()
        upsert_notification(
            Notification(
                id=str(uuid4()),
                timestamp=now,
                sender="monitor",
                icon="⚙",
                color=None,
                notes=notes,
                tags=normalize_notification_tags(["monitor", "reboot", "lost"]),
                action="JumpToAgent" if action_data else None,
                action_data=action_data,
                dedup_key=dedup_key,
            ),
            plus_one_note=notes[0],
            plus_one_timestamp=now,
        )
    except Exception:  # noqa: BLE001 - a notice must never fail settlement
        return


def _cleanup_starter_cargo_target(meta: dict[str, Any]) -> None:
    """Reclaim an unheld starter cargo target before launching a follow-up."""
    # Deferred to keep the scratch reaper out of the TUI import closure
    # (import budget).
    from sase.axe.run_agent_runner_scratch import cleanup_launch_scratch_key

    if meta.get("monitor_tool_run_joined") is True:
        cleanup_launch_scratch_key(
            None,
            buckets=("cargo-targets",),
            context="monitor-settlement",
            skip_reason="joined-monitor",
        )
        return
    try:
        # The launch key belongs to the starter; monitor members do not record it.
        starter_dir = meta.get("monitor_starter_artifacts_dir")
        scratch_key = (
            read_recorded_scratch_key(starter_dir)
            if isinstance(starter_dir, str) and starter_dir
            else None
        )
    except Exception as exc:  # noqa: BLE001 - scratch cleanup never blocks settlement
        cleanup_launch_scratch_key(
            None,
            buckets=("cargo-targets",),
            context="monitor-settlement",
            skip_reason="scratch-key-read-error",
            error=f"{type(exc).__qualname__}: {exc}",
        )
        return
    cleanup_launch_scratch_key(
        scratch_key,
        buckets=("cargo-targets",),
        context="monitor-settlement",
    )


def _transfer_pid(state: dict[str, Any]) -> int | None:
    proc_id = state.get("proc_id")
    proc = get_proc(proc_id) if proc_id else None
    if proc is not None:
        return proc.pid
    claim = state.get("workspace_claim")
    if isinstance(claim, dict):
        raw = claim.get("supervisor_pid")
        if isinstance(raw, int):
            return raw
    return None
