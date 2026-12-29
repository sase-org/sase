"""Every place that sends a stop signal is listed here, with what it stops.

SASE believes that an agent or a watched command was stopped only when someone
saved a request first. One that got a signal without a request counts as cut
off, and is brought back after a restart. A new sender that saves nothing would
therefore undo its own stop at the next reboot.

If this test fails on code you added, decide which of these it is:

* It can reach an agent runner, or the supervisor of a watched command. Save the
  request before the signal: ``request_user_kill`` or the helpers in
  ``sase.agent.stop_requests`` for an agent, ``stop_named_proc`` or
  ``stop_monitor`` for a watched command. List it with ``_records``.
* It cannot reach either. List it with ``_other`` and say what it stops.
"""

from __future__ import annotations

import ast
from dataclasses import dataclass

import pytest
from _stop_sender_scan import SRC, scan_module, scan_sources


@dataclass(frozen=True)
class _Sender:
    count: int
    #: What is stopped, or how the request gets saved.
    why: str
    #: ``path::function`` that saves the request, and what it calls to do so.
    saved_in: str | None = None
    saved_by: str | None = None


def _records(count: int, saved_in: str, saved_by: str, why: str) -> _Sender:
    """A sender that can stop an agent or a watched command's supervisor."""
    return _Sender(count, why, saved_in, saved_by)


def _other(count: int, why: str) -> _Sender:
    """A sender that never stops an agent or a supervisor on purpose."""
    return _Sender(count, why)


_KILL_REQUEST = "agent/_user_kill_request.py::request_user_kill"
_PROC_STOP = "procs/_submission_stop.py::stop_named_proc"

_HELPER = "its own helper process"
_ENGINE = "signals for its caller, which is listed itself"
_COMMAND = "the command it runs, once it was told to stop or ran out of time"
_LEFTOVER = "what an owner that is gone or ending left behind, which nobody asked for"
_NOT_A_STOP = "a wake-up signal that stops nothing"

