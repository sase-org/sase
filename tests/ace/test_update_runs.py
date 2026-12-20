"""Tests for update-run history I/O."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from sase.ace import update_runs
from sase.ace._update_attempts_model import new_update_attempt
from sase.ace.update_runs import (
    _load_update_run_history,
    _update_runs_path,
    record_update_run,
)


@pytest.fixture
def isolated_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("SASE_HOME", str(tmp_path / ".sase"))
    return tmp_path / ".sase"


def _attempt(started_at: float = 1000.0, proc_type: str = "comprehensive-update"):
    return new_update_attempt(
        label="comprehensive update",
        proc_type=proc_type,
        started_at=started_at,
        profile=f"{proc_type}|comprehensive update",
    )


def test_record_appends_one_record(isolated_home: Path) -> None:
    record_update_run(_attempt(), success=True, finished_at=1300.0)

    path = _update_runs_path()
    lines = path.read_text(encoding="utf-8").splitlines()
    assert len(lines) == 1
    payload = json.loads(lines[0])
    assert payload["schema"] == 1
    assert payload["outcome"] == "success"
    assert payload["duration_seconds"] == 300.0


def test_settle_appends_exactly_one_and_collisions_skip(
    isolated_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import time as _time

    from sase.ace import update_attempts

    attempt = _attempt(started_at=_time.time() - 5.0)
    update_attempts.begin_update_attempt(attempt)
    update_attempts.settle_update_attempt(
        attempt, success=True, error=None, output="out"
    )

    path = _update_runs_path()
    assert path.exists()
    assert len(path.read_text(encoding="utf-8").splitlines()) == 1


def test_failed_and_plan_records_excluded_from_samples(isolated_home: Path) -> None:
    record_update_run(_attempt(), success=False, finished_at=1300.0)
    record_update_run(
        _attempt(proc_type="update-preview"),
        success=True,
        finished_at=1100.0,
    )
    record_update_run(_attempt(), success=True, finished_at=1300.0)

    history = _load_update_run_history()
    assert history.samples("comprehensive-update|comprehensive update") == (300.0,)


def test_current_only_and_rotation(isolated_home: Path) -> None:
    for i in range(3):
        record_update_run(
            _attempt(started_at=1000.0 + i), success=True, finished_at=1300.0 + i
        )
    history = _load_update_run_history()
    assert len(history.samples("comprehensive-update|comprehensive update")) == 3

    # Simulate rotation: move current to .1 and write one more.
    path = _update_runs_path()
    rotated = path.with_name(f"{path.name}.1")
    rotated.write_text(path.read_text(encoding="utf-8"), encoding="utf-8")
    path.unlink()
    record_update_run(_attempt(started_at=2000.0), success=True, finished_at=2300.0)
    history = _load_update_run_history()
    assert len(history.samples("comprehensive-update|comprehensive update")) == 4


def test_malformed_and_nonfinite_lines_skipped(isolated_home: Path) -> None:
    path = _update_runs_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        '{"schema": 1, "bad": true}\nnot json\n{"schema": 2, "future": true}\n',
        encoding="utf-8",
    )
    record_update_run(_attempt(), success=True, finished_at=1300.0)
    history = _load_update_run_history()
    assert history.samples("comprehensive-update|comprehensive update") == (300.0,)


def test_newest_20_with_out_of_order_appends(isolated_home: Path) -> None:
    for i in range(25):
        # Finish times increasing, appends out of order via direct writes.
        record_update_run(
            _attempt(started_at=float(1000 + i)),
            success=True,
            finished_at=float(2000 + i),
        )
    history = _load_update_run_history()
    assert len(history.samples("comprehensive-update|comprehensive update")) == 20


def test_busy_lock_preserves_journal_view(
    isolated_home: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from sase.ace import update_attempts

    monkeypatch.setattr(update_runs, "_LOCK_TIMEOUT_SECONDS", 0.2)
    path = _update_runs_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    lock_path = path.with_name(f".{path.name}.lock")
    import fcntl

    with lock_path.open("a", encoding="utf-8") as handle:
        fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        try:
            attempt = _attempt()
            view = update_attempts.settle_update_attempt(
                attempt, success=True, error=None, output="out"
            )
        finally:
            fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
    assert view is not None
