from __future__ import annotations

import os
import shutil
from pathlib import Path

import pytest

from sase.agent.staged_handoff import (
    STAGED_HANDOFF_FILENAME,
    STAGED_HANDOFF_RECEIPT_FILENAME,
)
from sase.axe import run_agent_runner_scratch as scratch
from sase.core.dismissed_agent_completion import GATE_OUTCOME, MONITOR_OUTCOME
from sase.env_contracts import SASE_LAUNCH_SCRATCH_KEY_ENV
from tests._held_handoff_helpers import (
    OTHER_STAGED_ID,
    STAGED_ID,
    held_origin,
    write_receipt,
)


def _write_payload(path: Path) -> None:
    path.mkdir(parents=True, exist_ok=True)
    (path / "payload.txt").write_text("scratch", encoding="utf-8")


def _prepare_launch_scratch(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    *,
    scratch_key: str = "proj-ws7-260914_120000",
) -> tuple[Path, Path, Path]:
    managed_root = tmp_path / "managed"
    cargo = managed_root / "cargo-targets" / scratch_key
    tmpdir = managed_root / "agent-tmp" / scratch_key
    _write_payload(cargo)
    _write_payload(tmpdir)
    monkeypatch.setattr(scratch, "managed_tmpdir_root", lambda: managed_root)
    monkeypatch.setenv(SASE_LAUNCH_SCRATCH_KEY_ENV, scratch_key)
    monkeypatch.setenv("CARGO_TARGET_DIR", str(cargo))
    monkeypatch.setenv("CARGO_BUILD_BUILD_DIR", str(cargo / "build"))
    monkeypatch.setenv("TMPDIR", str(tmpdir))
    monkeypatch.setenv("TMP", str(tmpdir))
    monkeypatch.setenv("TEMP", str(tmpdir))
    proc_root = tmp_path / "proc"
    proc_root.mkdir()
    return proc_root, cargo, tmpdir


def _fake_process(
    proc_root: Path,
    *,
    pid: int | None = None,
    environ: dict[str, str] | None = None,
    cwd: Path | None = None,
) -> None:
    pid = os.getpid() + 1_000_000 if pid is None else pid
    pid_dir = proc_root / str(pid)
    pid_dir.mkdir()
    if environ is not None:
        payload = b"\0".join(
            f"{key}={value}".encode() for key, value in environ.items()
        )
        (pid_dir / "environ").write_bytes(payload + b"\0")
    if cwd is not None:
        cwd.mkdir(parents=True, exist_ok=True)
        (pid_dir / "cwd").symlink_to(cwd, target_is_directory=True)


def _write_proc_btime(proc_root: Path, btime: int) -> None:
    (proc_root / "stat").write_text(
        f"cpu  0 0 0 0 0 0 0 0 0 0\nbtime {btime}\n", encoding="utf-8"
    )


def _write_pid_stat(pid_dir: Path, starttime_ticks: int) -> None:
    fields = ["R", "1", *["0"] * 17, str(starttime_ticks)]
    (pid_dir / "stat").write_text(
        f"1 (fake-proc) {' '.join(fields)}\n", encoding="utf-8"
    )


def _fake_unreadable_process(
    proc_root: Path,
    *,
    pid: int,
    starttime_ticks: int,
) -> None:
    pid_dir = proc_root / str(pid)
    pid_dir.mkdir()
    (pid_dir / "environ").mkdir()
    _write_pid_stat(pid_dir, starttime_ticks)


