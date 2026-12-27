"""A held monitor handoff stays visible even when its cleanup fails too."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from sase.axe.run_agent_exec_staged_monitor import cleanup_staged_monitor_handoff
from sase.monitor.marker_files import read_monitor_marker_files
from sase.monitor.models import MonitorRecord
from sase.monitor.stage_held import mark_stage_held_after_failed_cleanup
from sase.monitor.start_stage import launch_from_persisted_payload, stage_monitor
from sase.monitor.start_stage_cleanup import cleanup_staged_monitor
from tests.monitor._fixtures import wait_for_done
from tests.monitor._start_stage import (
    sandbox_home as sandbox_home,
    stage_env,
    stage_request,
)

TORN = "cannot import name 'cut_off_age_seconds' from 'sase.procs.runtime'"


def _meta(member: str | Path) -> dict[str, object]:
    return json.loads((Path(member) / "agent_meta.json").read_text(encoding="utf-8"))


def _staged(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[str, str]:
    """Stage one real monitor; return its starter and member directories."""
    dirs = stage_env(tmp_path, monkeypatch)
    staged = stage_monitor(stage_request(tmp_path))
    dirs.append(staged.record.artifacts_dir)
    return dirs[0], staged.record.artifacts_dir


def _tear(monkeypatch: pytest.MonkeyPatch, target: str) -> None:
    def torn(*_args: object, **_kwargs: object) -> None:
        raise ImportError(TORN)

    monkeypatch.setattr(target, torn)


def test_torn_cleanup_still_marks_the_member_held(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    starter, member = _staged(tmp_path, monkeypatch)
    _tear(monkeypatch, "sase.monitor.start_stage_cleanup.cleanup_staged_monitor")

    cleanup_staged_monitor_handoff(starter, held=True)

    assert _meta(member)["monitor_state"] == "staged"
    assert _meta(member)["monitor_stage_held"] is True
    assert "held cleanup failed" in caplog.text
    assert TORN in caplog.text


def test_torn_discard_does_not_mark_the_member_held(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    starter, member = _staged(tmp_path, monkeypatch)
    _tear(monkeypatch, "sase.monitor.start_stage_cleanup.cleanup_staged_monitor")

    cleanup_staged_monitor_handoff(starter, held=False)

    assert "monitor_stage_held" not in _meta(member)


def test_launch_error_survives_a_second_error_in_its_cleanup(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _starter, member = _staged(tmp_path, monkeypatch)
    _tear(monkeypatch, "sase.monitor._start_stage_adopt_flow.adopt_existing_proc")

    def broken_cleanup(*_args: object, **_kwargs: object) -> None:
        raise RuntimeError("cleanup broke as well")

    monkeypatch.setattr(
        "sase.monitor._start_stage_adopt_flow.cleanup_staged_monitor", broken_cleanup
    )

    with pytest.raises(ImportError, match="cut_off_age_seconds") as caught:
        launch_from_persisted_payload(member)

    frames = [entry.name for entry in caught.traceback]
    assert "torn" in frames and "broken_cleanup" not in frames
    assert _meta(member)["monitor_stage_held"] is True


@pytest.mark.parametrize(
    "change",
    [
        {"monitor_id": "another-monitor"},
        {"monitor_staged_id": "another-stage"},
        {"monitor_state": "running"},
        {"monitor_state": "failed"},
    ],
)
def test_only_the_exact_unstarted_member_is_marked(
    tmp_path: Path, change: dict[str, str]
) -> None:
    meta = {
        "monitor_id": "m1",
        "monitor_staged_id": "s1",
        "monitor_state": "staged",
        **change,
    }
    (tmp_path / "agent_meta.json").write_text(json.dumps(meta), encoding="utf-8")

    mark_stage_held_after_failed_cleanup(str(tmp_path), monitor_id="m1", staged_id="s1")

    assert _meta(tmp_path) == meta


def test_a_discarded_member_is_never_recreated(tmp_path: Path) -> None:
    gone = tmp_path / "gone"

    mark_stage_held_after_failed_cleanup(str(gone), monitor_id="m1", staged_id="s1")

    assert not gone.exists()


def test_records_keep_a_held_stage_adoptable_and_clear_it_on_adoption(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _starter, member = _staged(tmp_path, monkeypatch)

    def read() -> MonitorRecord:
        record = read_monitor_marker_files("proj", member)
        assert record is not None
        return record

    assert (read().monitor_state, read().stage_held) == ("staged", False)
    assert read().status_bucket == "Running"

    cleanup_staged_monitor(member, held=True)
    held = read()
    assert (held.monitor_state, held.stage_held) == ("staged", True)
    assert held.status_bucket == "Failed"
    assert not held.is_terminal

    adopted = launch_from_persisted_payload(member)
    try:
        assert (adopted.monitor_state, adopted.stage_held) == ("running", False)
        assert "monitor_stage_held" not in _meta(member)
    finally:
        wait_for_done(member)


def test_a_stale_flag_means_nothing_after_the_stage(tmp_path: Path) -> None:
    (tmp_path / "agent_meta.json").write_text(
        json.dumps(
            {
                "name": "acme--mon",
                "agent_session": "acme",
                "agent_session_role": "monitor",
                "monitor_id": "m1",
                "monitor_state": "running",
                "monitor_stage_held": True,
            }
        ),
        encoding="utf-8",
    )
    record = read_monitor_marker_files("proj", str(tmp_path))
    assert record is not None
    assert (record.monitor_state, record.stage_held) == ("running", False)
    assert record.status_bucket == "Running"
