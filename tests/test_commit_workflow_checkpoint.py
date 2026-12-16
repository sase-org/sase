"""Tests for the commit-workflow checkpoint persistence module."""

from __future__ import annotations

import json
import os
from pathlib import Path
from unittest.mock import patch

import pytest

from sase.workflows.commit import checkpoint
from sase.workflows.commit.checkpoint import CommitCheckpoint


def _make_cp(**overrides: object) -> CommitCheckpoint:
    """Build a populated checkpoint with sensible defaults."""
    base: dict[str, object] = {
        "method": "create_commit",
        "payload": {"message": "fix: bug", "files": ["a.py"]},
        "cwd": "/tmp/work",
        "cl_name": "my-cl",
        "project_file": "/tmp/work/proj.sase",
        "diff_path": "/tmp/work/.sase/commit_diff.diff",
        "base_cl_name": "my-cl",
        "reserved_name": "my-cl_1",
        "parent_cl_name": "parent-cl",
        "dispatch_result": "abc123",
        "no_commit_dispatched": True,
        "cs_name": "my-cl_1",
        "entry_id": "42",
        "completed_steps": ["dispatch", "write_result_marker"],
    }
    base.update(overrides)
    return CommitCheckpoint(**base)  # type: ignore[arg-type]


def test_save_and_load_round_trip(tmp_path: Path) -> None:
    cp = _make_cp()
    target = tmp_path / "commit_state.json"

    written = checkpoint.checkpoint_save(cp, str(target))

    assert written == str(target)
    loaded = checkpoint.checkpoint_load(str(target))
    assert loaded is not None
    assert loaded.method == cp.method
    assert loaded.payload == cp.payload
    assert loaded.cwd == cp.cwd
    assert loaded.cl_name == cp.cl_name
    assert loaded.project_file == cp.project_file
    assert loaded.diff_path == cp.diff_path
    assert loaded.base_cl_name == cp.base_cl_name
    assert loaded.reserved_name == cp.reserved_name
    assert loaded.parent_cl_name == cp.parent_cl_name
    assert loaded.dispatch_result == cp.dispatch_result
    assert loaded.no_commit_dispatched is True
    assert loaded.cs_name == cp.cs_name
    assert loaded.entry_id == cp.entry_id
    assert loaded.completed_steps == cp.completed_steps
    assert loaded.version == cp.version
    assert loaded.created_at == pytest.approx(cp.created_at)


def test_load_returns_none_when_missing(tmp_path: Path) -> None:
    assert checkpoint.checkpoint_load(str(tmp_path / "nope.json")) is None


def test_load_returns_none_for_unknown_version(tmp_path: Path) -> None:
    target = tmp_path / "future.json"
    target.write_text(
        json.dumps(
            {
                "version": 999,
                "method": "create_commit",
                "payload": {},
                "cwd": "/tmp",
            }
        )
    )

    assert checkpoint.checkpoint_load(str(target)) is None


def test_load_uses_default_for_legacy_no_commit_dispatched_key(
    tmp_path: Path,
) -> None:
    target = tmp_path / "legacy.json"
    target.write_text(
        json.dumps(
            {
                "version": 1,
                "method": "create_commit",
                "payload": {"message": "fix: bug"},
                "cwd": "/tmp/work",
            }
        )
    )

    loaded = checkpoint.checkpoint_load(str(target))

    assert loaded is not None
    assert loaded.no_commit_dispatched is False


def test_get_checkpoint_path_uses_artifacts_dir(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("SASE_ARTIFACTS_DIR", str(tmp_path))

    path = checkpoint._get_checkpoint_path()

    assert path == str(tmp_path / "commit_state.json")
    assert os.path.isdir(os.path.dirname(path))


def test_get_checkpoint_path_falls_back_to_session_timestamp(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("SASE_ARTIFACTS_DIR", raising=False)
    monkeypatch.setenv("SASE_AGENT_TIMESTAMP", "2026-04-17T12-00-00")
    monkeypatch.setenv("HOME", str(tmp_path))

    path = checkpoint._get_checkpoint_path()

    expected = str(tmp_path / ".sase" / "commit_state" / "2026-04-17T12-00-00.json")
    assert path == expected
    assert os.path.isdir(os.path.dirname(path))


def test_get_checkpoint_path_falls_back_to_pid_when_no_timestamp(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("SASE_ARTIFACTS_DIR", raising=False)
    monkeypatch.delenv("SASE_AGENT_TIMESTAMP", raising=False)
    monkeypatch.setenv("HOME", str(tmp_path))

    path = checkpoint._get_checkpoint_path()

    expected = str(tmp_path / ".sase" / "commit_state" / f"{os.getpid()}.json")
    assert path == expected


def test_delete_is_idempotent(tmp_path: Path) -> None:
    target = tmp_path / "gone.json"
    target.write_text("{}")
    assert target.exists()

    checkpoint.checkpoint_delete(str(target))
    assert not target.exists()
    # Second call must not raise.
    checkpoint.checkpoint_delete(str(target))


def test_save_writes_atomically(tmp_path: Path) -> None:
    target = tmp_path / "commit_state.json"
    sentinel = tmp_path / "commit_state.json.tmp"
    sentinel.write_text("garbage that must stay untouched")

    cp = _make_cp(payload={"message": "atomic"})
    written = checkpoint.checkpoint_save(cp, str(target))

    assert written == str(target)
    assert target.exists()
    raw = target.read_text()
    data = json.loads(raw)
    assert data["payload"] == {"message": "atomic"}
    # Exact formatting: default json.dumps, no newline, no sort/indent.
    import dataclasses as _dataclasses

    assert raw == json.dumps(_dataclasses.asdict(cp))
    # Old fixed-sibling protocol is gone: sentinel is untouched.
    assert sentinel.read_text() == "garbage that must stay untouched"
    # Writer's own unique temp is gone.
    leftovers = [
        p for p in tmp_path.iterdir() if p.name.endswith(".tmp") and p != sentinel
    ]
    assert leftovers == []


def test_save_tolerates_unwritable_path(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    target = tmp_path / "commit_state.json"
    cp = _make_cp()

    def _boom(*_args: object, **_kwargs: object) -> None:
        raise OSError("disk full")

    with patch("sase.workflows.commit.checkpoint.write_text_atomic", _boom):
        result = checkpoint.checkpoint_save(cp, str(target))

    assert result is None
    assert not target.exists()
    assert "Failed to write commit checkpoint" in capsys.readouterr().out
    leftovers = list(tmp_path.glob("*.tmp")) + list(tmp_path.glob(".*.tmp"))
    assert leftovers == []


def test_save_failure_preserves_existing_target(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    target = tmp_path / "commit_state.json"
    target.write_text('{"version": 1, "old": true}')
    cp = _make_cp(payload={"message": "new"})

    def _boom(*_args: object, **_kwargs: object) -> None:
        raise OSError("disk full")

    with patch("sase.workflows.commit.checkpoint.write_text_atomic", _boom):
        result = checkpoint.checkpoint_save(cp, str(target))

    assert result is None
    assert target.read_text() == '{"version": 1, "old": true}'
    assert "Failed to write commit checkpoint" in capsys.readouterr().out
    leftovers = [p for p in tmp_path.iterdir() if p.name.endswith(".tmp")]
    assert leftovers == []


def test_save_propagates_serialization_errors(tmp_path: Path) -> None:
    target = tmp_path / "commit_state.json"
    cp = _make_cp(payload={"bad": object()})

    with pytest.raises(TypeError):
        checkpoint.checkpoint_save(cp, str(target))

    assert not target.exists()
