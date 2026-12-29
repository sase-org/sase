"""A deliberate stop leaves a readable request, whatever became of its target."""

from __future__ import annotations

import errno
import json
import os
import signal
import subprocess
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest

from sase.ace.patch import HookEntry, HookStatusLine
from sase.agent._user_kill_intent import (
    has_hijack_intent,
    has_user_kill_intent,
    user_kill_intent_path,
    user_kill_intent_source,
    write_user_kill_intent,
)
from sase.agent.launch_types import AgentLaunchResult
from sase.agent.partial_launch import rollback_partial_launch_results
from sase.agent.stop_requests import stop_review_agent
from sase.agent.user_kill import request_user_kill
from sase.artifacts import create_artifacts_directory
from sase.core.process_identity import process_identity_token
from sase.core.stop_notes import UNSAVED_STOP_NOTE
from sase.procs import get_proc, kill_proc, submit_proc
from sase.procs.request import ProcSubmitRequest
from sase.procs.submission import (
    ProcControlError,
    ProcSubmitError,
    stop_named_proc,
    submit_proc_request,
)
from sase.running_field import ClaimResult, WorkspaceClaimError

_TIMESTAMP = "260101_120000"


@pytest.fixture
def child() -> Iterator[subprocess.Popen[bytes]]:
    """A process in a group of its own, as every agent runner is."""
    process = subprocess.Popen(["sleep", "60"], start_new_session=True)
    yield process
    if process.poll() is None:
        process.kill()
    process.wait()


@pytest.fixture
def exited_pid() -> int:
    process = subprocess.Popen(["true"], start_new_session=True)
    process.wait()
    return process.pid


@pytest.fixture
def full_disk(monkeypatch: pytest.MonkeyPatch) -> None:
    def fail(*_args: object, **_kwargs: object) -> None:
        raise OSError(errno.ENOSPC, "No space left on device")

    monkeypatch.setattr("sase.agent._user_kill_intent._atomic_write_json", fail)


def _launch_result(pid: int, artifacts_dir: str = "") -> AgentLaunchResult:
    return AgentLaunchResult(
        pid=pid,
        workspace_num=7,
        workspace_dir="/workspace/7",
        output_path="/tmp/out.txt",
        project_name="proj",
        timestamp=_TIMESTAMP,
        artifacts_dir=artifacts_dir,
    )


def _request(directory: str | Path) -> dict[str, Any]:
    return json.loads(user_kill_intent_path(directory).read_text(encoding="utf-8"))


# --- Agents -------------------------------------------------------------------------


