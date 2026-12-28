"""Supervision goes on whatever the proc store says about a child's row."""

from __future__ import annotations

import sys
import time
from collections.abc import Callable
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from sase.procs import get_proc, read_procs
from sase.procs.runner import reconcile_running_procs
from sase.procs.store import begin_proc_settlement as real_begin
from sase.service import host_exits, host_spawn
from sase.service.host import _ServiceHost
from sase.service.state import read_service_state, request_service_proc
from tests.service.service_host_scenario_helpers import (
    _FAIL_FAST,
    _SLEEPER,
    _child_exited,
    _compose,
    _layer_spec,
    _service_host,
    _wait_for,
)

_MISSING = ("no-such-sase-test-binary-xyz",)


@pytest.fixture(autouse=True)
def home(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    monkeypatch.setenv("SASE_HOME", str(tmp_path / "home"))
    return tmp_path / "home"


def _broken(*_args: object, **_kwargs: object) -> Any:
    raise RuntimeError("store is down")


@pytest.fixture
def popens(monkeypatch: pytest.MonkeyPatch) -> list[Any]:
    """Every process the host starts, kept so that tests can check its end."""
    started: list[Any] = []
    real = host_spawn.subprocess.Popen

    def popen(*args: Any, **kwargs: Any) -> Any:
        process = real(*args, **kwargs)
        started.append(process)
        return process

    monkeypatch.setattr(host_spawn.subprocess, "Popen", popen)
    return started


def _host_error() -> str | None:
    record = read_service_state().state.host
    assert record is not None
    return record.error


def test_a_row_settled_by_another_process_does_not_stop_supervision(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    composition = _compose({"web": _layer_spec(_FAIL_FAST)})
    with _service_host(monkeypatch, lambda: composition) as host:
        host._reconcile_once()
        assert _wait_for(lambda: _child_exited(host, "web"))
        proc_id = host._children["web"].proc_id
        assert [proc.proc_id for proc in reconcile_running_procs()] == [proc_id]

        host._reconcile_once()

        assert "web" not in host._children
        assert host._pending["web"].last_exit is not None
        assert host._pending["web"].last_exit.exit_code == 1
        assert _host_error() is None
        assert "could not settle" not in capsys.readouterr().err
        settled = get_proc(proc_id)
        assert settled is not None
        assert settled.message == "supervisor exited without reporting"

        request_service_proc("web", "restart", actor="pytest")
        host._reconcile_once()
        assert read_service_state().state.requests["web"].completed


def test_a_result_frozen_by_another_process_is_kept(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    composition = _compose({"web": _layer_spec(_FAIL_FAST)})
    with _service_host(monkeypatch, lambda: composition) as host:
        host._reconcile_once()
        assert _wait_for(lambda: _child_exited(host, "web"))
        child = host._children["web"]
        real_begin(
            {
                "proc_id": child.proc_id,
                "supervisor_id": child.supervisor_id,
                "settling_at": "2026-12-28T12:00:00Z",
                "outcome": {
                    "status": "error",
                    "termination_reason": "supervisor-loss",
                    "command_ended_at": "2026-12-28T12:00:00Z",
                    "message": "seen by someone else",
                },
            }
        )

        host._reconcile_once()

        assert "web" in host._pending
        row = get_proc(child.proc_id)
        assert row is not None and row.message == "seen by someone else"


@pytest.mark.parametrize("read_works", [True, False])
def test_a_store_that_cannot_settle_does_not_stop_supervision(
    read_works: bool,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    composition = _compose({"web": _layer_spec(_FAIL_FAST)})
    with _service_host(monkeypatch, lambda: composition) as host:
        host._reconcile_once()
        assert _wait_for(lambda: _child_exited(host, "web"))
        monkeypatch.setattr(host_exits, "begin_proc_settlement", _broken)
        if not read_works:
            monkeypatch.setattr(host_exits, "get_proc", _broken)

        host._reconcile_once()

        assert "web" not in host._children
        assert "web" in host._pending
        assert _host_error() is None
        lines = [
            line
            for line in capsys.readouterr().err.splitlines()
            if "could not settle" in line
        ]
        assert len(lines) == 1


def _row_lost(*_args: object, **_kwargs: object) -> Any:
    class _Outcome:
        proc = None
        matched = False

    return _Outcome()


@pytest.mark.parametrize("claim", [_broken, _row_lost])
def test_a_child_that_cannot_be_claimed_is_reaped(
    claim: Callable[..., Any],
    monkeypatch: pytest.MonkeyPatch,
    popens: list[Any],
) -> None:
    composition = _compose({"bad": _layer_spec(_SLEEPER)})
    monkeypatch.setattr(host_spawn, "claim_proc_supervisor", claim)
    with _service_host(monkeypatch, lambda: composition) as host:
        host._reconcile_once()

        assert [process.returncode for process in popens] == [-9]
        assert popens[0].stdout.closed
        assert not host._children and not host._unreaped
        assert host._pending["bad"].decision.history.consecutive_failures == 1
        assert _host_error() is None


def test_claim_failures_leave_other_entries_and_backoff_alone(
    monkeypatch: pytest.MonkeyPatch, popens: list[Any]
) -> None:
    composition = _compose(
        {"bad": _layer_spec(_SLEEPER), "good": _layer_spec(_SLEEPER)}
    )
    real_claim = host_spawn.claim_proc_supervisor

    def claim(request: Any) -> Any:
        row = get_proc(request.proc_id)
        if row is not None and row.label == "service:bad":
            raise RuntimeError("store is down")
        return real_claim(request)

    monkeypatch.setattr(host_spawn, "claim_proc_supervisor", claim)
    with _service_host(monkeypatch, lambda: composition) as host:
        request_service_proc("bad", "restart", actor="pytest")
        host._reconcile_once()

        # The request made the only attempt of this tick.
        assert len(popens) == 2
        assert list(host._children) == ["good"]
        assert host._pending["bad"].restart_at > time.time()
        request = read_service_state().state.requests["bad"]
        assert request.completed
        assert (request.outcome, request.error) == ("failed", "store is down")


@pytest.mark.parametrize("broken", ["setup", "reserve"])
def test_a_launch_that_fails_early_starts_nothing(
    broken: str, monkeypatch: pytest.MonkeyPatch, popens: list[Any]
) -> None:
    composition = _compose(
        {"bad": _layer_spec(_SLEEPER), "good": _layer_spec(_SLEEPER)}
    )
    name = "_entry_env" if broken == "setup" else "reserve_proc"
    real = getattr(host_spawn, name)

    def fail_for_bad(first: Any, *rest: Any) -> Any:
        if "bad" in (getattr(first, "name", ""), getattr(first, "label", "")[8:]):
            raise RuntimeError("no such luck")
        return real(first, *rest)

    monkeypatch.setattr(host_spawn, name, fail_for_bad)
    with _service_host(monkeypatch, lambda: composition) as host:
        host._reconcile_once()

        assert len(popens) == 1
        assert list(host._children) == ["good"]
        assert host._last_exits["bad"].spawn_error == "no such luck"
        assert "bad" in host._pending


def test_a_failed_popen_is_recorded_once_when_the_store_is_down(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    composition = _compose({"bad": _layer_spec(_MISSING)})
    monkeypatch.setattr(host_spawn, "claim_proc_supervisor", _broken)
    monkeypatch.setattr(host_exits, "begin_proc_settlement", _broken)
    with _service_host(monkeypatch, lambda: composition) as host:
        recorded: list[str] = []
        record = host._record_spawn_failure

        def counting(entry: Any, error: str) -> None:
            recorded.append(entry.name)
            record(entry, error)

        monkeypatch.setattr(host, "_record_spawn_failure", counting)
        host._reconcile_once()
        assert recorded == ["bad"]
        assert "bad" in host._pending


def test_a_child_without_an_output_thread_is_reaped(
    monkeypatch: pytest.MonkeyPatch, popens: list[Any]
) -> None:
    composition = _compose({"bad": _layer_spec(_SLEEPER)})

    class _NoThread:
        def __init__(self, **_kwargs: object) -> None:
            pass

        def start(self) -> None:
            raise RuntimeError("can't start new thread")

    with _service_host(monkeypatch, lambda: composition) as host:
        with monkeypatch.context() as patch:
            patch.setattr(host_spawn, "threading", SimpleNamespace(Thread=_NoThread))
            host._reconcile_once()

        assert popens[0].returncode == -9 and popens[0].stdout.closed
        assert "bad" in host._pending
        (row,) = read_procs()
        assert (row.status, row.message) == ("error", "can't start new thread")


def test_a_child_that_will_not_die_gets_no_second_copy(
    monkeypatch: pytest.MonkeyPatch, popens: list[Any]
) -> None:
    composition = _compose({"stuck": _layer_spec(_SLEEPER)})
    real_claim = host_spawn.claim_proc_supervisor
    monkeypatch.setattr(host_spawn, "_STOP_KILL_TIMEOUT_SECONDS", 0.05)
    with _service_host(monkeypatch, lambda: composition) as host:
        with monkeypatch.context() as patch:
            patch.setattr(host_spawn, "claim_proc_supervisor", _broken)
            patch.setattr(host_spawn, "_signal_child", lambda *_args: None)
            host._reconcile_once()
        assert host_spawn.claim_proc_supervisor is real_claim
        proc_id = host._unreaped["stuck"].proc_id

        request_service_proc("stuck", "start", actor="pytest")
        host._reconcile_once()
        assert len(popens) == 1
        request = read_service_state().state.requests["stuck"]
        assert request.outcome == "failed"
        assert "has not exited yet" in (request.error or "")

        popens[0].kill()
        popens[0].wait(timeout=10)
        host._reconcile_once()
        assert not host._unreaped
        row = get_proc(proc_id)
        assert row is not None and row.message == "store is down"

        request_service_proc("stuck", "start", actor="pytest")
        host._reconcile_once()
        assert "stuck" in host._children


def _stubborn(flag: Path) -> tuple[str, ...]:
    """A child that ignores SIGTERM and says when it does."""
    return (
        sys.executable,
        "-c",
        "import pathlib, signal, sys, time; "
        "signal.signal(signal.SIGTERM, signal.SIG_IGN); "
        "pathlib.Path(sys.argv[1]).touch(); time.sleep(30)",
        str(flag),
    )


def test_every_child_is_asked_to_stop_before_any_wait(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    flag = tmp_path / "ignores-sigterm"
    composition = _compose(
        {
            # The longer timeout comes first and must not delay the shorter one.
            "a_slow": _layer_spec(_stubborn(flag), stop_timeout=1.5),
            "b_stubborn": _layer_spec(
                _stubborn(tmp_path / "also-ignores"), stop_timeout=0.3
            ),
            "c_quick": _layer_spec(_SLEEPER, stop_timeout=10),
            "d_gone": _layer_spec(_FAIL_FAST),
        }
    )
    monkeypatch.setattr(
        "sase.service.host_state.load_service_config", lambda: composition
    )
    host = _ServiceHost()
    host._reconcile_once()
    children = dict(host._children)
    try:
        assert _wait_for(flag.exists)
        assert _wait_for((tmp_path / "also-ignores").exists)
        assert _wait_for(lambda: children["d_gone"].process.poll() is not None)

        events: list[tuple[str, int, float]] = []
        names = {child.process.pid: name for name, child in children.items()}
        real_killpg = host_spawn.os.killpg

        def killpg(pgid: int, sig: int) -> None:
            events.append((names[pgid], int(sig), time.monotonic()))
            real_killpg(pgid, sig)

        monkeypatch.setattr(host_spawn.os, "killpg", killpg)
        waits: list[int] = []
        real_wait = host._wait_for_stops

        def wait(stops: Any) -> None:
            waits.append(len(events))
            real_wait(stops)

        monkeypatch.setattr(host, "_wait_for_stops", wait)
        host._stop_all_children()
    finally:
        for child in children.values():
            if child.process.poll() is None:
                child.process.kill()
                child.process.wait(timeout=10)

    # One signal for each live child, and none for the one already reaped.
    assert [event[:2] for event in events[:3]] == [
        ("a_slow", 15),
        ("b_stubborn", 15),
        ("c_quick", 15),
    ]
    assert waits == [3]
    assert [event[:2] for event in events[3:]] == [("b_stubborn", 9), ("a_slow", 9)]
    asked = events[0][2]
    assert 0.3 <= events[3][2] - asked < 1.4
    assert events[4][2] - asked >= 1.5
    assert not host._children
    messages = {
        name: getattr(get_proc(child.proc_id), "status", None)
        for name, child in children.items()
    }
    assert messages == dict.fromkeys(children, "killed")


def test_a_child_that_cannot_be_signalled_does_not_shield_the_next(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    composition = _compose({"a": _layer_spec(_SLEEPER), "b": _layer_spec(_SLEEPER)})
    monkeypatch.setattr(
        "sase.service.host_state.load_service_config", lambda: composition
    )
    host = _ServiceHost()
    host._reconcile_once()
    children = dict(host._children)
    calls: list[str] = []

    def signal_number(name: str) -> int:
        calls.append(name)
        if len(calls) == 1:
            raise ValueError("bad signal")
        return 15

    monkeypatch.setattr(host_spawn, "_signal_number", signal_number)
    host._stop_all_children()

    assert [child.process.returncode for child in children.values()] == [-9, -15]
    assert "stop error for 'a': bad signal" in capsys.readouterr().err
