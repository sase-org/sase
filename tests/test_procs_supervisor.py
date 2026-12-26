"""Crash-boundary tests for the detached named-proc supervisor."""

from __future__ import annotations

import os
import signal
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

import pytest

from sase.ace.hooks.processes import is_process_running
from sase.procs import (
    get_proc,
    kill_proc,
    read_proc_log_tail,
    submit_proc,
    wait_for_proc,
)


def test_supervisor_is_reparented_away_from_the_starter(
    monkeypatch: Any, tmp_path: Path
) -> None:
    monkeypatch.setenv("SASE_HOME", str(tmp_path / "home"))
    proc = submit_proc(
        [sys.executable, "-c", "import time; time.sleep(30)"],
        label="Reparent",
        cwd=tmp_path,
        origin="test",
    )
    running = _wait_for_running(proc.proc_id)
    assert running.pid is not None
    assert _ppid(running.pid) != os.getpid()
    kill_proc(proc.proc_id)
    wait_for_proc(proc.proc_id, timeout=15)


def test_starter_exit_does_not_kill_a_released_proc(
    monkeypatch: Any, tmp_path: Path
) -> None:
    monkeypatch.setenv("SASE_HOME", str(tmp_path / "home"))
    marker = tmp_path / "alive"
    script = tmp_path / "starter.py"
    script.write_text(
        "\n".join(
            [
                "import os, sys, time",
                "from pathlib import Path",
                "from sase.procs import submit_proc",
                f"os.environ['SASE_HOME'] = {str(tmp_path / 'home')!r}",
                "proc = submit_proc(",
                "    [sys.executable, '-c', 'import time; time.sleep(8)'],",
                "    label='Orphan-proof',",
                f"    cwd={str(tmp_path)!r},",
                "    origin='test',",
                ")",
                f"Path({str(tmp_path / 'proc_id')!r}).write_text(proc.proc_id)",
            ]
        ),
        encoding="utf-8",
    )
    starter = os.spawnv(os.P_NOWAIT, sys.executable, [sys.executable, str(script)])
    proc_id_path = tmp_path / "proc_id"
    deadline = time.monotonic() + 15
    while time.monotonic() < deadline and not proc_id_path.exists():
        time.sleep(0.05)  # sase-test-wait: poll starter-written proc id
    assert proc_id_path.exists()
    _wait_for_process_exit(starter)

    proc_id = proc_id_path.read_text(encoding="utf-8")
    running = _wait_for_running(proc_id)
    assert running.pid is not None
    assert is_process_running(running.pid)
    marker.write_text("ok", encoding="utf-8")
    finished = wait_for_proc(proc_id, timeout=15)
    assert finished.status == "success"


def test_invalid_utf8_and_quiet_commands_settle(
    monkeypatch: Any, tmp_path: Path
) -> None:
    monkeypatch.setenv("SASE_HOME", str(tmp_path / "home"))
    noisy = submit_proc(
        [
            sys.executable,
            "-c",
            "import sys; sys.stdout.buffer.write(b'ok\\xff\\n'); sys.stdout.buffer.flush()",
        ],
        label="Binary",
        cwd=tmp_path,
        origin="test",
    )
    quiet = submit_proc(
        [sys.executable, "-c", "import time; time.sleep(0.2)"],
        label="Quiet",
        cwd=tmp_path,
        origin="test",
    )
    noisy_done = wait_for_proc(noisy.proc_id, timeout=15)
    quiet_done = wait_for_proc(quiet.proc_id, timeout=15)

    assert noisy_done.status == "success"
    log = read_proc_log_tail(noisy.proc_id, 10, log_path=noisy.log_path)
    assert "ok" in log
    assert quiet_done.status == "success"


def test_process_group_kill_reaps_grandchildren_and_resistant_children(
    monkeypatch: Any, tmp_path: Path
) -> None:
    monkeypatch.setenv("SASE_HOME", str(tmp_path / "home"))
    grandchild_pid = tmp_path / "gpid"
    proc = submit_proc(
        [
            sys.executable,
            "-c",
            (
                "import os, signal, subprocess, sys, time, pathlib\n"
                "signal.signal(signal.SIGTERM, signal.SIG_IGN)\n"
                "child = subprocess.Popen([\n"
                "    sys.executable,\n"
                "    '-c',\n"
                "    'import signal, time; '\n"
                "    'signal.signal(signal.SIGTERM, signal.SIG_IGN); '\n"
                "    'time.sleep(30)',\n"
                "])\n"
                f"path = pathlib.Path({str(grandchild_pid)!r})\n"
                "tmp = path.with_name(f'.{path.name}.{os.getpid()}.tmp')\n"
                "tmp.write_text(str(child.pid), encoding='utf-8')\n"
                "os.replace(tmp, path)\n"
                "time.sleep(30)\n"
            ),
        ],
        label="Group",
        cwd=tmp_path,
        origin="test",
    )
    running = _wait_for_running(proc.proc_id)
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline and not grandchild_pid.exists():
        time.sleep(0.05)  # sase-test-wait: poll grandchild pid file
    assert grandchild_pid.exists(), "grandchild pid file was never published"
    gpid = int(grandchild_pid.read_text(encoding="utf-8"))
    assert is_process_running(gpid)

    killed = kill_proc(proc.proc_id)
    wait_for_proc(proc.proc_id, timeout=20)

    assert killed.status == "killed"
    _wait_for_process_exit(gpid)
    if running.pid is not None:
        _wait_for_process_exit(running.pid)


