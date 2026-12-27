"""Running-agent lifecycle management and stable public exports.

Listing and display adaptation live in :mod:`sase.agent.running_listing`.
This module retains named-agent termination and re-exports the established
listing API for callers.
"""

import json
from dataclasses import dataclass
from pathlib import Path


from sase.agent._user_kill_intent import write_user_kill_intent
from sase.agent.names import NamedAgent, find_named_agent, is_process_alive
from sase.agent.running_listing import (
    _DONE_AGENTS_CAP_PER_PROJECT as _DONE_AGENTS_CAP_PER_PROJECT,
    RunningAgentInfo as RunningAgentInfo,
    active_status_for_record as _active_status_for_record,
    list_all_agents as list_all_agents,
    list_running_agents as list_running_agents,
)
from sase.agent.user_kill import request_user_kill
from sase.core.agent_artifact_index_lifecycle import (
    sync_dismissed_agent_artifact_index,
    update_agent_artifact_index_for_marker_mutation,
)
from sase.core.stop_notes import UNSAVED_STOP_NOTE
from sase.plan_chain import (
    agent_session_role_value,
)


@dataclass
class KillResult:
    """Result of a kill_named_agent() attempt."""

    success: bool
    message: str
    reason: str | None = None
    status: str | None = None
    pid: int | None = None
    changed: bool = False
    artifacts_dir: str | None = None
    project: str | None = None
    timestamp: str | None = None


_KillResult = KillResult


def kill_named_agent(
    name: str,
    *,
    exact_name: bool = False,
    retain_for_retry: bool = False,
    include_dead: bool = False,
) -> _KillResult:
    """Kill a running agent by its assigned name.

    Locates the agent via find_named_agent(), derives the project context
    from its artifacts_dir, looks up the PID, sends SIGTERM to the process
    group, and cleans up the workspace claim or running marker.

    Args:
        name: The agent name to kill.
        exact_name: When true, reject workflow-name matches and only kill an
            artifact whose ``agent_meta.json`` name exactly matches ``name``.
        retain_for_retry: When true, skip the dismissed-agents index write
            so a fleet stop keeps its retry context. Markers, claims,
            kill context, and notification dismissal still happen.
        include_dead: When true, resolve crash-killed records so callers can
            clean up their stale state. Restart uses this after its dead-aware
            planning lookup.

    Returns:
        A KillResult with success status and a human-readable message.
    """
    agent = find_named_agent(name, include_dead=include_dead)
    if agent is None:
        return _KillResult(
            False,
            f"No agent found with name '{name}'",
            reason="not_found",
            status="not_found",
        )

    if exact_name and not _agent_meta_name_matches(agent.artifacts_dir, name):
        return _KillResult(
            False,
            f"No agent found with name '{name}'",
            reason="not_found",
            status="not_found",
        )

    return kill_located_agent(agent, retain_for_retry=retain_for_retry)


