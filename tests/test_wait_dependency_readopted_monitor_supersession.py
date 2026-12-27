"""Readopted-monitor supersession for session waits.

A failed agent turn that staged a monitor, was held, then readopted, stays
``failed`` on disk. When the readopted monitor finishes ``completed`` with
exit 0 and no follow-up owed, a session wait succeeds while the exact turn
still reports failure.
"""

from __future__ import annotations

import json
import time
import uuid
from pathlib import Path

from sase.core.wait_dependency_resolution import (
    build_wait_dependency_index,
    dependency_resolution_status,
)
from tests._agent_names_fixtures import make_agent
from tests._axe_chop_wait_checks_helpers import make_waiting_agent, run_wait_checks

SESSION = "lane"
PROJECT = "proj"
ROOT_TS = "20261220090000"
STARTER_TS = "20261220171046"
MON_TS = "20261220183134"
STAGED_ID = "aaaaaaaa-bbbb-4ccc-8ddd-eeeeeeeeeeee"


def _index(tmp_path: Path):
    return build_wait_dependency_index(
        PROJECT,
        projects_root=tmp_path / ".sase/projects",
    )


def _write_json(path: Path, payload: dict) -> None:
    path.write_text(json.dumps(payload), encoding="utf-8")


def _finished_done(artifact_dir: Path, *, outcome: str, finished_at: float) -> None:
    done_path = artifact_dir / "done.json"
    payload: dict = {"outcome": outcome, "finished_at": finished_at}
    if done_path.exists():
        try:
            existing = json.loads(done_path.read_text(encoding="utf-8"))
            if isinstance(existing, dict):
                payload = {**existing, **payload}
        except (OSError, ValueError):
            pass
    _write_json(done_path, payload)


def _write_monitor_terminal(
    artifact_dir: Path,
    *,
    monitor_id: str,
    state: str = "completed",
    exit_code: int | None = 0,
    settled: bool = True,
) -> None:
    meta_path = artifact_dir / "agent_meta.json"
    meta = json.loads(meta_path.read_text(encoding="utf-8"))
    meta.update(
        {
            "monitor_id": monitor_id,
            "monitor_state": state,
            "monitor_settled": settled,
        }
    )
    if exit_code is not None:
        meta["monitor_exit_code"] = exit_code
    elif "monitor_exit_code" in meta:
        del meta["monitor_exit_code"]
    # No follow-up, next action, or completion ref: the readopted monitor
    # finished with nothing owed.
    for key in (
        "monitor_followup_outcome",
        "monitor_followup_agent",
        "monitor_followup_error",
        "monitor_next_action",
        "monitor_completion_ref",
    ):
        meta.pop(key, None)
    _write_json(meta_path, meta)
    done_path = artifact_dir / "done.json"
    done: dict = {"outcome": "monitored", "monitor_state": state}
    if exit_code is not None:
        done["monitor_exit_code"] = exit_code
    if done_path.exists():
        try:
            existing = json.loads(done_path.read_text(encoding="utf-8"))
            if isinstance(existing, dict):
                # Keep only terminal monitor facts; drop any follow-up keys
                # so the fixture proves the no-follow-up path.
                for key in (
                    "monitor_followup_outcome",
                    "monitor_followup_agent",
                    "monitor_followup_error",
                    "monitor_next_action",
                    "monitor_completion_ref",
                ):
                    existing.pop(key, None)
                done = {**existing, **done}
        except (OSError, ValueError):
            pass
    _write_json(done_path, done)


def _write_readopted_evidence(
    starter_dir: Path,
    member_dir: Path,
    *,
    monitor_id: str = "qvdaxehx0rj2",
    stage_created_at: str = "2026-12-20T17:10:00Z",
    adopted_at: str = "2026-12-20T18:31:34Z",
    response_partial: bool = False,
    response_present: bool = True,
) -> None:
    staged = {
        "schema_version": 1,
        "staged_id": STAGED_ID,
        "kind": "monitor",
        "created_at": stage_created_at,
        "payload": {
            "monitor_id": monitor_id,
            "member_artifacts_dir": str(member_dir),
            "starter": {"artifacts_dir": str(starter_dir)},
        },
        "successor_workspace": "inherit",
        "carry_allowed": True,
        "dirty_obligations_at_stage": [],
    }
    _write_json(starter_dir / ".sase_handoff_staged.json", staged)
    receipt = {
        "staged_id": STAGED_ID,
        "adopted_at": adopted_at,
        "outcome": "adopted",
        "refs": {
            "staged_id": STAGED_ID,
            "monitor_id": monitor_id,
            "member_artifacts_dir": str(member_dir),
        },
    }
    _write_json(starter_dir / ".sase_handoff_adopted.json", receipt)
    response_path = starter_dir / ".sase_handoff_response.json"
    if response_present:
        payload: dict = {
            "schema_version": 1,
            "staged_id": STAGED_ID,
            "response": "starter reply",
        }
        if response_partial:
            payload["partial"] = True
        _write_json(response_path, payload)
    elif response_path.exists():
        response_path.unlink()