_SENDERS: dict[str, _Sender] = {
    # --- Agents -------------------------------------------------------------------
    _KILL_REQUEST: _records(
        3, _KILL_REQUEST, "write_user_kill_intent", "every kill that a person asks for"
    ),
    "agent/_user_kill_request.py::_signal_immediately": _records(
        1, _KILL_REQUEST, "write_user_kill_intent", "first signal of that kill"
    ),
    "agent/_user_kill_request.py::_signal_members": _records(
        1, _KILL_REQUEST, "write_user_kill_intent", "the same, one process at a time"
    ),
    "ace/tui/actions/agents/_kill_processes.py"
    "::AgentKillProcessMixin._escalate_kills_without_cleanup_proc": _records(
        1,
        "ace/tui/actions/agents/_kill_processes.py"
        "::AgentKillProcessMixin._kill_process_group",
        "request_user_kill",
        "finishes a TUI kill that was requested before",
    ),
    "ace/tui/actions/agents/_kill_termination.py::_terminate_one": _records(
        1,
        "ace/tui/actions/agents/_kill_termination.py::_terminate_one",
        "ensure_user_kill_intent",
        "finishes a TUI kill or dismissal",
    ),
    "agent/bead_stop/runners.py::_await_exit": _records(
        1,
        "agent/bead_stop/runners.py::_signal",
        "request_user_kill",
        "finishes the stop of a canceled bead's agent",
    ),
    "agent/hijack/_stop_claim.py::terminate_tree": _records(
        2,
        "agent/hijack/_stop_orchestrator_transaction.py::write_stop_intent",
        "write_user_kill_intent",
        "personal and restart hijacks both persist the request before stopping",
    ),
    "agent/hijack/_recover_confirm_rollback.py::_default_terminate_successor": _records(
        1,
        "agent/hijack/_recover_confirm_rollback.py::_default_terminate_successor",
        "record_launch_rollback",
        "undoes a hijack recovery; stops nothing if the request cannot be saved",
    ),
    "agent/hijack/_recover_confirm_rollback.py::rollback_failed_confirmation": _records(
        1,
        "agent/hijack/_recover_confirm_rollback.py::_default_terminate_successor",
        "record_launch_rollback",
        "calls the function above",
    ),
    "agent/launch_spawn.py::spawn_agent_subprocess": _records(
        1,
        "agent/launch_spawn.py::spawn_agent_subprocess._guarded_claim_spawned_child",
        "record_launch_rollback",
        "Rust stops a new agent whose workspace claim fails",
    ),
    "reboot/replay.py::_create_process": _other(
        1,
        "a new process that may not touch the agent yet; its launch is closed "
        "first, and the agent itself is not stopped",
    ),
    "agent/partial_launch.py::_terminate_process_group": _records(
        1,
        "agent/partial_launch.py::rollback_partial_launch_results",
        "record_launch_rollback",
        "undoes a launch that started only some of its agents",
    ),
    "agent/stop_requests.py::stop_review_agent": _records(
        1,
        "agent/stop_requests.py::stop_review_agent",
        "record_review_agent_stop",
        "mentor, CRS and hook agents, by the PID in a Patch suffix",
    ),
    "ace/scheduler/workflows_runner/starter.py::_start_crs_workflow": _records(
        2,
        "ace/scheduler/workflows_runner/starter.py::_start_crs_workflow",
        "record_review_agent_stop",
        "undoes a CRS launch that could not claim its workspace",
    ),
    "agent/_user_kill_request.py::escalate_user_kill_in_background": _other(1, _ENGINE),
    "agent/_user_kill_tree.py::_TreeTermination.signal": _other(2, _ENGINE),
    "agent/_user_kill_tree.py::_TreeTermination.signal_group": _other(1, _ENGINE),
    "agent/_user_kill_tree.py::_pidfd_signal": _other(1, _ENGINE),
    "agent/_user_kill_tree.py::terminate_agent_processes": _other(2, _ENGINE),
    "agent/_user_kill_tree.py::agent_process_tree": _other(
        2, "nothing: it only lists the processes, and never signals them"
    ),
    "ace/tui/actions/agent_workflow/_kill_last_launch_deferred.py"
    "::_initiate_deferred_kill": _other(
        1, "nothing itself: it calls the TUI's ordinary kill action"
    ),
    # --- Watched commands ---------------------------------------------------------
    _PROC_STOP: _records(2, _PROC_STOP, "save_stop_request", "every proc stop"),
    "procs/submission.py::_stop_failed_start": _records(
        1,
        "procs/submission.py::_stop_failed_start",
        "save_stop_request",
        "the supervisor of a start that failed",
    ),
    "procs/runner.py::_legacy_kill_proc": _records(
        1,
        "procs/runner.py::_legacy_kill_proc",
        "update_proc",
        "a proc row from before procs had names",
    ),
    "monitor/store.py::stop_monitor": _records(
        1,
        "monitor/store.py::stop_monitor",
        "ensure_user_kill_intent",
        "a monitor from before monitors were procs",
    ),
    "procs/spawn.py::terminate_supervisor": _other(2, _ENGINE),
    "monitor/spawn.py::terminate_supervisor": _other(2, _ENGINE),
    "procs/spawn.py::_terminate_bootstrap": _other(
        2, "the process that forks the supervisor, never the supervisor"
    ),
    "monitor/spawn.py::_terminate_bootstrap": _other(
        2, "the process that forks the supervisor, never the supervisor"
    ),
    "procs/supervisor.py::_signal_group": _other(1, _COMMAND),
    "procs/legacy_supervisor.py::_signal_group": _other(1, _COMMAND),
    "monitor/supervise_proc.py::_signal_group": _other(1, _COMMAND),
    "monitor_interrupt.py::_signal_group": _other(1, _COMMAND),
    "procs/_submission_reconcile.py::_signal_leftover_group": _other(2, _LEFTOVER),
    "monitor/reconcile.py::_signal_process_group": _other(1, _LEFTOVER),
    # --- Tool runs ----------------------------------------------------------------
    "tool/control_stop.py::_signal_inline_wrapper": _other(
        1, "a `sase tool run` wrapper; the tool run's own record has the request"
    ),
    "tool/executor_process.py::_parent_death_preexec": _other(
        1, "itself, when the wrapper that started it is already gone"
    ),
    "tool/executor_process.py::wait_child.on_alive": _other(1, _COMMAND),
    "tool/executor_signals.py::SignalState._forward_locked": _other(1, _COMMAND),
    "tool/liveness.py::_reap_authorized_candidate": _other(2, _LEFTOVER),
    # --- Sweeps -------------------------------------------------------------------
    # Agents and supervisors have a scope of their own. If one could not be made, a
    # sweep may still reach them, but then nobody asked for that stop.
    "agent/_scope_sweep_core.py::_signal_targets": _other(1, _LEFTOVER),
    "agent/_scope_sweep_core.py::execute_scope_sweep": _other(1, _LEFTOVER),
    "agent/_scope_sweep_own.py::sweep_own_agent_scope": _other(1, _LEFTOVER),
    "agent/_scope_sweep_reap.py::reap_orphaned_agent_scopes": _other(1, _LEFTOVER),
    "llm_provider/_subprocess_reap.py::_signal_alive": _other(1, _LEFTOVER),
    # --- Services -----------------------------------------------------------------
    "axe/_process_stop.py::_send_signal": _other(
        2, "the scheduler and its routines, which start agents in other sessions"
    ),
    "supervision/termination.py::send_sigterm": _other(1, "the scheduler's routines"),
    "supervision/termination.py::wait_with_escalation": _other(
        1, "the scheduler's routines"
    ),
    # This also ends a daemon that started but could not be recorded.
    "service/host_spawn.py::_signal_child": _other(
        2, "a daemon that the service host runs"
    ),
    "service/host_orphans.py::_signal_group": _other(1, _LEFTOVER),
    "service/control.py::stop_service_host": _other(1, "the service host"),
    "service/platform_managers.py::linux_disable_stop": _other(1, "the service host"),
    "integrations/mobile_gateway.py::_terminate_process": _other(
        2, "the mobile gateway"
    ),
    "agent/launch_admission.py::_escalate_pid": _other(
        2, "a launch coordinator; the agents it started run in other sessions"
    ),
    "agent/launch_admission_coordinator.py::_terminate": _other(
        2, "a launch coordinator that did not start up"
    ),
    # --- Wake-ups -----------------------------------------------------------------
    "service/control.py::nudge_service_host": _other(1, _NOT_A_STOP),
    "ace/tui/graphics/_viewer_launch.py::notify_artifact_file_viewer_parent": _other(
        1, _NOT_A_STOP
    ),
    "screenshot/local.py::_request_export_with_retries": _other(1, _NOT_A_STOP),
    # --- Patch hooks and legacy background commands -------------------------------
    "ace/hooks/processes.py::_try_kill_process_group": _other(
        1, "a Patch hook command"
    ),
    "ace/scheduler/hook_checks.py::check_hooks": _other(1, "a Patch hook command"),
    "ace/tui/bgcmd.py::stop_legacy_background_command": _other(
        1, "a background command from before those were procs"
    ),
    # --- Helper processes ---------------------------------------------------------
    "ace/hooks/processes.py::_ps_process_state": _other(1, _HELPER),
    "ace/tui/graphics/_viewer_video_scrub.py::ScrubTrack.cancel": _other(1, _HELPER),
    "ace/tui/session_proc_reporter.py::_kill_process_group": _other(2, _HELPER),
    "ace/tui/session_proc_reporter.py::_terminate_process_group": _other(2, _HELPER),
    "agent/launch_condition_runtime.py::_kill_group": _other(2, _HELPER),
    "axe/chop_script_runner.py::stream_chop_script": _other(2, _HELPER),
    "axe/clan_summary_script.py::_signal_process_group": _other(5, _HELPER),
    "axe/run_agent_lean_wait.py::_Probe.stop": _other(2, _HELPER),
    "bead/_stream_integrity_git.py::batch_show_texts": _other(1, _HELPER),
    "bead/attachments/git_store/plumbing.py::stream_blob": _other(3, _HELPER),
    "bead/attachments/rclone_store.py::RcloneAttachmentStore._stream_remote": _other(
        2, _HELPER
    ),
    "core/process_identity.py::_run_text_command": _other(1, _HELPER),
    "dev_update/stream_command.py::_interrupt_process_group": _other(2, _HELPER),
    "dev_update/stream_command.py::_kill_process_group": _other(2, _HELPER),
    "dev_update/stream_command.py::_terminate_process_group": _other(2, _HELPER),
    "dispatch/_tailnet_status.py::_kill_process": _other(1, _HELPER),
    "finalizers/bounded_subprocess.py::_signal_process_group": _other(3, _HELPER),
    "llm_provider/_subprocess_plain.py::start_interrupt_monitor._monitor_interrupt": (
        _other(1, _HELPER)
    ),
    "llm_provider/_subprocess_reap.py::_stop_process": _other(2, _HELPER),
    "llm_provider/usage/agy.py::_kill_process_group": _other(2, _HELPER),
    "llm_provider/usage/transport.py::_signal_group": _other(2, _HELPER),
    "llm_provider/usage/transport.py::_signal_owned_process_groups": _other(1, _HELPER),
    "llm_provider/usage/transport.py::_terminate_process_tree": _other(1, _HELPER),
    "noninteractive_subprocess.py::_kill_process_group": _other(2, _HELPER),
    "noninteractive_subprocess.py::_terminate_process_group": _other(2, _HELPER),
    "notification_gates/command_runner.py::_run_command_streaming": _other(1, _HELPER),
    "pager/_resolve_path_search.py::_kill_and_reap_process": _other(2, _HELPER),
    "reboot/helper.py::_disarm_and_reap": _other(
        2, "its own sudo child after closing the reboot control pipe"
    ),
    "sdd/_git_runner.py::_signal_streaming_git_group": _other(1, _HELPER),
    "sdd/_git_runner.py::_signal_streaming_git_process": _other(2, _HELPER),
    "vcs_provider/_command_runner.py::CommandRunner._run_streaming": _other(1, _HELPER),
    "workflows/commit/rebase_gate_process.py::_terminate_group": _other(3, _HELPER),
}


