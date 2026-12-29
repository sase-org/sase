"""Tests for the direct macOS process checks and their command fallback.

The faked cases run on every platform. The ``macos_only`` cases compare the
real system calls with ``ps`` and ``sysctl``.
"""

from __future__ import annotations

import ctypes
import errno
import json
import os
import re
import struct
import subprocess
import sys
import time
from collections.abc import Callable, Iterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from sase.ace.hooks import processes
from sase.core import darwin_process, process_identity
from sase.logs import toast_log
from sase.sessions import registry
from tests.conftest import redirect_sase_home

_PID = 4321
_BOOT = 1_790_000_000
_START = 1_790_000_500
_RUNNING = 2
_ZOMBIE = 5

macos_only = pytest.mark.skipif(
    sys.platform != "darwin", reason="needs the macOS system library"
)


class _FakeLibrary:
    """Stand-in for libSystem that answers like the macOS kernel."""

    def __init__(self) -> None:
        self.boot_seconds: int | None = _BOOT
        self.process: tuple[int, int] | None = (_RUNNING, _START)
        self.error = 0
        self.record_size = 136
        self.pidinfo_args: list[tuple[int, int, int]] = []

    def proc_pidinfo(
        self, pid: int, flavor: int, arg: int, buffer: Any, size: int
    ) -> int:
        self.pidinfo_args.append((pid, flavor, arg))
        if self.process is None:
            ctypes.set_errno(self.error)
            return 0
        assert size == 136
        status, start_seconds = self.process
        struct.pack_into("=I", buffer, 4, status)
        struct.pack_into("=Q", buffer, 120, start_seconds)
        return self.record_size

    def sysctlbyname(
        self, name: bytes, buffer: Any, _size: Any, _new: None, _new_size: int
    ) -> int:
        assert name == b"kern.boottime"
        if self.boot_seconds is None:
            return -1
        struct.pack_into("=qi", buffer, 0, self.boot_seconds, 250_000)
        return 0

    def fail(self, error: int) -> None:
        self.process = None
        self.error = error


@pytest.fixture
def started(monkeypatch: pytest.MonkeyPatch) -> list[Any]:
    """Record and refuse every subprocess, whichever ``Popen`` alias starts it."""
    argvs: list[Any] = []

    def refuse(_self: Any, args: Any, *_args: Any, **_kwargs: Any) -> None:
        argvs.append(args)
        raise OSError("no process may start here")

    monkeypatch.setattr(subprocess.Popen, "_execute_child", refuse)
    return argvs


@pytest.fixture
def no_procfs(monkeypatch: pytest.MonkeyPatch) -> None:
    """Make both callers behave as they do on a host without ``/proc``."""

    def missing(path: str, *_args: Any, **_kwargs: Any) -> None:
        raise FileNotFoundError(path)

    monkeypatch.setattr(process_identity, "_PROC_ROOT", Path("/missing-proc"))
    monkeypatch.setattr(process_identity, "_can_use_darwin_fallback", lambda: True)
    monkeypatch.setattr(processes, "open", missing, raising=False)


@pytest.fixture
def library(monkeypatch: pytest.MonkeyPatch, no_procfs: None) -> _FakeLibrary:
    fake = _FakeLibrary()
    monkeypatch.setattr(darwin_process, "_load_system_library", lambda: fake)
    monkeypatch.setattr(processes.os, "kill", lambda _pid, _signal: None)
    return fake


