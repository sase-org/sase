"""Failure-path tests for the shared atomic text writer."""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

import pytest

from sase.core import atomic_json
from sase.workflows.commit.checkpoint import CommitCheckpoint, checkpoint_save


class _StreamProbe:
    def __init__(
        self,
        wrapped: Any,
        events: list[str],
        fail_at: str | None = None,
        fault: BaseException | None = None,
    ):
        self.wrapped = wrapped
        self.events = events
        self.fail_at = fail_at
        self.fault = fault
        self.close_calls = 0

    def write(self, value: str) -> int:
        if self.fail_at == "write":
            raise RuntimeError("injected write failure")
        return self.wrapped.write(value)

    def flush(self) -> None:
        self.events.append("flush")
        if self.fail_at == "flush":
            assert self.fault is not None
            raise self.fault
        self.wrapped.flush()

    def fileno(self) -> int:
        return self.wrapped.fileno()

    def close(self) -> None:
        self.close_calls += 1
        self.events.append("close")
        if self.fail_at == "close" and self.close_calls == 1:
            assert self.fault is not None
            raise self.fault
        self.wrapped.close()


def _seed_files(tmp_path: Path) -> tuple[Path, Path, bytes, bytes]:
    target = tmp_path / "record.json"
    sibling = tmp_path / "sibling.json"
    old_target = b"old target"
    old_sibling = b"untouched sibling"
    target.write_bytes(old_target)
    sibling.write_bytes(old_sibling)
    return target, sibling, old_target, old_sibling


def _assert_failed_write_cleanup(
    target: Path, sibling: Path, old_target: bytes, old_sibling: bytes
) -> None:
    assert target.read_bytes() == old_target
    assert sibling.read_bytes() == old_sibling
    assert [p for p in target.parent.iterdir() if p.name.endswith(".tmp")] == []


def _tracked_fdopen(
    monkeypatch: pytest.MonkeyPatch,
    events: list[str],
    fail_at: str | None = None,
    fault: BaseException | None = None,
) -> list[_StreamProbe]:
    real_fdopen = atomic_json.os.fdopen
    streams: list[_StreamProbe] = []

    def tracked(fd: int, *args: Any, **kwargs: Any) -> _StreamProbe:
        wrapped = real_fdopen(fd, *args, **kwargs)
        stream = _StreamProbe(wrapped, events, fail_at, fault)
        streams.append(stream)
        return stream

    monkeypatch.setattr(atomic_json.os, "fdopen", tracked)
    return streams