def test_partial_launch_records_the_stop_before_the_signal(
    tmp_path: Path,
    child: subprocess.Popen[bytes],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    recorded_first: list[bool] = []
    real_killpg = os.killpg

    def killpg(pgid: int, sig: int) -> None:
        recorded_first.append(has_user_kill_intent(tmp_path))
        real_killpg(pgid, sig)

    monkeypatch.setattr("sase.agent.partial_launch.os.killpg", killpg)

    rollback = rollback_partial_launch_results(
        [_launch_result(child.pid, str(tmp_path))]
    )

    assert rollback.terminated_pids == (child.pid,)
    assert recorded_first == [True]
    assert child.wait(timeout=5) == -signal.SIGTERM
    assert _request(tmp_path)["pid"] == child.pid


def test_partial_launch_records_a_stop_whose_target_already_exited(
    exited_pid: int,
) -> None:
    # Without a recorded directory it is worked out from the launch itself.
    rollback = rollback_partial_launch_results([_launch_result(exited_pid)])

    assert rollback.terminated_pids == ()
    directory = create_artifacts_directory("ace-run", "proj", _TIMESTAMP)
    assert _request(directory)["pid"] == exited_pid


def test_partial_launch_stops_an_agent_whose_request_cannot_be_saved(
    tmp_path: Path, child: subprocess.Popen[bytes], full_disk: None
) -> None:
    del full_disk
    rollback_partial_launch_results([_launch_result(child.pid, str(tmp_path))])

    assert child.wait(timeout=5) == -signal.SIGTERM
    assert not has_user_kill_intent(tmp_path)


def _spawn(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> AgentLaunchResult:
    from sase.agent.launcher import spawn_agent_subprocess

    workspace = tmp_path / "workspace"
    workspace.mkdir(exist_ok=True)
    output = tmp_path / "output.txt"
    monkeypatch.setattr("sase.core.paths.sharded_path", lambda *_args: str(output))
    monkeypatch.setattr("sase.config.require_agent_owner_identity", lambda: None)
    return spawn_agent_subprocess(
        cl_name="proj",
        project_file="/tmp/projects/proj/proj.sase",
        workspace_dir=str(workspace),
        workspace_num=3,
        workflow_name=f"ace(run)-{_TIMESTAMP}",
        prompt="do work",
        timestamp=_TIMESTAMP,
        project_name="proj",
    )


def test_failed_claim_records_the_stop_and_a_retry_starts_clean(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    directory = create_artifacts_directory("ace-run", "proj", _TIMESTAMP)
    recorded_when_stopped: list[bool] = []
    recorded_at_start: list[bool] = []

    def spawn(
        _prepared: object, *, env: object, claim_callback: Callable[[int], bool]
    ) -> int:
        del env
        recorded_at_start.append(has_user_kill_intent(directory))
        try:
            claim_callback(4242)
        except BaseException:
            # This is where Rust stops the child.
            recorded_when_stopped.append(has_user_kill_intent(directory))
            raise
        return 4242

    monkeypatch.setattr(
        "sase.core.agent_launch_facade.spawn_prepared_agent_process", spawn
    )
    lost = ClaimResult(success=False, error="taken")
    with (
        patch("sase.running_field.claim_workspace", return_value=lost),
        pytest.raises(WorkspaceClaimError),
    ):
        _spawn(tmp_path, monkeypatch)
    assert recorded_when_stopped == [True]
    assert _request(directory)["pid"] == 4242

    # The same launch is tried again with the same artifacts directory.
    won = ClaimResult(success=True)
    with patch("sase.running_field.claim_workspace", return_value=won):
        result = _spawn(tmp_path, monkeypatch)

    assert result.artifacts_dir == directory
    assert recorded_at_start == [False, False]
    assert not has_user_kill_intent(directory)


def test_a_new_launch_keeps_a_person_s_request(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    directory = create_artifacts_directory("ace-run", "proj", _TIMESTAMP)
    write_user_kill_intent(directory, pid=1, source="ace_tui")
    monkeypatch.setattr(
        "sase.core.agent_launch_facade.spawn_prepared_agent_process",
        lambda _prepared, *, env, claim_callback: 4242,
    )

    _spawn(tmp_path, monkeypatch)

    assert user_kill_intent_source(directory) == "ace_tui"


def test_hijack_rollback_records_the_stop_of_its_successor(
    tmp_path: Path, child: subprocess.Popen[bytes]
) -> None:
    from sase.agent.hijack._recover_confirm_rollback import _default_terminate_successor

    outcome = _default_terminate_successor(
        child.pid, str(tmp_path), process_identity_token(child.pid)
    )

    assert outcome["verified_dead"] is True
    assert _request(tmp_path)["pid"] == child.pid


def test_hijack_rollback_stops_nothing_that_it_cannot_record(
    tmp_path: Path, child: subprocess.Popen[bytes], full_disk: None
) -> None:
    from sase.agent.hijack._recover_confirm_rollback import _default_terminate_successor

    del full_disk
    outcome = _default_terminate_successor(
        child.pid, str(tmp_path), process_identity_token(child.pid)
    )

    assert outcome == {"verified_dead": False, "state": "intent_failed"}
    assert child.poll() is None


@pytest.mark.parametrize(
    ("agent", "workflow_dir"),
    [
        ("mentor_code-style", "mentor-code-style"),
        ("crs", "crs"),
        ("fix_hook", "fix-hook"),
        ("summarize_hook", "summarize-hook"),
    ],
)
def test_review_agent_stop_is_recorded_where_its_runner_writes(
    agent: str, workflow_dir: str, child: subprocess.Popen[bytes]
) -> None:
    signalled = stop_review_agent(
        "/tmp/projects/proj/proj.sase",
        f"{agent}-{child.pid}-{_TIMESTAMP}",
        child.pid,
        reason="test",
    )

    assert signalled
    assert child.wait(timeout=5) == -signal.SIGTERM
    directory = create_artifacts_directory(workflow_dir, "proj", _TIMESTAMP)
    assert _request(directory)["pid"] == child.pid


def test_review_agent_that_already_exited_still_gets_a_request(exited_pid: int) -> None:
    assert not stop_review_agent(
        "/tmp/projects/proj/proj.sase",
        f"crs-{exited_pid}-{_TIMESTAMP}",
        exited_pid,
        reason="test",
    )

    directory = create_artifacts_directory("crs", "proj", _TIMESTAMP)
    assert has_user_kill_intent(directory)


def test_removing_a_hook_records_the_stop_of_its_agent(exited_pid: int) -> None:
    from sase.ace.hooks.processes import kill_running_processes_for_hooks

    line = HookStatusLine(
        commit_entry_num="1",
        timestamp="251231_120000",
        status="RUNNING",
        duration=None,
        suffix=f"fix_hook-{exited_pid}-{_TIMESTAMP}",
        suffix_type="running_agent",
    )
    hook = HookEntry(command="make test", status_lines=[line])

    kill_running_processes_for_hooks(
        [hook], {0}, project_file="/tmp/projects/proj/proj.sase"
    )

    directory = create_artifacts_directory("fix-hook", "proj", _TIMESTAMP)
    assert has_user_kill_intent(directory)


@pytest.mark.parametrize("wait", [True, False])
def test_a_person_s_kill_goes_ahead_without_a_request_and_says_so(
    tmp_path: Path, child: subprocess.Popen[bytes], full_disk: None, wait: bool
) -> None:
    del full_disk
    result = request_user_kill(
        child.pid, artifacts_dir=tmp_path, source="test", wait=wait
    )

    assert result.success
    assert not result.request_saved
    assert child.wait(timeout=5) == -signal.SIGTERM


def test_a_saved_request_is_not_reported_as_missing(
    tmp_path: Path, child: subprocess.Popen[bytes]
) -> None:
    assert request_user_kill(
        child.pid, artifacts_dir=tmp_path, source="test"
    ).request_saved


# --- Watched commands ---------------------------------------------------------------


def _unsaved(monkeypatch: pytest.MonkeyPatch) -> None:
    def fail(*_args: object, **_kwargs: object) -> None:
        raise OSError(errno.ENOSPC, "No space left on device")

    monkeypatch.setattr("sase.procs._submission_shared.request_proc_stop", fail)


def test_failed_start_records_the_stop_of_its_supervisor(tmp_path: Path) -> None:
    started: list[int] = []

    def fail(supervisor: Any) -> None:
        started.append(supervisor.pid)
        raise RuntimeError("the workspace is taken")

    with pytest.raises(ProcSubmitError, match="the workspace is taken"):
        submit_proc_request(
            ProcSubmitRequest(
                argv=["sleep", "60"],
                label="fails",
                cwd=tmp_path,
                origin="test",
                proc_id="failedstart1",
            ),
            after_spawn=fail,
        )

    row = get_proc("failedstart1")
    assert started and row is not None
    # The supervisor may get to settle its own row before it exits.
    assert row.status in {"error", "killed"}
    assert row.stop_requested_at is not None
    assert row.stop_reason == "failed start"


def test_a_person_s_stop_of_a_proc_goes_ahead_without_a_request(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    proc = submit_proc(["sleep", "60"], label="sleep", cwd=tmp_path)
    _unsaved(monkeypatch)

    stopped = stop_named_proc(proc)

    assert stopped.status == "killed"
    assert stopped.stop_requested_at is None
    assert "without a saved request" in caplog.text


def test_a_stop_that_must_be_recorded_signals_nothing_without_a_request(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    proc = submit_proc(["sleep", "60"], label="sleep", cwd=tmp_path)
    try:
        with monkeypatch.context() as context:
            _unsaved(context)
            with pytest.raises(ProcControlError, match="nothing was signalled"):
                stop_named_proc(proc, must_record=True)
        running = get_proc(proc.proc_id)
        assert running is not None and running.status in {"pending", "running"}
    finally:
        assert kill_proc(proc.proc_id).status == "killed"


def test_proc_kill_tells_the_person_that_the_request_was_not_saved(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from sase.main.parser import create_parser
    from sase.main.proc_handler import handle_proc_command

    proc = submit_proc(["sleep", "60"], label="sleep", cwd=tmp_path)
    _unsaved(monkeypatch)

    with pytest.raises(SystemExit) as done:
        handle_proc_command(create_parser().parse_args(["proc", "kill", proc.proc_id]))

    assert done.value.code == 0
    assert UNSAVED_STOP_NOTE in capsys.readouterr().out


def test_legacy_proc_records_the_stop(
    monkeypatch: pytest.MonkeyPatch, child: subprocess.Popen[bytes]
) -> None:
    from sase.procs import runner
    from sase.procs.models import Proc
    from sase.procs.store import append_proc

    append_proc(
        Proc(
            proc_id="legacyproc01",
            label="legacy",
            command=["sleep", "60"],
            cwd="/tmp",
            origin="test",
            log_path="/tmp/legacyproc01.log",
            kind="command",
            status="running",
            created_at="2026-01-01T12:00:00Z",
            pid=child.pid,
        )
    )
    monkeypatch.setattr(runner, "_supervisor_process_matches", lambda _proc: True)

    killed = kill_proc("legacyproc01")

    assert child.wait(timeout=5) == -signal.SIGTERM
    assert killed.status == "killed"
    assert killed.stop_requested_at is not None


def test_monitor_stop_keeps_the_request_of_a_hijack(
    tmp_path: Path, child: subprocess.Popen[bytes], monkeypatch: pytest.MonkeyPatch
) -> None:
    from sase.monitor import store
    from sase.monitor.models import MonitorRecord

    record = MonitorRecord(
        monitor_id="aaa",
        member_agent_name="acme--mon",
        lane="acme",
        project_name="proj",
        artifacts_dir=str(tmp_path),
        timestamp="20260812120000",
        command="sleep 60",
        cwd="/work",
        reason="test",
        label="sleep",
        start_status="MONITORING",
        stop_status="MONITORED",
        timeout_seconds=60.0,
        tail_lines=200,
        monitor_state="running",
        pid=child.pid,
        supervisor_identity=process_identity_token(child.pid),
    )
    monkeypatch.setattr(
        store, "_wait_for_monitor_stop", lambda current, *_args: current
    )
    write_user_kill_intent(
        tmp_path, pid=child.pid, source="hijack", mode="hijack", hijack_id="h1"
    )

    store.stop_monitor(record)

    assert child.wait(timeout=5) == -signal.SIGTERM
    assert has_hijack_intent(tmp_path)

    user_kill_intent_path(tmp_path).unlink()
    store.stop_monitor(record)
    # Its supervisor is gone by now, so nothing had to be stopped.
    assert not has_user_kill_intent(tmp_path)