def kill_located_agent(
    agent: NamedAgent,
    *,
    retain_for_retry: bool = False,
    reason: str | None = None,
    source: str = "agents_kill",
) -> _KillResult:
    """Kill the agent at ``agent.artifacts_dir`` through the user-kill path.

    This is the same terminal path ``kill_named_agent`` uses after name
    lookup: SIGTERM plus verified death when a pid is live, otherwise stale
    waiting/running marker cleanup. ``reason`` is recorded on the user-kill
    intent when a live process is signalled.

    A gate-turn member never resolves to its ``ace-gate`` claim's pid (the
    creator's while the gate is pending): a pending gate is cancelled through
    its own cancel path, and a live decision is stopped through the gate's
    recorded decision run. A kill whose pid turns out to belong to another
    gate's decision signals nothing and reports ``gate_protected``.
    """
    name = agent.name
    stopped_monitors, monitor_error = _stop_live_monitors_for_named_agent(name, agent)
    if monitor_error is not None:
        return monitor_error
    if _named_agent_is_live_monitor_member(agent, stopped_monitors):
        return _finish_named_monitor_kill(name, agent, stopped_monitors)

    if agent.is_done:
        if stopped_monitors:
            return _finish_named_monitor_kill(name, agent, stopped_monitors)
        outcome_str = f" ({agent.outcome})" if agent.outcome else ""
        return _KillResult(
            False,
            f"Agent '{name}' already completed{outcome_str}",
            reason="already_completed",
            status="already_completed",
            artifacts_dir=agent.artifacts_dir,
        )

    artifacts_path, project_name, project_file, timestamp, is_home = (
        named_agent_project_fields(agent)
    )

    # Find PID
    pid: int | None = None
    cl_name: str | None = None
    gate_meta = _gate_member_meta(artifacts_path)

    if gate_meta is not None:
        gate_target = _gate_member_kill_target(
            name, agent, gate_meta, project_name, timestamp
        )
        if isinstance(gate_target, _KillResult):
            return gate_target
        pid = gate_target
        cl_name = _read_cl_name_from_artifacts(artifacts_path)
    elif is_home:
        # Home mode: read PID from running.json
        pid = _read_pid_from_running_marker(artifacts_path)
        cl_name = _read_cl_name_from_meta(artifacts_path)
    else:
        # Non-home: scan RUNNING field for matching artifacts_timestamp
        from sase.running_field import get_claimed_workspaces

        for claim in get_claimed_workspaces(project_file):
            if claim.artifacts_timestamp == timestamp:
                pid = _valid_pid(claim.pid)
                cl_name = claim.cl_name
                break
        if cl_name is None:
            cl_name = _read_cl_name_from_artifacts(artifacts_path)

    if pid is None:
        meta = _read_agent_meta(artifacts_path)
        meta_pid = _valid_pid(meta.get("pid")) if meta is not None else None
        if (
            meta is not None
            and meta_pid is not None
            and is_process_alive(meta, artifacts_path)
        ):
            pid = meta_pid
            if cl_name is None:
                cl_name = _read_cl_name_from_artifacts(artifacts_path)
        else:
            # There is nothing to signal, but a restart must not bring it back.
            write_user_kill_intent(
                artifacts_path, pid=meta_pid or 0, source=source, reason=reason
            )
            if not is_home:
                _release_workspace_claim(project_file, timestamp)
            _remove_agent_state_markers(
                artifacts_path,
                remove_running=True,
                remove_waiting=True,
            )
            if not retain_for_retry:
                _record_dismissal(cl_name, timestamp)
            _dismiss_agent_notifications(cl_name, timestamp)
            return _KillResult(
                True,
                f"Agent '{name}' was not running; cleaned up stale state",
                status="not_running",
                changed=True,
                artifacts_dir=agent.artifacts_dir,
                project=project_name,
                timestamp=timestamp,
            )

    if reason:
        kill_result = request_user_kill(
            pid,
            artifacts_dir=artifacts_path,
            source=source,
            reason=reason,
            wait=True,
        )
    else:
        kill_result = request_user_kill(
            pid,
            artifacts_dir=artifacts_path,
            source=source,
            wait=True,
        )
    if kill_result.status == "gate_protected":
        # Nothing was signalled: keep every claim, marker, and notification.
        return _KillResult(
            False,
            f"Skipped agent '{name}': PID {pid} belongs to a running gate "
            "decision; stop it from its gate row",
            reason="gate_protected",
            status="gate_protected",
            pid=pid,
            artifacts_dir=agent.artifacts_dir,
            project=project_name,
            timestamp=timestamp,
        )
    if not kill_result.success and kill_result.status == "permission_denied":
        return _KillResult(
            False,
            f"Permission denied killing agent '{name}' (PID {pid})",
            reason="permission_denied",
            status="permission_denied",
            pid=pid,
            artifacts_dir=agent.artifacts_dir,
            project=project_name,
            timestamp=timestamp,
        )
    if not kill_result.success and kill_result.status == "survivors":
        # Termination verifies death; keep the workspace claim and state
        # markers for a process that is still running.
        return _KillResult(
            False,
            f"Could not fully stop agent '{name}' (PID {pid}): {kill_result.error}",
            reason="survivors",
            status="survivors",
            pid=pid,
            artifacts_dir=agent.artifacts_dir,
            project=project_name,
            timestamp=timestamp,
        )
    status = kill_result.status

    # Cleanup
    if is_home:
        _remove_agent_state_markers(
            artifacts_path,
            remove_running=True,
            remove_waiting=_kill_result_confirms_dead(status),
        )
    else:
        _release_workspace_claim(project_file, timestamp)
        if _kill_result_confirms_dead(status):
            _remove_agent_state_markers(
                artifacts_path,
                remove_running=False,
                remove_waiting=True,
            )

    if not retain_for_retry:
        _record_dismissal(cl_name, timestamp)
    _dismiss_agent_notifications(cl_name, timestamp)

    message = (
        f"Agent '{name}' was already gone; cleaned up stale state"
        if status == "identity_mismatch"
        else f"Killed agent '{name}' (PID {pid})"
    )
    if not kill_result.request_saved:
        message = f"{message}. {UNSAVED_STOP_NOTE}"
    return _KillResult(
        True,
        message,
        status=status,
        pid=pid,
        changed=True,
        artifacts_dir=agent.artifacts_dir,
        project=project_name,
        timestamp=timestamp,
    )


