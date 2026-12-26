"""Detached launch-admission coordinator spawn and liveness."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from sase.agent.launch_admission_coordinator import start_detached_coordinator
from sase.agent.launch_admission_store import (
    STARTED_FILENAME,
    admission_dir,
    live_coordinator_pid,
)
from sase.core.process_identity import process_identity_token


def _write_started(
    response_dir: Path,
    *,
    pid: int,
    request_id: str = "req",
    plan_digest: str = "digest",
    identity: object | None = None,
) -> Path:
    root = admission_dir(response_dir)
    root.mkdir(parents=True, exist_ok=True)
    payload: dict[str, object] = {
        "pid": pid,
        "request_id": request_id,
        "plan_digest": plan_digest,
    }
    if identity is not None:
        payload["process_identity"] = identity
    path = root / STARTED_FILENAME
    path.write_text(json.dumps(payload), encoding="utf-8")
    return path


def _dead_pid() -> int:
    child = subprocess.Popen(
        [sys.executable, "-c", "import time; time.sleep(30)"],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    child.kill()
    child.wait(timeout=2)
    return int(child.pid)


def test_live_marker_prevents_second_spawn(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    response_dir = tmp_path / "bundle"
    _write_started(response_dir, pid=os.getpid())

    def boom(*_args: object, **_kwargs: object) -> None:
        raise AssertionError("live coordinator should not respawn")

    monkeypatch.setattr(
        "sase.agent.launch_admission_coordinator.subprocess.Popen", boom
    )
    assert start_detached_coordinator(response_dir) == os.getpid()


def test_stale_started_json_spawns_and_ignores_old_ack(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    response_dir = tmp_path / "bundle"
    started = _write_started(response_dir, pid=_dead_pid())
    stale = started.read_bytes()
    spawned = {"called": False}
    child_env: dict[str, str] = {}
    # A recovery proc's guard is for its own command, never for its agents.
    monkeypatch.setenv("SASE_RECOVERY_CLOSE_TOKEN", "demo-1.4:evt-9")
    monkeypatch.setenv("SASE_RECOVERY_PROJECT", "demo")

    class _Child:
        pid = 424242

        def poll(self) -> None:
            return None

        def terminate(self) -> None:
            return None

        def kill(self) -> None:
            return None

        def wait(self, timeout: float | None = None) -> int:
            del timeout
            return 0

    def fake_popen(*_args: object, env: dict[str, str], **_kwargs: object) -> _Child:
        spawned["called"] = True
        child_env.update(env)
        started.write_text(
            json.dumps(
                {
                    "pid": 424242,
                    "request_id": "req",
                    "plan_digest": "digest",
                    "started_at_unix": 1.0,
                }
            ),
            encoding="utf-8",
        )
        return _Child()

    monkeypatch.setattr(
        "sase.agent.launch_admission_coordinator.subprocess.Popen", fake_popen
    )
    assert start_detached_coordinator(response_dir) == 424242
    assert spawned["called"] is True
    assert started.read_bytes() != stale
    assert child_env
    assert not [name for name in child_env if name.startswith("SASE_RECOVERY_")]


def test_identity_mismatch_reads_as_dead(tmp_path: Path) -> None:
    response_dir = tmp_path / "bundle"
    _write_started(
        response_dir,
        pid=os.getpid(),
        identity="dead-boot:1",
    )
    assert live_coordinator_pid(response_dir) is None


def test_missing_identity_keeps_pid_only_liveness(tmp_path: Path) -> None:
    response_dir = tmp_path / "bundle"
    _write_started(response_dir, pid=os.getpid())
    assert live_coordinator_pid(response_dir) == os.getpid()


def test_matching_identity_is_live(tmp_path: Path) -> None:
    response_dir = tmp_path / "bundle"
    pid = os.getpid()
    _write_started(
        response_dir,
        pid=pid,
        identity=process_identity_token(pid),
    )
    assert live_coordinator_pid(response_dir) == pid


def test_request_id_mismatch_is_dead(tmp_path: Path) -> None:
    response_dir = tmp_path / "bundle"
    _write_started(response_dir, pid=os.getpid(), request_id="other")
    assert live_coordinator_pid(response_dir, request_id="req") is None