def test_fdopen_failure_closes_raw_descriptor_and_removes_only_own_temp(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    target, sibling, old_target, old_sibling = _seed_files(tmp_path)
    real_mkstemp = atomic_json.tempfile.mkstemp
    captured: list[int] = []
    fault = RuntimeError("injected descriptor wrapping failure")

    def tracked_mkstemp(*args: Any, **kwargs: Any) -> tuple[int, str]:
        fd, name = real_mkstemp(*args, **kwargs)
        captured.append(fd)
        return fd, name

    monkeypatch.setattr(atomic_json.tempfile, "mkstemp", tracked_mkstemp)
    monkeypatch.setattr(
        atomic_json.os, "fdopen", lambda *a, **k: (_ for _ in ()).throw(fault)
    )

    with pytest.raises(RuntimeError) as caught:
        atomic_json.write_text_atomic(target, "new target", sync_parent=False)

    assert caught.value is fault
    assert len(captured) == 1
    with pytest.raises(OSError):
        os.fstat(captured[0])
    _assert_failed_write_cleanup(target, sibling, old_target, old_sibling)


@pytest.mark.parametrize(
    "fault_at", ["serialization", "flush", "fsync", "close", "replace"]
)
def test_prepublication_failures_preserve_target_and_close_stream(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, fault_at: str
) -> None:
    target, sibling, old_target, old_sibling = _seed_files(tmp_path)
    events: list[str] = []
    fail_at = fault_at if fault_at in {"flush", "close"} else None
    fault = OSError(f"injected {fault_at} failure")
    streams = _tracked_fdopen(monkeypatch, events, fail_at, fault)
    if fault_at == "fsync":
        monkeypatch.setattr(
            atomic_json.os, "fsync", lambda fd: (_ for _ in ()).throw(fault)
        )
    elif fault_at == "replace":
        monkeypatch.setattr(
            atomic_json.os, "replace", lambda *a, **k: (_ for _ in ()).throw(fault)
        )

    with pytest.raises((OSError, RuntimeError, TypeError)) as caught:
        if fault_at == "serialization":
            atomic_json.write_json_value_atomic(
                target, {"not-json": object()}, sync_parent=False
            )
        else:
            atomic_json.write_text_atomic(target, "new target", sync_parent=False)

    if fault_at != "serialization":
        assert caught.value is fault
    assert len(streams) == 1
    assert streams[0].wrapped.closed
    _assert_failed_write_cleanup(target, sibling, old_target, old_sibling)


def test_interruption_during_yield_closes_stream_and_removes_temp(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    target, sibling, old_target, old_sibling = _seed_files(tmp_path)
    events: list[str] = []
    streams = _tracked_fdopen(monkeypatch, events)
    interrupt = KeyboardInterrupt("injected interruption")

    with pytest.raises(KeyboardInterrupt) as caught:
        with atomic_json._atomic_text_stream(target, sync_parent=False) as stream:
            stream.write("partial")
            raise interrupt

    assert caught.value is interrupt
    assert streams[0].wrapped.closed
    _assert_failed_write_cleanup(target, sibling, old_target, old_sibling)


def test_success_publishes_after_flush_fsync_close_then_syncs_parent(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    target = tmp_path / "record.txt"
    events: list[str] = []
    _tracked_fdopen(monkeypatch, events)
    real_fsync = atomic_json.os.fsync
    real_replace = atomic_json.os.replace

    def tracked_fsync(fd: int) -> None:
        events.append("file_fsync")
        real_fsync(fd)

    def tracked_replace(src: Any, dst: Any) -> None:
        events.append("replace")
        real_replace(src, dst)

    monkeypatch.setattr(atomic_json.os, "fsync", tracked_fsync)
    monkeypatch.setattr(atomic_json.os, "replace", tracked_replace)
    monkeypatch.setattr(
        atomic_json, "_fsync_dir", lambda path: events.append("parent_sync")
    )

    atomic_json.write_text_atomic(target, "complete")

    assert target.read_text(encoding="utf-8") == "complete"
    assert events == ["flush", "file_fsync", "close", "replace", "parent_sync"]


@pytest.mark.parametrize("failure", ["open", "fsync", "close"])
def test_directory_sync_failures_are_best_effort_and_close_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, failure: str
) -> None:
    target = tmp_path / "record.txt"
    real_open = atomic_json.os.open
    real_fsync = atomic_json.os.fsync
    real_close = atomic_json.os.close
    dir_fds: set[int] = set()
    close_calls: list[int] = []
    fsync_calls = 0

    def tracked_open(path: Any, flags: int, *args: Any, **kwargs: Any) -> int:
        if failure == "open" and Path(path) == tmp_path:
            raise OSError("injected directory open failure")
        fd = real_open(path, flags, *args, **kwargs)
        if Path(path) == tmp_path:
            dir_fds.add(fd)
        return fd

    def tracked_fsync(fd: int) -> None:
        nonlocal fsync_calls
        fsync_calls += 1
        if failure == "fsync" and fd in dir_fds:
            raise OSError("injected directory fsync failure")
        real_fsync(fd)

    def tracked_close(fd: int) -> None:
        if fd in dir_fds:
            close_calls.append(fd)
            real_close(fd)
            if failure == "close":
                raise OSError("injected directory close failure")
            return
        real_close(fd)

    monkeypatch.setattr(atomic_json.os, "open", tracked_open)
    monkeypatch.setattr(atomic_json.os, "fsync", tracked_fsync)
    monkeypatch.setattr(atomic_json.os, "close", tracked_close)

    atomic_json.write_text_atomic(target, "complete")

    assert target.read_text(encoding="utf-8") == "complete"
    assert [p for p in tmp_path.iterdir() if p.name.endswith(".tmp")] == []
    assert len(close_calls) == (0 if failure == "open" else 1)


def test_checkpoint_reports_prepublication_failure_but_returns_path_after_dir_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    target = tmp_path / "checkpoint.json"
    target.write_text("previous", encoding="utf-8")
    cp = CommitCheckpoint(
        method="create_commit", payload={"tag": "new"}, cwd="/tmp", created_at=1.0
    )
    real_fsync = atomic_json.os.fsync
    calls = 0

    def fail_file_fsync(fd: int) -> None:
        nonlocal calls
        calls += 1
        raise OSError("injected file fsync failure")

    monkeypatch.setattr(atomic_json.os, "fsync", fail_file_fsync)
    assert checkpoint_save(cp, str(target)) is None
    assert "Failed to write commit checkpoint" in capsys.readouterr().out
    assert target.read_text(encoding="utf-8") == "previous"
    assert [p for p in tmp_path.iterdir() if p.name.endswith(".tmp")] == []

    monkeypatch.setattr(atomic_json.os, "fsync", real_fsync)
    calls = 0

    def fail_parent_fsync(fd: int) -> None:
        nonlocal calls
        calls += 1
        if calls == 2:
            raise OSError("injected parent fsync failure")
        real_fsync(fd)

    monkeypatch.setattr(atomic_json.os, "fsync", fail_parent_fsync)
    assert checkpoint_save(cp, str(target)) == str(target)
    assert json.loads(target.read_text(encoding="utf-8"))["payload"] == {"tag": "new"}