GATE_KILL_CANCEL_REASON = "cancelled via sase agent kill"


def _gate_member_meta(artifacts_path: Path) -> dict[str, object] | None:
    """Return the meta of a gate-turn member, or ``None`` for any other agent."""
    meta = _read_agent_meta(artifacts_path)
    if meta is None or agent_session_role_value(meta) != "gate":
        return None
    gate_id = meta.get("gate_id")
    return meta if isinstance(gate_id, str) and gate_id else None


def _gate_member_kill_target(
    name: str,
    agent: NamedAgent,
    meta: dict[str, object],
    project_name: str,
    timestamp: str,
) -> int | _KillResult:
    """Return the decision-run pid to stop, or the finished gate outcome.

    Only a process the gate owns may be signalled: its own decision run
    (started with the gate-run marker) or, for a decision running inside a
    shared process such as ACE, the live option command. Anything else goes
    through the gate's cancel path, which never signals a process.
    """
    from sase.agent.gate_kill_guard import (
        environ_gate_run_id,
        live_gate_decision_pid,
    )

    gate_id = str(meta["gate_id"])
    decision_pid = live_gate_decision_pid(meta)
    if decision_pid is not None and environ_gate_run_id(decision_pid) == gate_id:
        return decision_pid
    if meta.get("gate_state") == "settling":
        command_pid = _live_gate_command_pid(meta)
        if command_pid is not None and environ_gate_run_id(command_pid) == gate_id:
            return command_pid
    return _cancel_gate_member(name, agent, project_name, timestamp)


def _live_gate_command_pid(meta: dict[str, object]) -> int | None:
    from sase.core.process_identity import process_identity_token

    pid = _valid_pid(meta.get("pid"))
    recorded = meta.get("process_identity")
    if pid is None or not isinstance(recorded, str) or ":" not in recorded:
        return None
    return pid if process_identity_token(pid) == recorded else None


def _cancel_gate_member(
    name: str, agent: NamedAgent, project_name: str, timestamp: str
) -> _KillResult:
    """Cancel a gate with no live decision; nothing is signalled."""
    from sase.gate_turn.cancel import cancel_gate_turn
    from sase.gate_turn.store import read_gate_turn_marker

    def outcome(
        success: bool, message: str, status: str, *, changed: bool = False
    ) -> _KillResult:
        return _KillResult(
            success,
            message,
            reason=None if success else status,
            status=status,
            changed=changed,
            artifacts_dir=agent.artifacts_dir,
            project=project_name,
            timestamp=timestamp,
        )

    record = read_gate_turn_marker(project_name, agent.artifacts_dir)
    if record is None:
        return outcome(False, f"Could not read gate turn '{name}'", "gate_unreadable")
    if record.is_terminal:
        return outcome(
            False, f"Gate '{name}' already {record.gate_state}", "already_completed"
        )
    try:
        result = cancel_gate_turn(record, reason=GATE_KILL_CANCEL_REASON)
    except Exception as exc:
        return outcome(
            False, f"Could not cancel gate '{name}': {exc}", "gate_cancel_failed"
        )
    if not result.is_terminal:
        return outcome(
            False,
            f"Gate '{name}' is executing an accepted decision; it was not cancelled",
            "gate_settling",
        )
    return outcome(
        True,
        f"Cancelled gate '{name}' ({result.gate_state}); no process was signalled",
        "gate_cancelled",
        changed=True,
    )