def test_every_signal_sender_is_listed() -> None:
    found = scan_sources()
    listed = {name: sender.count for name, sender in _SENDERS.items()}

    unlisted = {name: n for name, n in found.items() if n != listed.get(name)}
    gone = sorted(set(listed) - set(found))

    assert not unlisted, f"list what these stop, see {__file__}: {unlisted}"
    assert not gone, f"these send no signal any more, so drop them: {gone}"


@pytest.mark.parametrize(
    "name", [name for name, sender in _SENDERS.items() if sender.saved_in]
)
def test_the_request_is_saved_before_the_signal(name: str) -> None:
    sender = _SENDERS[name]
    assert sender.saved_in is not None and sender.saved_by is not None
    saves = _call_lines(sender.saved_in, {sender.saved_by})
    assert saves, f"{sender.saved_in} does not call {sender.saved_by} any more"
    if sender.saved_in == name:
        assert min(saves) < min(_sender_lines(name))


def test_hijack_paths_record_intent_and_pin_before_signalling() -> None:
    personal = (
        "agent/hijack/_stop_orchestrator_transaction.py::execute_stop_transaction"
    )
    reserve = "reboot/_pause_stop.py::_reserve"
    pause = "reboot/_pause_stop.py::stop_for_pause"
    for caller in (personal, reserve):
        assert min(_call_lines(caller, {"write_stop_intent"})) < min(
            _call_lines(caller, {"pin_claim"})
        )
    for caller, prepare in ((personal, "pin_claim"), (pause, "_reserve")):
        assert min(_call_lines(caller, {prepare})) < min(
            _call_lines(caller, {"terminate_with_retry"})
        )