def _readopted_shape(
    tmp_path: Path,
    *,
    starter_suffix: str = "--1",
    starter_parent: str = ROOT_TS,
    monitor_suffix: str = "--mon-0",
    starter_outcome: str = "failed",
    monitor_state: str = "completed",
    monitor_exit: int | None = 0,
    monitor_settled: bool = True,
) -> tuple[Path, Path, Path]:
    root = make_agent(
        tmp_path,
        PROJECT,
        ROOT_TS,
        f"{SESSION}--plan",
        workflow_name=SESSION,
        agent_session=SESSION,
        role_suffix="--plan",
        done=True,
        outcome="completed",
    )
    starter = make_agent(
        tmp_path,
        PROJECT,
        STARTER_TS,
        f"{SESSION}{starter_suffix}",
        workflow_name=SESSION,
        agent_session=SESSION,
        role_suffix=starter_suffix,
        parent_timestamp=starter_parent,
        done=True,
        outcome=starter_outcome,
    )
    # The starter failed after staging; the done marker must carry a Unix
    # finished_at between stage creation and adoption.
    _finished_done(starter, outcome=starter_outcome, finished_at=1797787800.0)
    monitor = make_agent(
        tmp_path,
        PROJECT,
        MON_TS,
        f"{SESSION}{monitor_suffix}",
        workflow_name=SESSION,
        agent_session=SESSION,
        role_suffix=monitor_suffix,
        parent_timestamp=STARTER_TS,
    )
    meta_path = monitor / "agent_meta.json"
    meta = json.loads(meta_path.read_text(encoding="utf-8"))
    meta.update(
        {
            "agent_session_role": "monitor",
            "monitor_id": "qvdaxehx0rj2",
            "monitor_state": monitor_state,
            "monitor_settled": monitor_settled,
            "parent_timestamp": STARTER_TS,
        }
    )
    if monitor_exit is not None:
        meta["monitor_exit_code"] = monitor_exit
    _write_json(meta_path, meta)
    _write_monitor_terminal(
        monitor,
        monitor_id="qvdaxehx0rj2",
        state=monitor_state,
        exit_code=monitor_exit,
        settled=monitor_settled,
    )
    _write_readopted_evidence(starter, monitor)
    return root, starter, monitor


def test_readopted_monitor_releases_session_wait(tmp_path: Path) -> None:
    _readopted_shape(tmp_path)
    index = _index(tmp_path)
    status = dependency_resolution_status(index, [SESSION])
    assert status.resolved
    assert index.terminal_blocking_artifacts_for_name(SESSION) == ()
    session = index.agent_session_candidate(SESSION)
    assert session is not None
    assert session.is_resolved


def test_a_starter_healed_after_an_update_releases_only_its_session(
    tmp_path: Path,
) -> None:
    """The healer marks the starter ``readopted``, which parks no wait."""
    _, starter, _ = _readopted_shape(tmp_path)
    done_path = starter / "done.json"
    done = json.loads(done_path.read_text(encoding="utf-8"))
    _write_json(done_path, {**done, "recovery": {"state": "readopted"}})

    index = _index(tmp_path)

    assert dependency_resolution_status(index, [SESSION]).resolved
    # The exact turn did fail, and a wait on it keeps saying so.
    assert not dependency_resolution_status(index, [f"{SESSION}--1"]).resolved
    assert index.terminal_blocking_artifacts_for_name(f"{SESSION}--1")


