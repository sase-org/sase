"""A starting host stops the service procs that a dead host left running."""

from __future__ import annotations

import os
import signal
import socket
import subprocess
import sys
import threading
import time
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from sase.ace.hooks.processes import is_process_running
from sase.procs import (
    ACTIVE_PROC_STATUSES,
    COMMAND_PROC_KIND,
    Proc,
    ProcReserve,
    begin_proc_settlement,
    get_proc,
    read_procs,
    reserve_proc,
)
from sase.procs import _submission_reconcile
from sase.procs.runner import reconcile_running_procs
from sase.procs.service_meta import (
    SERVICE_HOST_ORIGIN,
    SERVICE_PROC_MODE_DAEMON,
    SERVICE_PROC_SOURCE_BUILTIN,
    ProcServiceBlock,
)
from sase.service import host_lifecycle, host_orphans
from sase.service.control import ServiceHostLock, utc_timestamp
from sase.service.host import _ServiceHost
from sase.service.host_lifecycle import run_host
from sase.service.host_orphans import stop_orphaned_service_procs
from sase.service.host_registry import ServiceHostRegistrationResult
from sase.service.paths import service_proc_dir
from sase.service.state import read_service_state
from tests.service.service_host_scenario_helpers import (
    _SLEEPER,
    _claim_row,
    _compose,
    _layer_spec,
    _preserved_host_globals,
    _reaped_pid,
    _reserve_oneshot_row,
    _stop_run_host_when_armed,
    _wait_for,
)

_OLD_HOST = 4_000_001
_OLDER_HOST = 4_000_002


@dataclass
class _Leftovers:
    """Real processes in their own sessions, with the rows of a dead host."""

    processes: list[subprocess.Popen[bytes]] = field(default_factory=list)

    def spawn(
        self, name: str, argv: tuple[str, ...] = _SLEEPER, *, marked: bool = True
    ) -> int:
        env = dict(os.environ)
        if marked:
            env["SASE_SERVICE_PROC"] = name
            env["SASE_SERVICE_PROC_DIR"] = str(service_proc_dir(name))
        process = subprocess.Popen(list(argv), env=env, start_new_session=True)
        self.processes.append(process)
        # The real ones belong to init, which reaps them at once.
        threading.Thread(target=process.wait, daemon=True).start()
        return process.pid

    def row(
        self,
        name: str,
        *,
        host_pid: int = _OLD_HOST,
        created_at: str | None = None,
    ) -> str:
        proc_id = f"{name}-{host_pid}"
        reserve_proc(
            ProcReserve(
                proc_id=proc_id,
                label=f"service:{name}",
                argv=["true"],
                cwd="/",
                created_at=created_at or utc_timestamp(),
                log_path=f"/nonexistent/{proc_id}.log",
                request_fingerprint=f"fp-{proc_id}",
                reserved_by=f"service-host:{host_pid}",
                kind=COMMAND_PROC_KIND,
                origin=SERVICE_HOST_ORIGIN,
                service=ProcServiceBlock(
                    name=name,
                    mode=SERVICE_PROC_MODE_DAEMON,
                    source=SERVICE_PROC_SOURCE_BUILTIN,
                ),
            )
        )
        return proc_id

    def claim(
        self, proc_id: str, pid: int, *, supervisor_id: str | None = None
    ) -> None:
        host_pid = proc_id.rsplit("-", 1)[1]
        _claim_row(
            proc_id,
            supervisor_id=supervisor_id or f"service-host:{host_pid}:{proc_id}",
            pid=pid,
            pgid=pid,
        )

    def leave(
        self,
        name: str,
        argv: tuple[str, ...] = _SLEEPER,
        *,
        host_pid: int = _OLD_HOST,
        marked: bool = True,
    ) -> tuple[str, int]:
        proc_id = self.row(name, host_pid=host_pid)
        pid = self.spawn(name, argv, marked=marked)
        self.claim(proc_id, pid)
        return proc_id, pid