def test_the_scan_sees_each_way_to_send_a_signal() -> None:
    source = """
import os, signal, subprocess

def probe(pid):
    os.kill(pid, 0)

def direct(pid):
    os.kill(pid, signal.SIGTERM)
    os.killpg(os.getpgid(pid), 9)

def child(proc):
    proc.terminate()
    proc.send_signal(signal.SIGINT)

def passed_on(pid, kill=os.kill):
    return kill

def command(pid):
    subprocess.run(["kill", str(pid)])
    subprocess.run(["systemctl", "--user", "stop", "x.scope"])

class Tree:
    def end(self, pid):
        self._killpg(pid, 15)
        terminate_agent_processes(pid)
"""
    assert sorted(scan_module(ast.parse(source))) == [
        "Tree.end",
        "Tree.end",
        "child",
        "child",
        "command",
        "command",
        "direct",
        "direct",
        "passed_on",
    ]


def _function(name: str) -> ast.AST:
    path, _, qualname = name.partition("::")
    node: ast.AST = ast.parse((SRC / "sase" / path).read_text(encoding="utf-8"))
    for part in qualname.split("."):
        node = next(
            child
            for child in ast.walk(node)
            if isinstance(child, ast.FunctionDef | ast.ClassDef) and child.name == part
        )
    return node


def _call_lines(name: str, callees: set[str]) -> list[int]:
    return [
        node.lineno
        for node in ast.walk(_function(name))
        if isinstance(node, ast.Call)
        and getattr(node.func, "attr", getattr(node.func, "id", None)) in callees
    ]


def _sender_lines(name: str) -> list[int]:
    return _call_lines(
        name,
        {
            "kill",
            "killpg",
            "terminate",
            "_signal_target",
            "terminate_agent_processes",
            "terminate_supervisor",
        },
    )