def dismiss_named_agent(name: str, *, exact_name: bool = False) -> _KillResult:
    """Retire a named agent's inbox row without sending SIGTERM.

    ``kill_named_agent`` refuses a completed agent with
    ``reason="already_completed"``. Restarting a DONE agent still needs the
    old row gone, so this path releases a non-home workspace claim, drops
    running/waiting markers, and records the dismissal. Index and
    notification bookkeeping stay best-effort, matching
    :func:`kill_named_agent`.
    """
    agent = find_named_agent(name)
    if agent is None:
        return _KillResult(
            False,
            f"No agent found with name '{name}'",
            reason="not_found",
            status="not_found",
        )

    if exact_name and not _agent_meta_name_matches(agent.artifacts_dir, name):
        return _KillResult(
            False,
            f"No agent found with name '{name}'",
            reason="not_found",
            status="not_found",
        )

    artifacts_path, project_name, project_file, timestamp, is_home = (
        named_agent_project_fields(agent)
    )
    cl_name = _read_cl_name_from_artifacts(artifacts_path)
    if not is_home:
        _release_workspace_claim(project_file, timestamp)
    _remove_agent_state_markers(
        artifacts_path,
        remove_running=True,
        remove_waiting=True,
    )
    _record_dismissal(cl_name, timestamp)
    _dismiss_agent_notifications(cl_name, timestamp)
    return _KillResult(
        True,
        f"Dismissed agent '{name}'",
        status="dismissed",
        changed=True,
        artifacts_dir=agent.artifacts_dir,
        project=project_name,
        timestamp=timestamp,
    )


def _stop_live_monitors_for_named_agent(
    name: str, agent: NamedAgent
) -> tuple[list[object], _KillResult | None]:
    """Stop live monitors for this named endpoint before agent signalling."""
    from sase.monitor.cleanup import owned_live_monitors_for_name
    from sase.monitor.store import read_monitor_marker, stop_monitor

    records = owned_live_monitors_for_name(name)
    stopped: list[object] = []
    for record in records:
        result = stop_monitor(record)
        current = read_monitor_marker(result.project_name, result.artifacts_dir)
        settled = current if current is not None else result
        if settled.monitor_state == "running":
            return stopped, _KillResult(
                False,
                f"Failed to stop monitor {getattr(record, 'monitor_id', name)}",
                reason="monitor_stop_failed",
                status="monitor_stop_failed",
                artifacts_dir=agent.artifacts_dir,
            )
        stopped.append(settled)
    return stopped, None


def _named_agent_is_live_monitor_member(
    agent: NamedAgent, stopped_monitors: list[object]
) -> bool:
    artifacts_dir = agent.artifacts_dir
    if any(
        getattr(record, "artifacts_dir", None) == artifacts_dir
        or getattr(record, "member_agent_name", None) == agent.name
        for record in stopped_monitors
    ):
        return True
    meta = _read_agent_meta(Path(artifacts_dir)) or {}
    from sase.monitor_state import is_real_monitor_member

    role = agent_session_role_value(meta)
    monitor_id = meta.get("monitor_id")
    return is_real_monitor_member(
        role if isinstance(role, str) else None,
        monitor_id if isinstance(monitor_id, str) else None,
    )


def _finish_named_monitor_kill(
    name: str, agent: NamedAgent, stopped_monitors: list[object]
) -> _KillResult:
    artifacts_path, project_name, project_file, timestamp, is_home = (
        named_agent_project_fields(agent)
    )
    cl_name = _read_cl_name_from_artifacts(artifacts_path)
    if not is_home:
        _release_workspace_claim(project_file, timestamp)
    _remove_agent_state_markers(
        artifacts_path,
        remove_running=True,
        remove_waiting=True,
    )
    _record_dismissal(cl_name, timestamp)
    _dismiss_agent_notifications(cl_name, timestamp)
    monitor_id = (
        getattr(stopped_monitors[0], "monitor_id", None) if stopped_monitors else None
    )
    label = monitor_id or name
    return _KillResult(
        True,
        f"Stopped monitor '{label}' owned by '{name}'",
        status="stopped",
        changed=True,
        artifacts_dir=agent.artifacts_dir,
        project=project_name,
        timestamp=timestamp,
    )


def named_agent_project_fields(
    agent: NamedAgent,
) -> tuple[Path, str, str, str, bool]:
    """Return artifacts path, project, spec path, timestamp, and home flag."""
    from sase.ace.patch.project_spec_path import preferred_project_spec_path
    from sase.core.agent_artifact_paths import parse_agent_artifact_path

    artifacts_path = Path(agent.artifacts_dir)
    path_info = parse_agent_artifact_path(artifacts_path)
    if path_info is None:
        timestamp = artifacts_path.name
        project_dir = artifacts_path.parent.parent.parent
        project_name = project_dir.name
    else:
        timestamp = path_info.timestamp
        project_name = path_info.project_name
        project_dir = artifacts_path
        while project_dir.name != project_name and project_dir.parent != project_dir:
            project_dir = project_dir.parent
    project_file = preferred_project_spec_path(str(project_dir), project_name)
    return artifacts_path, project_name, project_file, timestamp, project_name == "home"