def test_readopted_failed_root_releases_session_wait(tmp_path: Path) -> None:
    root = make_agent(
        tmp_path,
        PROJECT,
        ROOT_TS,
        f"{SESSION}--plan",
        workflow_name=SESSION,
        agent_session=SESSION,
        role_suffix="--plan",
        done=True,
        outcome="failed",
    )
    _finished_done(root, outcome="failed", finished_at=1797787800.0)
    monitor = make_agent(
        tmp_path,
        PROJECT,
        MON_TS,
        f"{SESSION}--mon-0",
        workflow_name=SESSION,
        agent_session=SESSION,
        role_suffix="--mon-0",
        parent_timestamp=ROOT_TS,
    )
    meta_path = monitor / "agent_meta.json"
    meta = json.loads(meta_path.read_text(encoding="utf-8"))
    meta.update(
        {
            "agent_session_role": "monitor",
            "monitor_id": "qvdaxehx0rj2",
            "monitor_state": "completed",
            "monitor_settled": True,
            "monitor_exit_code": 0,
            "parent_timestamp": ROOT_TS,
        }
    )
    _write_json(meta_path, meta)
    _write_monitor_terminal(monitor, monitor_id="qvdaxehx0rj2")
    _write_readopted_evidence(root, monitor)
    index = _index(tmp_path)
    assert dependency_resolution_status(index, [SESSION]).resolved


def test_readopted_ready_json_for_waiter(tmp_path: Path, monkeypatch) -> None:
    waiter_dir = make_waiting_agent(tmp_path, SESSION)
    _readopted_shape(tmp_path)
    run_wait_checks(tmp_path, monkeypatch)
    assert (waiter_dir / "ready.json").exists()


def test_readopted_still_blocked_without_receipt(tmp_path: Path) -> None:
    _, starter, _ = _readopted_shape(tmp_path)
    (starter / ".sase_handoff_adopted.json").unlink()
    (starter / ".sase_handoff_response.json").unlink(missing_ok=True)
    index = _index(tmp_path)
    assert not dependency_resolution_status(index, [SESSION]).resolved


def test_readopted_still_blocked_when_monitor_failed(tmp_path: Path) -> None:
    _readopted_shape(tmp_path, monitor_state="failed", monitor_exit=1)
    index = _index(tmp_path)
    assert not dependency_resolution_status(index, [SESSION]).resolved


def test_readopted_still_blocked_on_partial_response(tmp_path: Path) -> None:
    _, starter, monitor = _readopted_shape(tmp_path)
    _write_readopted_evidence(starter, monitor, response_partial=True)
    index = _index(tmp_path)
    assert not dependency_resolution_status(index, [SESSION]).resolved


def test_readopted_late_receipt_releases_on_refresh(tmp_path: Path) -> None:
    _, starter, monitor = _readopted_shape(tmp_path)
    receipt_path = starter / ".sase_handoff_adopted.json"
    receipt = json.loads(receipt_path.read_text(encoding="utf-8"))
    receipt_path.unlink()
    assert not _index(tmp_path).agent_session_candidate(SESSION).is_resolved
    _write_json(receipt_path, receipt)
    assert _index(tmp_path).agent_session_candidate(SESSION).is_resolved


def test_readopted_cli_session_succeeds_exact_still_fails(
    tmp_path: Path, monkeypatch
) -> None:
    import argparse

    from sase.agents.cli_wait import handle_agents_wait
    from sase.core.agent_scan_facade import scan_agent_artifacts
    from sase.agent.wait_watch import wait_scan_options

    monkeypatch.setenv("SASE_HOME", str(tmp_path / ".sase"))
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: tmp_path))

    _, starter, _ = _readopted_shape(tmp_path)
    projects_root = tmp_path / ".sase" / "projects"

    def provider():
        return scan_agent_artifacts(
            projects_root, wait_scan_options(project_name=PROJECT)
        )

    session_args = argparse.Namespace(
        names=[SESSION],
        all=False,
        project=PROJECT,
        json=True,
        quiet=True,
        wait_blocked=False,
        interval="0.1",
        timeout="5",
        target=None,
    )
    rc = handle_agents_wait(
        session_args,
        projects_root=projects_root,
        snapshot_provider=provider,
        install_signal_handlers=False,
    )
    assert rc == 0
    # The failed starter stays failed on disk.
    starter_done = json.loads((starter / "done.json").read_text(encoding="utf-8"))
    assert starter_done.get("outcome") == "failed"

    starter_name = json.loads(
        (starter / "agent_meta.json").read_text(encoding="utf-8")
    ).get("name")
    assert starter_name
    turn_args = argparse.Namespace(
        names=[starter_name],
        all=False,
        project=PROJECT,
        json=True,
        quiet=True,
        wait_blocked=False,
        interval="0.1",
        timeout="2",
        target="turn",
    )
    rc_turn = handle_agents_wait(
        turn_args,
        projects_root=projects_root,
        snapshot_provider=provider,
        install_signal_handlers=False,
    )
    assert rc_turn == 1
