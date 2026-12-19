"""A command must finish even if its presentation disappeared during settlement."""

from __future__ import annotations

import json
import os
import shutil
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import Mock

import pytest

from sase.monitor import (
    _proc_adapter_artifacts as artifacts,
    _proc_adapter_followup as followup,
)
from sase.monitor.launch_evidence import FollowupLaunchEvidence
from sase.monitor.output import OutputCapture
from sase.monitor.start_runtime import teardown_failed_member
from sase.monitor.supervise_finish import finish_monitor
from sase.procs.runtime import proc_settlement_sidecar_path, read_json_object
from sase.procs.store import get_proc
from sase.procs.submission import reconcile_named_procs, stop_named_proc
from sase.running_field import WorkspaceClaim, get_claimed_workspaces
from ._fixtures import DEAD_PID, write_project_file
from ._ghost_fixtures import MONITOR_ID, TIMESTAMP, seed_monitor
from ._retention_fixtures import init_retention_repo


@pytest.fixture(autouse=True)
def sandbox(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SASE_HOME", str(tmp_path / ".sase"))
    monkeypatch.delenv("SASE_AGENT_NAME", raising=False)


def _reconcile() -> None:
    reconcile_named_procs(match=lambda row: row.proc_id == MONITOR_ID)


def _assert_finished(status: str = "success", outcome: str = "suppressed") -> None:
    _reconcile()
    _reconcile()
    proc = get_proc(MONITOR_ID)
    assert proc and proc.status == status
    assert proc.exit_code == (0 if status == "success" else -15)
    assert proc.result and proc.result["followup"] == outcome
    state = read_json_object(proc_settlement_sidecar_path(MONITOR_ID))
    assert all(state["checkpoints"].values())


@pytest.mark.parametrize("status", ["success", "killed"])
@pytest.mark.parametrize(
    "replacement",
    [
        None,
        {},
        {"monitor_id": " "},
        {"monitor_id": "other"},
        {"monitor_id": MONITOR_ID, "proc_id": "other"},
    ],
)
def test_dead_settlement_never_publishes_to_a_lost_member(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    status: str,
    replacement: dict[str, str] | None,
) -> None:
    path = seed_monitor(tmp_path, status=status)
    shutil.rmtree(path)
    if replacement is not None:
        path.mkdir()
        (path / "agent_meta.json").write_text(json.dumps(replacement))
    dispatch = Mock()
    index = Mock()
    monkeypatch.setattr(followup, "settle_claim_and_followup", dispatch)
    monkeypatch.setattr(
        artifacts, "update_agent_artifact_index_for_marker_mutation", index
    )
    monkeypatch.setattr(
        followup, "update_agent_artifact_index_for_marker_mutation", index
    )
    _assert_finished(status)
    if replacement is None:
        assert not path.exists()
    else:
        assert {p.name: p.read_text() for p in path.iterdir()} == {
            "agent_meta.json": json.dumps(replacement)
        }
    dispatch.assert_not_called()
    index.assert_not_called()


@pytest.mark.parametrize(
    "boundary",
    [
        "diagnostic_manifest.json",
        "continuation",
        "agent_meta.json",
        ".proc_settled.json",
        "done.json",
    ],
)
def test_unlink_during_publication(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, boundary: str
) -> None:
    path = seed_monitor(tmp_path)
    from sase.continuation_capture.rollout import (
        MONITOR_CONTINUATION_PROTOCOL_RECORDS_V1,
    )

    marker = path / "agent_meta.json"
    marker.write_text(
        json.dumps(
            {
                **json.loads(marker.read_text()),
                "monitor_continuation_protocol": MONITOR_CONTINUATION_PROTOCOL_RECORDS_V1,
            }
        )
    )
    original = os.replace
    removed = False

    def race(source: str, dest: str) -> None:
        nonlocal removed
        if path in Path(dest).parents and boundary in Path(dest).parts and not removed:
            removed = True
            shutil.rmtree(path)
        original(source, dest)

    monkeypatch.setattr(os, "replace", race)
    _assert_finished()
    assert removed and not path.exists()


def test_storage_failure_on_current_member_retries(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = seed_monitor(tmp_path)
    with monkeypatch.context() as patch:
        patch.setattr(
            artifacts,
            "freeze_retained_log_metadata",
            Mock(side_effect=FileNotFoundError("missing input")),
        )
        with pytest.raises(FileNotFoundError, match="missing input"):
            _reconcile()
    assert not (path / "done.json").exists()
    _reconcile()
    assert json.loads((path / "done.json").read_text())["monitor_state"] == "completed"


@pytest.mark.parametrize("verdict", ["none", "launched"])
def test_loss_waiting_for_evidence_suppresses_only_unlaunched(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, verdict: Any
) -> None:
    path = seed_monitor(tmp_path)

    def wait(*args: Any, **kwargs: Any) -> FollowupLaunchEvidence:
        shutil.rmtree(path)
        return FollowupLaunchEvidence(verdict)

    monkeypatch.setattr(followup, "await_followup_launch_evidence", wait)
    monkeypatch.setattr(
        followup, "settle_claim_and_followup", Mock(side_effect=AssertionError)
    )
    _assert_finished(outcome="launched" if verdict == "launched" else "suppressed")
    assert not path.exists()


def test_loss_after_launch_never_dispatches_again(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = seed_monitor(tmp_path)

    def dispatch(*args: Any, **kwargs: Any) -> object:
        shutil.rmtree(path)
        return SimpleNamespace(
            error=None, launch_result=SimpleNamespace(launched=True, artifacts_dir=None)
        )

    launch = Mock(side_effect=dispatch)
    monkeypatch.setattr(followup, "settle_claim_and_followup", launch)
    _assert_finished(outcome="launched")
    launch.assert_called_once()
    assert not path.exists()


@pytest.mark.parametrize("joined", [True, False])
@pytest.mark.parametrize("cached", [True, False])
def test_lost_member_cleanup_uses_matching_starter_and_owner(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, joined: bool, cached: bool
) -> None:
    starter = str(tmp_path / "starter")
    tag = "tool-run-join:tool" if joined else "tool-run:tool"
    path = seed_monitor(
        tmp_path,
        tags=(tag,),
        followup={} if cached else {"monitor_starter_artifacts_dir": starter},
    )
    if cached:
        marker = path / "agent_meta.json"
        meta = json.loads(marker.read_text())
        meta.update(monitor_tool_run_id="tool", monitor_starter_artifacts_dir=starter)
        marker.write_text(json.dumps(meta))
        with monkeypatch.context() as patch:
            patch.setattr(
                artifacts, "save_chat_history", Mock(side_effect=OSError("interrupted"))
            )
            with pytest.raises(OSError, match="interrupted"):
                _reconcile()
    shutil.rmtree(path)
    tool = Mock()
    key = Mock(return_value="scratch")
    monkeypatch.setattr("sase.tool.settlement.settle_monitor_tool_run", tool)
    monkeypatch.setattr(followup, "read_recorded_scratch_key", key)
    monkeypatch.setattr(
        "sase.axe.run_agent_runner_scratch.cleanup_launch_scratch_key", Mock()
    )
    _assert_finished()
    if joined:
        tool.assert_not_called()
        key.assert_not_called()
    else:
        assert tool.call_count == 1 and tool.call_args.args[:2] == ("tool", MONITOR_ID)
        key.assert_called_once_with(starter)
    assert not path.exists()


@pytest.mark.parametrize(
    "mode", ["clean", "dirty", "unknown", "moved", "missing", "pinned"]
)
def test_lost_member_workspace_custody(tmp_path: Path, mode: str) -> None:
    checkout = init_retention_repo(tmp_path / "repo", dirty=mode == "dirty")
    claim = WorkspaceClaim(
        3,
        "ace-monitor",
        "acme",
        pid=DEAD_PID + int(mode == "moved"),
        artifacts_timestamp=TIMESTAMP,
        pinned=mode == "pinned",
    )
    project = write_project_file(
        "proj", running_claims=[] if mode == "missing" else [claim]
    )
    path = seed_monitor(
        tmp_path,
        claim={
            "project_file": project,
            "workflow": "ace-monitor",
            "workspace_num": 3,
            "cl_name": "acme",
        },
        followup={} if mode == "unknown" else {"workspace_dir": str(checkout)},
    )
    shutil.rmtree(path)
    _assert_finished()
    claims = get_claimed_workspaces(project)
    if mode in {"clean", "missing"}:
        assert claims == []
    elif mode == "moved":
        assert claims[0].pid == DEAD_PID + 1 and not claims[0].pinned
    else:
        assert claims[0].pinned
        assert read_json_object(proc_settlement_sidecar_path(MONITOR_ID))[
            "monitor_cleanup_error"
        ]
    assert not path.exists()


@pytest.mark.parametrize(
    ("status", "reason", "expected"),
    [("success", "success", "completed"), ("killed", "stop", "stopped")],
)
def test_running_meta_does_not_override_frozen_reason(
    tmp_path: Path, status: str, reason: str, expected: str
) -> None:
    path = seed_monitor(tmp_path)
    followup.settle_monitor_followup(
        {
            "artifacts_dir": str(path),
            "proc_id": MONITOR_ID,
            "status": status,
            "termination_reason": reason,
        }
    )
    assert json.loads((path / "done.json").read_text())["monitor_state"] == expected


def test_legacy_finish_and_failed_start_do_not_resurrect(tmp_path: Path) -> None:
    path = seed_monitor(tmp_path)
    meta = json.loads((path / "agent_meta.json").read_text())
    meta.update(workspace_num=0, workspace_dir=str(tmp_path))
    (path / "agent_meta.json").write_text(json.dumps(meta))
    teardown_failed_member(str(path), "failed")
    done = json.loads((path / "done.json").read_text())
    for key in ("name", "cl_name", "workspace_dir", "workspace_num", "monitor_id"):
        assert done[key] == meta[key]
    shutil.rmtree(path)
    teardown_failed_member(str(path), "failed")
    finish_monitor(
        str(path),
        meta,
        monitor_state="completed",
        exit_code=0,
        elapsed_seconds=1,
        capture=OutputCapture(),
        error=None,
        timeout_kind=None,
        retention=None,
    )
    assert not path.exists()


def test_legacy_recovery_log_cannot_recreate_member(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from sase.monitor import reconcile
    from sase.monitor.store import read_monitor_marker
    from ._fixtures import make_starter_agent

    path = Path(
        make_starter_agent(
            "proj",
            TIMESTAMP,
            "acme--mon",
            agent_session="acme",
            agent_session_role="monitor",
            monitor_id=MONITOR_ID,
            monitor_state="running",
            monitor_command="true",
            pid=DEAD_PID,
        )
    )
    record = read_monitor_marker("proj", str(path))
    assert record

    def remove_after_read(directory: str) -> OutputCapture:
        shutil.rmtree(directory)
        return OutputCapture()

    monkeypatch.setattr(reconcile, "_capture_existing_output", remove_after_read)
    reconcile.reconcile_dead_supervisor(record, get_monitor=read_monitor_marker)
    assert not path.exists()


def test_late_stop_cannot_replace_success(tmp_path: Path) -> None:
    path = seed_monitor(tmp_path)
    row = get_proc(MONITOR_ID)
    assert row and row.status == "settling"
    result = stop_named_proc(row)
    assert result.status == "success" and result.exit_code == 0
    assert not result.stop_requested_at
    assert json.loads((path / "done.json").read_text())["monitor_state"] == "completed"


def test_racing_stop_request_preserves_frozen_success(tmp_path: Path) -> None:
    from sase.procs.models import ProcStopRequest
    from sase.procs.store import request_proc_stop
    from ._ghost_fixtures import NOW

    path = seed_monitor(tmp_path)
    request_proc_stop(ProcStopRequest(MONITOR_ID, "cleanup", NOW, "stop"))
    _reconcile()
    proc = get_proc(MONITOR_ID)
    assert proc and proc.status == "success"
    assert proc.exit_code == 0 and proc.result["termination_reason"] == "success"
    assert json.loads((path / "done.json").read_text())["monitor_state"] == "completed"


def test_live_evidence_beats_checkpoint_cache(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = seed_monitor(tmp_path)
    marker = path / "agent_meta.json"
    cached = json.loads(marker.read_text())
    current = {
        **cached,
        "monitor_followup_outcome": "launched",
        "monitor_followup_agent": "acme--2",
    }
    marker.write_text(json.dumps(current))
    state: dict[str, Any] = {
        "proc_id": MONITOR_ID,
        "artifacts_dir": str(path),
        "monitor_meta": {**cached, "monitor_followup_agent": "stale"},
    }
    monkeypatch.setattr(
        followup, "settle_claim_and_followup", Mock(side_effect=AssertionError)
    )
    followup.settle_monitor_followup(state)
    assert state["followup_outcome"] == "launched"
    assert (
        json.loads((path / "done.json").read_text())["monitor_followup_agent"]
        == "acme--2"
    )


@pytest.mark.parametrize("outcome", ["launched", "hijacked", "host-completed"])
def test_orphan_keeps_recorded_outcome(tmp_path: Path, outcome: str) -> None:
    state: dict[str, Any] = {
        "proc_id": MONITOR_ID,
        "artifacts_dir": str(tmp_path / "absent"),
        "monitor_meta": {"monitor_id": MONITOR_ID, "monitor_followup_outcome": outcome},
    }
    followup.settle_monitor_followup(state)
    assert state["followup_outcome"] == outcome
    assert not (tmp_path / "absent").exists()


def test_replacement_during_evidence_wait_is_untouched(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = seed_monitor(tmp_path)

    def replace(*args: Any, **kwargs: Any) -> FollowupLaunchEvidence:
        shutil.rmtree(path)
        path.mkdir()
        (path / "agent_meta.json").write_text('{"monitor_id":"different"}')
        return FollowupLaunchEvidence("none")

    monkeypatch.setattr(followup, "await_followup_launch_evidence", replace)
    monkeypatch.setattr(
        followup, "settle_claim_and_followup", Mock(side_effect=AssertionError)
    )
    _assert_finished()
    assert {p.name: p.read_text() for p in path.iterdir()} == {
        "agent_meta.json": '{"monitor_id":"different"}'
    }
