"""Swap-aware coordinator: pause, re-exec, skew flag, reaping, staleness."""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from sase.agent import launch_admission_coordinator as coord
from sase.agent.launch_admission import (
    coordinator_code_stale,
    run_coordinator_in_bundle,
)
from sase.agent.launch_admission_engine import _reap_spawned_runner_pids
from sase.agent.launch_admission_store import (
    COORDINATOR_LOG_FILENAME,
    STARTED_FILENAME,
    admission_dir,
)
from sase.agent import launch_code_skew as skew_mod
from sase.agent.launch_code_skew import code_skew_flag, note_code_skew
from sase.core.code_swap_epoch import current_swap_generation
from tests._launch_admission_helpers import agent_unit, plan


def _clear_skew() -> None:
    skew_mod._skew = False


@pytest.fixture(autouse=True)
def _clean_skew(tmp_path, monkeypatch):
    del tmp_path
    _clear_skew()
    monkeypatch.delenv(coord.REEXEC_ENV, raising=False)
    yield
    _clear_skew()
    monkeypatch.delenv(coord.REEXEC_ENV, raising=False)


@pytest.fixture
def _sase_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    pytest.importorskip("sase_core_rs")
    home = tmp_path / ".sase"
    monkeypatch.setenv("SASE_HOME", str(home))
    return home


def _read_log_lines(root: Path) -> list[dict]:
    path = root / COORDINATOR_LOG_FILENAME
    if not path.is_file():
        return []
    return [json.loads(line) for line in path.read_text().splitlines() if line.strip()]


def _write_request(response_dir: Path, data: dict) -> None:
    from sase.notification_gates.paths import REQUEST_FILENAME

    (response_dir / REQUEST_FILENAME).write_text(
        json.dumps({"kind": "launch", "payload": data}), encoding="utf-8"
    )


def test_started_carries_generation_and_log_lifecycle(
    _sase_home: Path, tmp_path: Path
) -> None:
    from sase.core.agent_launch_wire import agent_launch_wire_to_json_dict

    from sase.agent.launch_admission import dispatch_typed_launch_request

    response_dir = tmp_path / "bundle"
    response_dir.mkdir()
    launch_plan = plan(agent_unit("unit-1"))
    data = {
        "request_id": "req",
        "typed_plan": agent_launch_wire_to_json_dict(launch_plan),
        "dispatch": {"cwd": str(tmp_path), "prompt": "Do work"},
    }

    def _ok(unit, fingerprint):
        from tests._launch_admission_helpers import agent_result

        result = agent_result(tmp_path)
        return True, "done-agent", None, [result]

    first = dispatch_typed_launch_request(
        response_dir, data, spawn_coordinator=False, agent_dispatcher=_ok
    )
    assert first.admission_complete
    _write_request(response_dir, data)
    progress = run_coordinator_in_bundle(response_dir)
    assert progress.complete
    root = admission_dir(response_dir)
    started = json.loads((root / STARTED_FILENAME).read_text())
    assert isinstance(started["swap_generation"], int)
    assert started["swap_generation"] == current_swap_generation()
    events = [entry["event"] for entry in _read_log_lines(root)]
    assert "boot" in events
    assert "exit" in events


def test_pause_logs_paused_not_exit(_sase_home: Path, tmp_path: Path) -> None:
    from sase.core.agent_launch_wire import agent_launch_wire_to_json_dict

    response_dir = tmp_path / "bundle"
    response_dir.mkdir()
    launch_plan = plan(agent_unit("unit-1"))
    data = {
        "request_id": "req",
        "typed_plan": agent_launch_wire_to_json_dict(launch_plan),
        "dispatch": {"cwd": str(tmp_path), "prompt": "Do work"},
    }
    _write_request(response_dir, data)
    progress = run_coordinator_in_bundle(response_dir, pause_requested=lambda: True)
    assert progress.paused
    root = admission_dir(response_dir)
    events = [entry["event"] for entry in _read_log_lines(root)]
    assert "boot" in events
    assert "paused" in events
    assert "exit" not in events