@pytest.fixture
def leftovers(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Iterator[_Leftovers]:
    monkeypatch.setenv("SASE_HOME", str(tmp_path / "home"))
    monkeypatch.delenv("SASE_SERVICE_ENV", raising=False)
    made = _Leftovers()
    yield made
    for process in made.processes:
        if process.poll() is None:
            process.kill()
        process.wait(timeout=10)


@pytest.fixture
def signals(monkeypatch: pytest.MonkeyPatch) -> list[tuple[int, int]]:
    """Every signal the cleanup sends; signal 0 only asks a question."""
    sent: list[tuple[int, int]] = []
    real = os.killpg

    def killpg(pgid: int, sig: int) -> None:
        if sig:
            sent.append((pgid, int(sig)))
        real(pgid, sig)

    monkeypatch.setattr(os, "killpg", killpg)
    return sent


def _row(proc_id: str) -> Proc:
    row = get_proc(proc_id)
    assert row is not None
    return row


def _reason(proc_id: str) -> object:
    return (_row(proc_id).settlement_outcome or {}).get("termination_reason")


def test_a_proven_leftover_is_stopped_and_settled(
    leftovers: _Leftovers,
    signals: list[tuple[int, int]],
    capsys: pytest.CaptureFixture[str],
) -> None:
    proc_id, pid = leftovers.leave("gateway")

    stop_orphaned_service_procs()

    assert signals == [(pid, signal.SIGTERM)]
    assert not is_process_running(pid)
    message = f"stopped: left running by service host {_OLD_HOST}"
    assert (_row(proc_id).status, _row(proc_id).message) == ("killed", message)
    assert _reason(proc_id) == "stop"
    assert message in capsys.readouterr().err


def test_a_leftover_that_ignores_sigterm_is_killed(
    leftovers: _Leftovers,
    signals: list[tuple[int, int]],
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    monkeypatch.setattr(host_orphans, "_STOP_TIMEOUT_SECONDS", 0.3)
    flag = tmp_path / "ready"
    proc_id, pid = leftovers.leave("gateway", _stubborn(flag))
    assert _wait_for(flag.exists)

    stop_orphaned_service_procs()

    assert signals == [(pid, signal.SIGTERM), (pid, signal.SIGKILL)]
    assert _row(proc_id).status == "killed"


def test_a_process_that_changes_before_sigkill_is_not_killed(
    leftovers: _Leftovers,
    signals: list[tuple[int, int]],
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setattr(host_orphans, "_STOP_TIMEOUT_SECONDS", 0.2)
    monkeypatch.setattr(host_orphans, "_KILL_TIMEOUT_SECONDS", 0.2)
    flag = tmp_path / "ready"
    proc_id, pid = leftovers.leave("gateway", _stubborn(flag))
    assert _wait_for(flag.exists)
    real = host_orphans.process_identity_token
    # The token cannot be read any more once SIGTERM is out.
    monkeypatch.setattr(
        host_orphans,
        "process_identity_token",
        lambda asked: "" if signals else real(asked),
    )

    stop_orphaned_service_procs()

    assert signals == [(pid, signal.SIGTERM)]
    assert is_process_running(pid)
    assert _row(proc_id).status == "running"
    assert f"gateway (pid {pid}) is left alone" in capsys.readouterr().err


def test_a_leftover_that_is_gone_is_lost(
    leftovers: _Leftovers, signals: list[tuple[int, int]]
) -> None:
    proc_id = leftovers.row("gateway")
    leftovers.claim(proc_id, _reaped_pid())

    stop_orphaned_service_procs()

    assert signals == []
    assert _row(proc_id).status == "error"
    assert _reason(proc_id) == "supervisor-loss"
    assert str(_OLD_HOST) in (_row(proc_id).message or "")


def test_a_row_from_before_a_reboot_is_lost_without_a_signal(
    leftovers: _Leftovers,
    signals: list[tuple[int, int]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    proc_id, pid = leftovers.leave("gateway")
    monkeypatch.setattr(
        host_orphans,
        "current_boot_time_utc",
        lambda: datetime.now(UTC) + timedelta(seconds=5),
    )

    stop_orphaned_service_procs()

    assert signals == []
    assert is_process_running(pid)
    assert (_row(proc_id).status, _reason(proc_id)) == ("error", "reboot")


def test_a_same_second_leader_that_is_not_ours_is_left_running(
    leftovers: _Leftovers, signals: list[tuple[int, int]]
) -> None:
    proc_id, pid = leftovers.leave("gateway", marked=False)

    stop_orphaned_service_procs()

    assert signals == []
    assert is_process_running(pid)
    assert (_row(proc_id).status, _reason(proc_id)) == ("error", "supervisor-loss")


def test_a_pid_that_leads_no_session_is_someone_else(
    leftovers: _Leftovers, signals: list[tuple[int, int]]
) -> None:
    proc_id = leftovers.row("gateway")
    child = subprocess.Popen(list(_SLEEPER))
    leftovers.processes.append(child)
    leftovers.claim(proc_id, child.pid)

    stop_orphaned_service_procs()

    assert signals == []
    assert child.poll() is None
    assert _row(proc_id).status == "error"


@pytest.mark.parametrize(
    "doubt",
    ["no-token", "no-environment", "no-boot-time", "wrong-supervisor", "wrong-start"],
)
def test_a_leftover_that_cannot_be_proven_is_left_and_named(
    doubt: str,
    leftovers: _Leftovers,
    signals: list[tuple[int, int]],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    proc_id = leftovers.row("gateway")
    pid = leftovers.spawn("gateway")
    leftovers.claim(
        proc_id,
        pid,
        supervisor_id="someone-else" if doubt == "wrong-supervisor" else None,
    )
    stubs: dict[str, tuple[str, Callable[..., Any]]] = {
        "no-token": ("process_identity_token", lambda _pid: ""),
        "no-environment": ("process_environment_has", lambda _pid, _entries: None),
        "no-boot-time": ("current_boot_time_utc", lambda: None),
        # Our markers with another start time: the clock may have been set.
        "wrong-start": ("process_started_at_unix", lambda _token: time.time() + 60),
    }
    if doubt in stubs:
        monkeypatch.setattr(host_orphans, *stubs[doubt])

    stop_orphaned_service_procs()

    assert signals == []
    assert is_process_running(pid)
    assert _row(proc_id).status == "running"
    assert f"gateway (pid {pid}) is left alone" in capsys.readouterr().err


def test_an_unclaimed_reservation_is_left_alone(
    leftovers: _Leftovers, signals: list[tuple[int, int]]
) -> None:
    proc_id = leftovers.row("gateway")

    stop_orphaned_service_procs()

    assert signals == []
    assert _row(proc_id).status == "pending"


@pytest.mark.parametrize("alive", [True, False])
def test_a_settling_row_keeps_its_result_and_gets_no_signal(
    alive: bool, leftovers: _Leftovers, signals: list[tuple[int, int]]
) -> None:
    proc_id = leftovers.row("gateway")
    pid = leftovers.spawn("gateway") if alive else _reaped_pid()
    leftovers.claim(proc_id, pid)
    begin_proc_settlement(
        {
            "proc_id": proc_id,
            "supervisor_id": f"service-host:{_OLD_HOST}:{proc_id}",
            "settling_at": utc_timestamp(),
            "outcome": {
                "status": "success",
                "termination_reason": "success",
                "command_ended_at": utc_timestamp(),
                "exit_code": 0,
                "message": "frozen",
            },
        }
    )

    stop_orphaned_service_procs()

    assert signals == []
    row = _row(proc_id)
    assert (row.status, row.message) == ("settling" if alive else "success", "frozen")


def test_one_bad_row_does_not_hide_the_next(
    leftovers: _Leftovers,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    good, good_pid = leftovers.leave("good")
    bad, bad_pid = leftovers.leave("bad")
    # The newest row comes first.
    assert [row.proc_id for row in read_procs()][0] in {good, bad}
    real = host_orphans._match_process

    def match(row: Proc, *rest: Any) -> Any:
        if row.proc_id == bad:
            raise OSError("no such luck")
        return real(row, *rest)

    monkeypatch.setattr(host_orphans, "_match_process", match)

    stop_orphaned_service_procs()

    assert _row(good).status == "killed" and not is_process_running(good_pid)
    assert _row(bad).status == "running" and is_process_running(bad_pid)
    assert f"{bad}: no such luck" in capsys.readouterr().err


def test_an_unreadable_store_does_not_stop_the_host(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def broken(**_kwargs: object) -> list[Proc]:
        raise RuntimeError("store is down")

    monkeypatch.setattr(host_orphans, "read_procs", broken)
    stop_orphaned_service_procs()
    assert "store is down" in capsys.readouterr().err


def test_oneshots_and_rows_of_this_host_are_left_alone(
    leftovers: _Leftovers, signals: list[tuple[int, int]], tmp_path: Path
) -> None:
    own, own_pid = leftovers.leave("gateway", host_pid=os.getpid())
    oneshot = _reserve_oneshot_row("oneshot", tmp_path)
    oneshot_pid = leftovers.spawn("oneshot")
    _claim_row(oneshot, supervisor_id="x:1", pid=oneshot_pid, pgid=oneshot_pid)

    stop_orphaned_service_procs()

    assert signals == []
    assert is_process_running(own_pid) and is_process_running(oneshot_pid)
    assert _row(own).status == _row(oneshot).status == "running"


def test_outside_reconciliation_settles_without_a_signal(
    leftovers: _Leftovers,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    proc_id = leftovers.row("gateway")
    leftovers.claim(proc_id, _reaped_pid())
    signalled: list[int] = []
    monkeypatch.setattr(
        _submission_reconcile, "_signal_leftover_group", signalled.append
    )

    assert [row.proc_id for row in reconcile_running_procs()] == [proc_id]

    assert signalled == []
    assert _row(proc_id).status == "error"


def _stubborn(flag: Path) -> tuple[str, ...]:
    return (
        sys.executable,
        "-c",
        "import pathlib, signal, sys, time; "
        "signal.signal(signal.SIGTERM, signal.SIG_IGN); "
        "pathlib.Path(sys.argv[1]).touch(); time.sleep(30)",
        str(flag),
    )


def _port_holder(port: int, flag: Path) -> tuple[str, ...]:
    """A gateway: it exits with code 1 when its port is taken."""
    return (
        sys.executable,
        "-c",
        "import pathlib, socket, sys, time\n"
        "listener = socket.socket()\n"
        "try:\n"
        "    listener.bind(('127.0.0.1', int(sys.argv[1])))\n"
        "except OSError:\n"
        "    sys.exit(1)\n"
        "listener.listen()\n"
        "pathlib.Path(sys.argv[2]).touch()\n"
        "time.sleep(30)\n",
        str(port),
        str(flag),
    )


def _free_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return int(probe.getsockname()[1])


def test_a_new_host_replaces_the_procs_of_two_dead_hosts(
    leftovers: _Leftovers, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    port = _free_port()
    old_ready, new_ready = tmp_path / "old", tmp_path / "new"
    _, old_gateway = leftovers.leave(
        "web", _port_holder(port, old_ready), host_pid=_OLDER_HOST
    )
    _, old_receiver = leftovers.leave("receiver", host_pid=_OLD_HOST)
    assert _wait_for(old_ready.exists)
    composition = _compose(
        {
            "web": _layer_spec(_port_holder(port, new_ready)),
            "receiver": _layer_spec(_SLEEPER),
        }
    )
    monkeypatch.setattr(
        "sase.service.host_state.load_service_config", lambda: composition
    )
    host = _ServiceHost()
    cleanups: list[bool] = []

    def cleanup() -> None:
        # Under the lock, after the heartbeat, and before any launch.
        assert ServiceHostLock.acquire(blocking=False) is None
        record = read_service_state().state.host
        assert record is not None and record.pid == os.getpid()
        assert not host._children
        stop_orphaned_service_procs()
        cleanups.append(is_process_running(old_gateway))

    monkeypatch.setattr(host_lifecycle, "stop_orphaned_service_procs", cleanup)
    errors: list[AssertionError] = []
    seen: dict[str, Any] = {}

    def ready() -> bool:
        # The child can bind before the host registers it. _launch records
        # the restart count last, after adding the child to the host.
        return new_ready.exists() and {"web", "receiver"} <= host._restart_counts.keys()

    def look() -> None:
        seen["restarts"] = dict(host._restart_counts)
        seen["pending"] = dict(host._pending)
        seen["alive"] = {
            name: child.process.poll() is None for name, child in host._children.items()
        }
        seen["old"] = [is_process_running(pid) for pid in (old_gateway, old_receiver)]

    with _preserved_host_globals():
        driver = threading.Thread(
            target=_stop_run_host_when_armed,
            args=(host, errors, ready),
            kwargs={
                "pre_host_term": signal.getsignal(signal.SIGTERM),
                "after_ready": look,
                "timeout": 20.0,
            },
            daemon=True,
        )
        driver.start()
        assert run_host(host, 0.05) == 0
        driver.join(timeout=15)

    assert not errors, str(errors)
    assert cleanups == [False]
    assert seen["old"] == [False, False]
    assert seen["alive"] == {"web": True, "receiver": True}
    assert seen["restarts"] == {"web": 0, "receiver": 0}
    assert seen["pending"] == {}
    assert read_procs(status=ACTIVE_PROC_STATUSES) == []


def test_a_shutdown_during_the_cleanup_starts_nothing(
    leftovers: _Leftovers, monkeypatch: pytest.MonkeyPatch
) -> None:
    composition = _compose({"web": _layer_spec(_SLEEPER)})
    monkeypatch.setattr(
        "sase.service.host_state.load_service_config", lambda: composition
    )
    monkeypatch.setattr(
        host_lifecycle,
        "stop_orphaned_service_procs",
        lambda: os.kill(os.getpid(), signal.SIGTERM),
    )
    with _preserved_host_globals():
        assert run_host(_ServiceHost(), 0.05) == 0
    assert read_procs() == []


@pytest.mark.parametrize("refusal", ["lock", "registry"])
def test_a_refused_host_cleans_up_nothing(
    refusal: str, leftovers: _Leftovers, monkeypatch: pytest.MonkeyPatch
) -> None:
    _, pid = leftovers.leave("gateway")
    if refusal == "lock":
        monkeypatch.setattr(host_lifecycle, "_acquire_startup_lock", lambda: None)
    else:
        monkeypatch.setattr(
            host_lifecycle,
            "_register_account_host",
            lambda: ServiceHostRegistrationResult(
                registration=None, refused=True, message="another host runs"
            ),
        )
    with _preserved_host_globals():
        assert run_host(_ServiceHost(), 0.05) == 1
    assert is_process_running(pid)