@pytest.fixture
def commands(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Answer the ``ps`` and ``sysctl`` fallbacks, recording which ones ran."""
    ran: list[str] = []
    lstart = datetime.fromtimestamp(_START).strftime("%a %b %d %H:%M:%S %Y")

    def run(argv: list[str]) -> tuple[int, str]:
        ran.append(argv[0])
        if argv[0] == "sysctl":
            return 0, f"{{ sec = {_BOOT}, usec = 250000 }} Mon Sep 21 2026\n"
        return 0, f"{lstart}\n"

    def state(_pid: int) -> str:
        ran.append("ps")
        return "Z"

    monkeypatch.setattr(process_identity, "_run_text_command", run)
    monkeypatch.setattr(processes, "_ps_process_state", state)
    return ran


def test_full_record_answers_without_a_command(
    library: _FakeLibrary, started: list[Any]
) -> None:
    assert processes.is_process_running(_PID)
    assert process_identity.process_identity_token(_PID) == f"darwin-{_BOOT}:{_START}"
    assert process_identity.current_boot_time_utc() == datetime.fromtimestamp(
        _BOOT, UTC
    )
    assert started == []
    # arg=1 is what makes zombies visible.
    assert set(library.pidinfo_args) == {(_PID, 3, 1)}


def test_zombie_record_is_not_running(
    library: _FakeLibrary, started: list[Any]
) -> None:
    library.process = (_ZOMBIE, _START)

    assert not processes.is_process_running(_PID)
    assert started == []


def test_missing_process_does_not_start_ps(
    library: _FakeLibrary, started: list[Any]
) -> None:
    library.fail(errno.ESRCH)

    assert not processes.is_process_running(_PID)
    assert process_identity.process_identity_token(_PID) == ""
    assert started == []


def _deny(library: _FakeLibrary) -> None:
    library.fail(errno.EPERM)


def _shorten(library: _FakeLibrary) -> None:
    library.record_size = 64


@pytest.mark.parametrize("break_call", [_deny, _shorten])
def test_unusable_record_falls_back_to_ps(
    library: _FakeLibrary,
    commands: list[str],
    break_call: Callable[[_FakeLibrary], None],
) -> None:
    break_call(library)

    assert not processes.is_process_running(_PID)
    assert process_identity.process_identity_token(_PID) == f"darwin-{_BOOT}:{_START}"
    assert commands == ["ps", "ps"]


def test_missing_library_falls_back_to_the_commands(
    library: _FakeLibrary, commands: list[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(darwin_process, "_load_system_library", lambda: None)

    assert not processes.is_process_running(_PID)
    assert process_identity.process_identity_token(_PID) == f"darwin-{_BOOT}:{_START}"
    assert sorted(commands) == ["ps", "ps", "sysctl"]


def test_failed_boot_time_call_falls_back_to_sysctl(
    library: _FakeLibrary, commands: list[str]
) -> None:
    library.boot_seconds = None

    assert process_identity.current_boot_id() == f"darwin-{_BOOT}"
    assert commands == ["sysctl"]


def test_boot_time_is_read_again_after_a_clock_correction(
    library: _FakeLibrary, started: list[Any]
) -> None:
    assert process_identity.current_boot_id() == f"darwin-{_BOOT}"
    library.boot_seconds = _BOOT + 1

    assert process_identity.current_boot_id() == f"darwin-{_BOOT + 1}"
    assert started == []


@pytest.mark.parametrize("pid", [-1, 2**31 + 7])
def test_pid_outside_the_kernel_range_is_not_looked_up(
    library: _FakeLibrary, pid: int
) -> None:
    assert darwin_process.read_darwin_process(pid) is None
    assert library.pidinfo_args == []


def test_library_is_not_loaded_on_other_platforms(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(darwin_process.sys, "platform", "linux")
    darwin_process._load_system_library.cache_clear()
    try:
        assert darwin_process.read_darwin_process(os.getpid()) is None
        assert darwin_process.read_darwin_boot_seconds() is None
    finally:
        darwin_process._load_system_library.cache_clear()


# --- Live sessions ---


def _poll_own_session(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, started: list[Any]
) -> None:
    redirect_sase_home(monkeypatch, tmp_path / "sase-home")
    toast_log._reset_current_toast_session(
        session_started_at="2026-07-25T12:00:00Z", pid=os.getpid()
    )
    try:
        identity = registry.register_session()
        assert identity is not None
        record = json.loads(
            registry.session_record_path(identity.session_id).read_text()
        )
        assert record["process_identity"]["boot_id"].startswith("darwin-")

        for _ in range(3):
            assert registry.live_sessions() == [identity]
        assert started == []
    finally:
        toast_log._reset_current_toast_session()


def test_polling_live_sessions_starts_no_process(
    library: _FakeLibrary,
    started: list[Any],
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    _poll_own_session(monkeypatch, tmp_path, started)


@macos_only
def test_macos_polling_live_sessions_starts_no_process(
    started: list[Any], monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _poll_own_session(monkeypatch, tmp_path, started)


# --- The real macOS calls against ``ps`` and ``sysctl`` ---


def _ps(field: str, pid: int) -> str:
    completed = subprocess.run(
        ["ps", "-o", f"{field}=", "-p", str(pid)],
        capture_output=True,
        check=False,
        text=True,
    )
    return completed.stdout.strip()


def _ps_start_seconds(pid: int) -> int:
    started_at = datetime.strptime(_ps("lstart", pid), "%a %b %d %H:%M:%S %Y")
    return int(started_at.timestamp())


@pytest.fixture
def child() -> Iterator[subprocess.Popen[bytes]]:
    process = subprocess.Popen(["sleep", "60"])
    yield process
    process.kill()
    process.wait()


@macos_only
def test_macos_boot_time_matches_sysctl() -> None:
    output = subprocess.run(
        ["sysctl", "-n", "kern.boottime"], capture_output=True, check=True, text=True
    ).stdout
    match = re.search(r"sec = (\d+)", output)

    assert match is not None
    assert darwin_process.read_darwin_boot_seconds() == int(match.group(1))


@macos_only
def test_macos_live_process_matches_ps(child: subprocess.Popen[bytes]) -> None:
    record = darwin_process.read_darwin_process(child.pid)

    assert record == darwin_process.DarwinProcess(
        start_seconds=_ps_start_seconds(child.pid), is_zombie=False
    )
    assert processes.is_process_running(child.pid)


@macos_only
def test_macos_zombie_and_exited_process_match_ps(
    child: subprocess.Popen[bytes],
) -> None:
    child.kill()
    deadline = time.monotonic() + 5
    while not _ps("stat", child.pid).startswith("Z"):
        assert time.monotonic() < deadline, "the child never became a zombie"
        time.sleep(0.02)  # sase-test-wait: poll ps for the zombie state

    assert darwin_process.read_darwin_process(
        child.pid
    ) == darwin_process.DarwinProcess(
        start_seconds=_ps_start_seconds(child.pid), is_zombie=True
    )
    assert not processes.is_process_running(child.pid)

    child.wait()

    assert _ps("stat", child.pid) == ""
    with pytest.raises(ProcessLookupError):
        darwin_process.read_darwin_process(child.pid)
    assert process_identity.process_identity_token(child.pid) == ""


@macos_only
@pytest.mark.skipif(os.getuid() == 0, reason="root may read launchd's record")
def test_macos_root_owned_process_falls_back_to_ps() -> None:
    launchd = 1

    assert darwin_process.read_darwin_process(launchd) is None
    assert processes.is_process_running(launchd)
    boot_seconds = darwin_process.read_darwin_boot_seconds()
    assert (
        process_identity.process_identity_token(launchd)
        == f"darwin-{boot_seconds}:{_ps_start_seconds(launchd)}"
    )