def test_newer_schema_sets_skew_flag_busy_does_not(tmp_path: Path) -> None:
    del tmp_path
    from sase.agent.launch_producer_settlement import named_agent_settlement
    from sase.core.index_lookup_errors import IndexLookupUnavailable

    import sase.agent.names as names_mod

    def _raise_newer(name: str, **kwargs):
        raise IndexLookupUnavailable(
            "newer", availability="newer_schema", source="test", diagnostic=None
        )

    def _raise_busy(name: str, **kwargs):
        raise IndexLookupUnavailable(
            "busy", availability="busy", source="test", diagnostic=None
        )

    orig = names_mod.find_named_agent
    try:
        names_mod.find_named_agent = _raise_newer  # type: ignore[assignment]
        assert named_agent_settlement("builder") is None
        assert code_skew_flag() is True
    finally:
        names_mod.find_named_agent = orig  # type: ignore[assignment]
    _clear_skew()
    try:
        names_mod.find_named_agent = _raise_busy  # type: ignore[assignment]
        assert named_agent_settlement("builder") is None
        assert code_skew_flag() is False
    finally:
        names_mod.find_named_agent = orig  # type: ignore[assignment]


def test_swap_guard_pause_leads_to_execv(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    response_dir = tmp_path / "bundle"
    response_dir.mkdir()
    calls: dict[str, object] = {}

    class _Progress:
        paused = True
        complete = False

    def _fake_run(response_dir_arg, *, cancelled=None, pause_requested=None):
        del response_dir_arg, cancelled
        assert pause_requested is not None
        # skew flag is clear here; force guard true by patching guard itself
        return _Progress()

    monkeypatch.setattr(coord, "run_coordinator_in_bundle", _fake_run)

    import sase.core.code_swap_epoch as epoch

    monkeypatch.setattr(epoch, "long_lived_swap_guard", lambda: lambda: True)
    monkeypatch.setattr(
        epoch, "wait_for_code_swap_writer", lambda *, timeout_seconds: True
    )

    def _fake_execv(path: str, argv: list[str]) -> None:
        calls["argv"] = argv

    monkeypatch.setattr(coord, "_execv", _fake_execv)
    # run_coordinator_in_bundle is faked, so no bundle files needed
    rc = coord.main([str(response_dir)])
    assert rc == 0
    argv = calls["argv"]
    assert isinstance(argv, list)
    assert argv[1:] == [
        "-m",
        "sase.agent.launch_admission_coordinator",
        str(response_dir),
    ]


def test_bounded_skew_reexec_exits_nonzero_without_cancelling(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    response_dir = tmp_path / "bundle"
    response_dir.mkdir()
    root = admission_dir(response_dir)
    root.mkdir(parents=True, exist_ok=True)

    class _Progress:
        paused = True
        complete = False

    monkeypatch.setattr(coord, "run_coordinator_in_bundle", lambda *a, **k: _Progress())
    import sase.core.code_swap_epoch as epoch

    monkeypatch.setattr(epoch, "long_lived_swap_guard", lambda: lambda: False)
    monkeypatch.setattr(
        epoch, "wait_for_code_swap_writer", lambda *, timeout_seconds: True
    )
    notified: list[bool] = []
    monkeypatch.setattr(
        "sase.notifications.senders.notify_workflow_complete",
        lambda **kwargs: notified.append(True),
    )
    monkeypatch.setenv(coord.REEXEC_ENV, "2")
    note_code_skew()

    def _boom(path: str, argv: list[str]) -> None:
        raise AssertionError("must not exec on giveup")

    monkeypatch.setattr(coord, "_execv", _boom)
    rc = coord.main([str(response_dir)])
    assert rc == 1
    assert notified == [True]
    # No cancellation marker written by the giveup path.
    assert not (root / "cancel.json").exists()
    assert os.environ.get(coord.REEXEC_ENV) is None


def test_reaping_touches_only_spawned_pids(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[int] = []

    def _fake_waitpid(pid: int, options: int) -> tuple[int, int]:
        seen.append(pid)
        if pid == 999:
            raise ChildProcessError()
        return (0, 0)

    monkeypatch.setattr(os, "waitpid", _fake_waitpid)
    _reap_spawned_runner_pids([123, 0, -5, 999])
    assert seen == [123, 999]


def test_stale_helper_flags_missing_generation(tmp_path: Path) -> None:
    response_dir = tmp_path / "bundle"
    root = admission_dir(response_dir)
    root.mkdir(parents=True, exist_ok=True)
    (root / STARTED_FILENAME).write_text(
        json.dumps({"pid": os.getpid(), "request_id": "req"}), encoding="utf-8"
    )
    # Live PID without identity keeps pid-only liveness.
    assert coordinator_code_stale(response_dir) is True


def test_stale_helper_ignores_dead_coordinator(tmp_path: Path) -> None:
    response_dir = tmp_path / "bundle"
    root = admission_dir(response_dir)
    root.mkdir(parents=True, exist_ok=True)
    (root / STARTED_FILENAME).write_text(
        json.dumps({"pid": 999999, "request_id": "req"}), encoding="utf-8"
    )
    assert coordinator_code_stale(response_dir) is False