def test_cleanup_launch_scratch_removes_launch_assigned_directories(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    proc_root, cargo, tmpdir = _prepare_launch_scratch(monkeypatch, tmp_path)
    other = cargo.parent / "other-launch"
    _write_payload(other)

    scratch.cleanup_launch_scratch(exec_outcome="completed", proc_root=proc_root)

    assert not cargo.exists()
    assert not tmpdir.exists()
    assert other.is_dir()


def test_cleanup_launch_scratch_key_reaps_only_requested_bucket(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    import json

    proc_root, cargo, tmpdir = _prepare_launch_scratch(monkeypatch, tmp_path)

    scratch.cleanup_launch_scratch_key(
        "proj-ws7-260914_120000",
        buckets=("cargo-targets",),
        context="monitor-settlement",
        proc_root=proc_root,
    )

    assert not cargo.exists()
    assert tmpdir.is_dir()
    lines = [
        json.loads(line)
        for line in capsys.readouterr().out.splitlines()
        if "launch_scratch_cleanup" in line
    ]
    assert len(lines) == 1
    assert lines[0]["context"] == "monitor-settlement"
    assert lines[0]["status"] == "removed"


@pytest.mark.parametrize("outcome", [MONITOR_OUTCOME, GATE_OUTCOME])
def test_cleanup_launch_scratch_skips_shell_handoff_outcomes(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    outcome: str,
) -> None:
    proc_root, cargo, tmpdir = _prepare_launch_scratch(monkeypatch, tmp_path)

    scratch.cleanup_launch_scratch(exec_outcome=outcome, proc_root=proc_root)

    assert cargo.is_dir()
    assert tmpdir.is_dir()


@pytest.mark.parametrize(
    ("env_var", "under"),
    [
        ("CARGO_TARGET_DIR", "cargo"),
        ("TMPDIR", "tmpdir"),
    ],
)
def test_cleanup_launch_scratch_keeps_both_directories_when_environ_is_live(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    env_var: str,
    under: str,
) -> None:
    proc_root, cargo, tmpdir = _prepare_launch_scratch(monkeypatch, tmp_path)
    live_root = cargo if under == "cargo" else tmpdir
    _fake_process(proc_root, environ={env_var: str(live_root / "nested")})

    scratch.cleanup_launch_scratch(exec_outcome="completed", proc_root=proc_root)

    assert cargo.is_dir()
    assert tmpdir.is_dir()


def test_cleanup_launch_scratch_keeps_both_directories_when_cwd_is_live(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    proc_root, cargo, tmpdir = _prepare_launch_scratch(monkeypatch, tmp_path)
    _fake_process(proc_root, cwd=tmpdir / "session")

    scratch.cleanup_launch_scratch(exec_outcome="completed", proc_root=proc_root)

    assert cargo.is_dir()
    assert tmpdir.is_dir()


def test_cleanup_launch_scratch_keeps_both_directories_when_proc_detail_is_unreadable(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    proc_root, cargo, tmpdir = _prepare_launch_scratch(monkeypatch, tmp_path)
    pid_dir = proc_root / str(os.getpid() + 1_000_001)
    pid_dir.mkdir()
    (pid_dir / "environ").mkdir()

    scratch.cleanup_launch_scratch(exec_outcome="completed", proc_root=proc_root)

    assert cargo.is_dir()
    assert tmpdir.is_dir()


def test_cleanup_launch_scratch_skips_without_key_or_procfs(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    proc_root, cargo, tmpdir = _prepare_launch_scratch(monkeypatch, tmp_path)
    monkeypatch.delenv(SASE_LAUNCH_SCRATCH_KEY_ENV)

    scratch.cleanup_launch_scratch(exec_outcome="completed", proc_root=proc_root)

    assert cargo.is_dir()
    assert tmpdir.is_dir()

    monkeypatch.setenv(SASE_LAUNCH_SCRATCH_KEY_ENV, "proj-ws7-260914_120000")
    scratch.cleanup_launch_scratch(
        exec_outcome="completed",
        proc_root=tmp_path / "missing-proc",
    )

    assert cargo.is_dir()
    assert tmpdir.is_dir()


def test_cleanup_launch_scratch_preserves_overridden_and_bucket_paths(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    proc_root, cargo, tmpdir = _prepare_launch_scratch(monkeypatch, tmp_path)
    managed_root = tmp_path / "managed"
    bucket = managed_root / "cargo-targets"
    other_child = bucket / "other-launch"
    _write_payload(other_child)
    monkeypatch.setenv("CARGO_TARGET_DIR", str(other_child))
    monkeypatch.setenv("TMPDIR", str(managed_root / "agent-tmp"))

    scratch.cleanup_launch_scratch(exec_outcome="completed", proc_root=proc_root)

    assert cargo.is_dir()
    assert tmpdir.is_dir()
    assert other_child.is_dir()
    assert bucket.is_dir()


def test_cleanup_launch_scratch_preserves_symlink_candidate(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    if not hasattr(os, "symlink"):
        pytest.skip("symlink test requires os.symlink")
    proc_root, cargo, tmpdir = _prepare_launch_scratch(monkeypatch, tmp_path)
    shutil.rmtree(cargo)
    outside = tmp_path / "outside"
    outside.mkdir()
    cargo.symlink_to(outside, target_is_directory=True)

    scratch.cleanup_launch_scratch(exec_outcome="completed", proc_root=proc_root)

    assert cargo.is_symlink()
    assert outside.is_dir()
    assert not tmpdir.exists()


def test_cleanup_launch_scratch_exempts_pre_launch_unreadable_process(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    import time

    proc_root, cargo, tmpdir = _prepare_launch_scratch(monkeypatch, tmp_path)
    _write_proc_btime(proc_root, int(time.time()) - 1000)
    _fake_unreadable_process(proc_root, pid=11, starttime_ticks=5)

    scratch.cleanup_launch_scratch(exec_outcome="completed", proc_root=proc_root)

    assert not cargo.exists()
    assert not tmpdir.exists()


def test_cleanup_launch_scratch_preserves_when_late_process_is_unreadable(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    import time

    proc_root, cargo, tmpdir = _prepare_launch_scratch(monkeypatch, tmp_path)
    now = time.time()
    clock_ticks = os.sysconf("SC_CLK_TCK")
    _write_proc_btime(proc_root, int(now) - 1000)
    late_ticks = int((now - (int(now) - 1000) + 100) * clock_ticks)
    _fake_unreadable_process(proc_root, pid=12, starttime_ticks=late_ticks)

    scratch.cleanup_launch_scratch(exec_outcome="completed", proc_root=proc_root)

    assert cargo.is_dir()
    assert tmpdir.is_dir()


def test_cleanup_launch_scratch_logs_structured_line(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    import json

    proc_root, cargo, tmpdir = _prepare_launch_scratch(monkeypatch, tmp_path)

    scratch.cleanup_launch_scratch(exec_outcome="completed", proc_root=proc_root)

    assert not cargo.exists()
    assert not tmpdir.exists()
    lines = [
        json.loads(line)
        for line in capsys.readouterr().out.splitlines()
        if "launch_scratch_cleanup" in line
    ]
    assert len(lines) == 1
    assert lines[0]["event"] == "launch_scratch_cleanup"
    assert lines[0]["status"] == "removed"
    assert lines[0]["scratch_key"] == "proj-ws7-260914_120000"


def test_cleanup_launch_scratch_swallows_owner_failure(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    proc_root, cargo, tmpdir = _prepare_launch_scratch(monkeypatch, tmp_path)

    def fail_reap(*_args: object, **_kwargs: object) -> None:
        raise RuntimeError("boom")

    monkeypatch.setattr(scratch, "reap_managed_tmpdir", fail_reap)

    scratch.cleanup_launch_scratch(exec_outcome="completed", proc_root=proc_root)

    assert cargo.is_dir()
    assert tmpdir.is_dir()


@pytest.mark.parametrize("exec_outcome", ["", "failed"])
def test_a_held_monitor_keeps_the_scratch_its_command_lives_in(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    exec_outcome: str,
) -> None:
    """``bob-cli-189``: the held drill script was deleted with the scratch."""
    proc_root, cargo, tmpdir = _prepare_launch_scratch(monkeypatch, tmp_path)
    origin = held_origin(tmp_path)

    scratch.cleanup_launch_scratch(
        exec_outcome=exec_outcome, artifacts_dir=str(origin), proc_root=proc_root
    )

    assert (tmpdir / "payload.txt").is_file()
    assert cargo.is_dir()
    assert f"held-monitor-handoff:{STAGED_ID}" in capsys.readouterr().out


@pytest.mark.parametrize(
    "case", ["no-handoff", "gate", "adopted", "other-stage", "malformed"]
)
def test_only_a_matching_monitor_hold_keeps_the_scratch(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, case: str
) -> None:
    proc_root, cargo, tmpdir = _prepare_launch_scratch(monkeypatch, tmp_path)
    origin = held_origin(tmp_path, "gate" if case == "gate" else "monitor")
    receipt = origin / STAGED_HANDOFF_RECEIPT_FILENAME
    if case == "no-handoff":
        receipt.unlink()
        (origin / STAGED_HANDOFF_FILENAME).unlink()
    elif case == "adopted":
        write_receipt(origin, outcome="adopted")
    elif case == "other-stage":
        receipt.write_text(
            receipt.read_text(encoding="utf-8").replace(STAGED_ID, OTHER_STAGED_ID),
            encoding="utf-8",
        )
    elif case == "malformed":
        receipt.write_text("{", encoding="utf-8")

    scratch.cleanup_launch_scratch(
        exec_outcome="failed", artifacts_dir=str(origin), proc_root=proc_root
    )

    assert not tmpdir.exists()
    assert not cargo.exists()