def test_pid_reuse_is_not_treated_as_a_live_supervisor(
    monkeypatch: Any, tmp_path: Path
) -> None:
    from sase.procs import reconcile_running_procs
    from sase.procs.models import Proc
    from sase.procs.store import append_proc

    monkeypatch.setenv("SASE_HOME", str(tmp_path / "home"))
    reused = Proc(
        proc_id="reusedshell1",
        label="reuse",
        kind="command",
        status="running",
        lifecycle="named-proc",
        command=["true"],
        argv=["true"],
        cwd=str(tmp_path),
        origin="test",
        created_at="2026-07-25T12:00:00Z",
        log_path=str(tmp_path / "reusedshell1.log"),
        request_fingerprint="sha256:reuse",
        reserved_by="test",
        supervisor_id="ffffeeee-dead-beef-0000-111122223333:1",
        pid=os.getpid(),
    )
    append_proc(reused)
    reconciled = reconcile_running_procs()
    current = get_proc(reused.proc_id)
    assert current is not None
    assert current.proc_id in {item.proc_id for item in reconciled}
    assert current.status == "error"


def _wait_for_running(proc_id: str) -> Any:
    deadline = time.monotonic() + 15
    while time.monotonic() < deadline:
        proc = get_proc(proc_id)
        assert proc is not None
        if proc.status == "running":
            return proc
        if proc.status not in {"pending", "running"}:
            pytest.fail(f"proc became {proc.status} before it was observed running")
        time.sleep(min(0.025, max(0.0, deadline - time.monotonic())))
    pytest.fail("proc did not enter running state")


def _wait_for_process_exit(pid: int) -> None:
    deadline = time.monotonic() + 15
    while time.monotonic() < deadline:
        if not is_process_running(pid):
            return
        time.sleep(min(0.025, max(0.0, deadline - time.monotonic())))
    pytest.fail(f"process {pid} did not exit")


def _ppid(pid: int) -> int:
    try:
        lines = Path(f"/proc/{pid}/status").read_text(encoding="utf-8").splitlines()
    except OSError:
        result = subprocess.run(
            ["ps", "-o", "ppid=", "-p", str(pid)],
            capture_output=True,
            check=False,
            text=True,
        )
        if result.returncode == 0 and result.stdout.strip():
            return int(result.stdout.strip())
        raise AssertionError(f"no PPid for {pid}") from None
    for line in lines:
        if line.startswith("PPid:"):
            return int(line.split()[1])
    raise AssertionError(f"no PPid for {pid}")


def test_termination_intent_is_written_before_signaling_and_first_wins(
    monkeypatch: Any, tmp_path: Path
) -> None:
    from types import SimpleNamespace

    from sase.procs import supervisor
    from sase.procs.runtime import read_termination_intent

    monkeypatch.setenv("SASE_HOME", str(tmp_path / "home"))
    seen: list[tuple[str | None, int]] = []
    monkeypatch.setattr(
        supervisor,
        "_signal_group",
        lambda _pgid, signum: seen.append((read_termination_intent("p1"), signum)),
    )
    termination = supervisor._Termination("p1")
    termination.attach(SimpleNamespace(pid=4242, poll=lambda: None))  # type: ignore[arg-type]

    termination.trigger_timeout("idle")
    assert seen == [("idle-timeout", signal.SIGTERM)]

    # A later stop must not rewrite the first recorded intent.
    termination.note_signal(signal.SIGTERM, None)
    termination.pass_on_signal()
    assert read_termination_intent("p1") == "idle-timeout"

    monkeypatch.setattr(supervisor, "_stop_was_requested", lambda _proc_id: True)
    stopped = supervisor._Termination("p2")
    stopped.attach(SimpleNamespace(pid=4243, poll=lambda: None))  # type: ignore[arg-type]
    stopped.note_signal(signal.SIGTERM, None)
    stopped.pass_on_signal()
    stopped.trigger_timeout("total")
    assert read_termination_intent("p2") == "stop"
    assert read_termination_intent("never-written") is None


def test_termination_intent_writer_never_breaks_the_signal_path(
    monkeypatch: Any, tmp_path: Path
) -> None:
    from sase.procs import runtime

    monkeypatch.setenv("SASE_HOME", str(tmp_path / "home"))

    def unwritable(_path: Path, _payload: dict[str, Any]) -> None:
        raise OSError("read-only filesystem")

    monkeypatch.setattr(runtime, "write_json_atomic", unwritable)
    runtime.write_termination_intent("p3", "stop")
    assert runtime.read_termination_intent("p3") is None
    runtime.write_termination_intent("p3", "not-an-intent")
    assert runtime.read_termination_intent("p3") is None


def test_real_supervisor_records_timeout_and_stop_intents(
    monkeypatch: Any, tmp_path: Path
) -> None:
    from sase.procs.runtime import read_termination_intent

    monkeypatch.setenv("SASE_HOME", str(tmp_path / "home"))
    slow = submit_proc(
        [sys.executable, "-c", "import time; time.sleep(30)"],
        label="Total timeout",
        cwd=tmp_path,
        origin="test",
        timeout_seconds=1,
    )
    finished = wait_for_proc(slow.proc_id, timeout=30)
    assert isinstance(finished.result, dict)
    assert finished.result["termination_reason"] == "total-timeout"
    assert read_termination_intent(slow.proc_id) == "total-timeout"

    victim = submit_proc(
        [sys.executable, "-c", "import time; time.sleep(30)"],
        label="Stopped",
        cwd=tmp_path,
        origin="test",
    )
    _wait_for_running(victim.proc_id)
    kill_proc(victim.proc_id)
    wait_for_proc(victim.proc_id, timeout=30)
    assert read_termination_intent(victim.proc_id) == "stop"
