"""A watched command that nobody asked to stop is lost, not stopped.

Real supervisors get a real SIGTERM, with and without a saved stop request.
"""

from __future__ import annotations

import os
import signal
import sys
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from sase.ace.hooks.processes import is_process_running
from sase.core.cut_off import CUT_OFF_GRACE_SECONDS
from sase.procs import get_proc, kill_proc, reconcile_running_procs, submit_proc
from sase.procs import _submission_reconcile, runtime, supervisor
from sase.procs.models import Proc
from sase.procs.runtime import cut_off_age_seconds, read_termination_intent

_SLEEP = [sys.executable, "-c", "import time; time.sleep(60)"]


@pytest.fixture(autouse=True)
def _home(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("SASE_HOME", str(tmp_path / "home"))


def _row(proc_id: str) -> Proc:
    proc = get_proc(proc_id)
    assert proc is not None
    return proc


def _start(tmp_path: Path, command: list[str] = _SLEEP) -> Proc:
    proc = submit_proc(command, label="Watched", cwd=tmp_path, origin="test")
    deadline = time.monotonic() + 15
    while time.monotonic() < deadline:
        row = _row(proc.proc_id)
        # The command's own group is recorded once it runs.
        if row.status == "running" and row.pgid not in (None, row.pid):
            return row
        time.sleep(0.02)  # sase-test-wait: polls a real supervisor
    pytest.fail("the command did not start")


def _wait_gone(*pids: int | None) -> None:
    deadline = time.monotonic() + 15
    while time.monotonic() < deadline:
        if not any(pid and is_process_running(pid) for pid in pids):
            return
        time.sleep(0.02)  # sase-test-wait: polls real processes
    pytest.fail(f"still running: {pids}")


def _signal_supervisor(row: Proc, signum: int = signal.SIGTERM) -> None:
    assert row.pid is not None
    os.kill(row.pid, signum)
    _wait_gone(row.pid, row.pgid)


def _pretend_next_boot(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        _submission_reconcile, "supervisor_from_previous_boot", lambda _id: True
    )


@pytest.mark.parametrize("signum", [signal.SIGTERM, signal.SIGINT])
def test_unasked_signal_leaves_the_row_for_the_next_boot(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, signum: int
) -> None:
    row = _start(tmp_path)
    _signal_supervisor(row, signum)

    left = _row(row.proc_id)
    assert (left.status, left.stop_requested_at) == ("running", None)
    assert left.result is None
    assert read_termination_intent(row.proc_id) == "cut-off"
    assert "nobody asked for a stop" in Path(row.log_path).read_text(encoding="utf-8")

    _pretend_next_boot(monkeypatch)
    reconcile_running_procs()
    lost = _row(row.proc_id)
    assert lost.status == "error"
    assert (lost.result or {})["termination_reason"] == "reboot"


def test_unasked_signal_without_a_restart_ends_as_lost_after_the_grace(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    row = _start(tmp_path)
    _signal_supervisor(row)

    # The machine may still be going down, so nothing is settled yet.
    reconcile_running_procs()
    assert _row(row.proc_id).status == "running"

    monkeypatch.setattr(
        _submission_reconcile, "cut_off_age_seconds", lambda _id: CUT_OFF_GRACE_SECONDS
    )
    reconcile_running_procs()
    lost = _row(row.proc_id)
    assert lost.status == "error"
    assert (lost.result or {})["termination_reason"] == "supervisor-loss"


def test_requested_stop_settles_as_before(tmp_path: Path) -> None:
    row = _start(tmp_path)

    stopped = kill_proc(row.proc_id)

    assert stopped.status == "killed"
    assert stopped.stop_requested_at is not None
    assert (stopped.result or {})["termination_reason"] == "stop"
    assert read_termination_intent(row.proc_id) == "stop"
    assert cut_off_age_seconds(row.proc_id) is None


def test_command_that_ignores_the_signal_is_killed(tmp_path: Path) -> None:
    ready = tmp_path / "ready"
    row = _start(
        tmp_path,
        [
            sys.executable,
            "-c",
            "import pathlib, signal, sys, time\n"
            "signal.signal(signal.SIGTERM, signal.SIG_IGN)\n"
            "pathlib.Path(sys.argv[1]).touch()\n"
            "time.sleep(60)\n",
            str(ready),
        ],
    )
    deadline = time.monotonic() + 15
    while not ready.exists():
        assert time.monotonic() < deadline
        time.sleep(0.02)  # sase-test-wait: polls a real command

    _signal_supervisor(row)

    assert _row(row.proc_id).status == "running"


def test_signal_before_the_command_starts_leaves_the_row(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The supervisor's bootstrap reports a signal that came before it was ready."""
    row = SimpleNamespace(
        proc_id="early", status="pending", supervisor_id=None, stop_requested_at=None
    )
    settled: list[str] = []
    monkeypatch.setattr(supervisor.signal, "signal", lambda *_args: None)
    monkeypatch.setattr(supervisor, "get_proc", lambda _id: row)
    monkeypatch.setattr(
        supervisor,
        "settle_with_storage_retry",
        lambda *_args, **kwargs: (
            settled.append(kwargs["termination_reason"])
            or SimpleNamespace(status="error")
        ),
    )

    assert supervisor.run_supervisor("early", startup_signal=signal.SIGTERM) == 1
    assert settled == []

    row.stop_requested_at = "2026-12-26T12:00:00Z"
    assert supervisor.run_supervisor("early", startup_signal=signal.SIGTERM) == 1
    assert settled == ["launch-failure"]


def _run_command(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    *,
    timeout_kind: str | None,
    signalled: bool,
) -> dict[str, Any]:
    child = SimpleNamespace(pid=4242, returncode=0, poll=lambda: 0)
    termination = supervisor._Termination("known")
    termination.signalled = signalled
    monkeypatch.setattr(supervisor.subprocess, "Popen", lambda *_a, **_k: child)
    monkeypatch.setattr(supervisor, "update_proc", lambda *_a, **_k: None)
    monkeypatch.setattr(supervisor, "_wait_for_child", lambda *_a: timeout_kind)
    monkeypatch.setattr(supervisor, "_stop_was_requested", lambda _id: False)
    proc = SimpleNamespace(
        proc_id="known",
        argv=["true"],
        command=[],
        cwd=str(tmp_path),
        log_path="",
        session_id=None,
        timeout_seconds=1,
        idle_timeout_seconds=0,
    )
    return supervisor._run_command(proc, termination, None, None, None)  # type: ignore[arg-type]


def test_result_that_came_before_the_signal_stands(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    done = _run_command(monkeypatch, tmp_path, timeout_kind=None, signalled=False)
    assert (done["status"], done["termination_reason"]) == ("success", "success")

    timed_out = _run_command(
        monkeypatch, tmp_path, timeout_kind="total", signalled=True
    )
    assert timed_out["termination_reason"] == "total-timeout"


def test_unreadable_row_counts_as_no_request(monkeypatch: pytest.MonkeyPatch) -> None:
    def fail(_proc_id: str) -> None:
        raise OSError("the store cannot be read")

    monkeypatch.setattr(supervisor, "get_proc", fail)
    termination = supervisor._Termination("unreadable")
    assert not termination.cut_off
    termination.note_signal(signal.SIGTERM, None)
    assert termination.cut_off


def test_signal_handler_does_no_store_or_file_io(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def fail(*_args: object) -> None:
        raise AssertionError("the signal handler must not do any I/O")

    monkeypatch.setattr(supervisor, "get_proc", fail)
    monkeypatch.setattr(supervisor, "write_termination_intent", fail)
    monkeypatch.setattr(supervisor, "_signal_group", fail)
    termination = supervisor._Termination("handler")
    termination.attach(SimpleNamespace(pid=4242, poll=lambda: None))  # type: ignore[arg-type]
    termination.note_signal(signal.SIGTERM, None)
    assert termination.signalled


def test_cut_off_age_is_only_known_for_a_cut_off(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    assert cut_off_age_seconds("never") is None
    runtime.write_termination_intent("stopped", "stop")
    assert cut_off_age_seconds("stopped") is None
    monkeypatch.setattr(runtime.time, "time", lambda: 1000.0)
    runtime.write_termination_intent("cut", "cut-off")
    monkeypatch.setattr(runtime.time, "time", lambda: 1012.0)
    assert cut_off_age_seconds("cut") == 12.0