def _valid_pid(value: object) -> int | None:
    if isinstance(value, bool) or not isinstance(value, int):
        return None
    return value if value > 1 else None


def _read_json_dict(path: Path) -> dict[str, object] | None:
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
    except (json.JSONDecodeError, OSError):
        return None
    return data if isinstance(data, dict) else None


def _read_agent_meta(artifacts_path: Path) -> dict[str, object] | None:
    return _read_json_dict(artifacts_path / "agent_meta.json")


def _read_pid_from_running_marker(artifacts_path: Path) -> int | None:
    data = _read_json_dict(artifacts_path / "running.json")
    return _valid_pid(data.get("pid")) if data is not None else None


def _read_str_field(data: dict[str, object] | None, *keys: str) -> str | None:
    if data is None:
        return None
    for key in keys:
        value = data.get(key)
        if isinstance(value, str) and value:
            return value
    return None


def _read_cl_name_from_artifacts(artifacts_path: Path) -> str | None:
    meta_value = _read_str_field(
        _read_agent_meta(artifacts_path),
        "patch_name",
        "cl_name",
        "changespec_name",
    )
    if meta_value is not None:
        return meta_value

    waiting_value = _read_str_field(
        _read_json_dict(artifacts_path / "waiting.json"),
        "patch_name",
        "cl_name",
    )
    if waiting_value is not None:
        return waiting_value

    workflow_state = _read_json_dict(artifacts_path / "workflow_state.json")
    context = workflow_state.get("context") if workflow_state is not None else None
    if isinstance(context, dict):
        return _read_str_field(context, "patch_name", "cl_name")
    return None


def _release_workspace_claim(project_file: str, timestamp: str) -> None:
    from sase.running_field import get_claimed_workspaces, release_workspace

    for claim in get_claimed_workspaces(project_file):
        if claim.artifacts_timestamp == timestamp:
            release_workspace(
                project_file, claim.workspace_num, claim.workflow, claim.cl_name
            )
            break


def _kill_result_confirms_dead(status: str | None) -> bool:
    return status in {"already_stopped", "force_killed", "identity_mismatch", "killed"}


def _remove_agent_state_markers(
    artifacts_path: Path,
    *,
    remove_running: bool,
    remove_waiting: bool,
) -> bool:
    marker_names: list[str] = []
    if remove_waiting:
        marker_names.append("waiting.json")
    if remove_running:
        marker_names.append("running.json")

    changed = False
    for marker_name in marker_names:
        try:
            (artifacts_path / marker_name).unlink()
        except FileNotFoundError:
            continue
        except OSError:
            continue
        else:
            changed = True

    if changed:
        try:
            update_agent_artifact_index_for_marker_mutation(artifacts_path)
        except Exception:
            pass
    return changed


def _read_cl_name_from_meta(artifacts_path: Path) -> str | None:
    return _read_str_field(_read_agent_meta(artifacts_path), "patch_name", "cl_name")


def _record_dismissal(cl_name: str | None, raw_suffix: str) -> None:
    """Add the killed agent to the persistent dismissed-agents index.

    Failure to write the index must never flip a successful kill into a
    failure — the kill itself already happened.
    """
    try:
        from sase.core.agent_types import AgentType
        from sase.core.dismissed_agents_facade import add_dismissed_agents

        identity = (AgentType.RUNNING, cl_name or "unknown", raw_suffix)
        # Merge under the index lock: the TUI and other runners write it too.
        dismissed = add_dismissed_agents({identity})
        sync_dismissed_agent_artifact_index(dismissed, added={identity})
    except Exception:
        pass


def _dismiss_agent_notifications(cl_name: str | None, raw_suffix: str) -> None:
    """Best-effort notification cleanup after a successful named-agent kill."""
    if not cl_name:
        return
    try:
        from sase.notifications import dismiss_notifications_matching_agents

        dismiss_notifications_matching_agents(
            [{"cl_name": cl_name, "raw_suffix": raw_suffix}]
        )
    except Exception:
        # The process is already dead (or confirmed stale), so notification
        # storage failures must not turn the successful kill into an error.
        pass


def _agent_meta_name_matches(artifacts_dir: str, expected_name: str) -> bool:
    try:
        with open(Path(artifacts_dir) / "agent_meta.json", encoding="utf-8") as f:
            data = json.load(f)
    except (json.JSONDecodeError, OSError):
        return False
    return isinstance(data, dict) and data.get("name") == expected_name
