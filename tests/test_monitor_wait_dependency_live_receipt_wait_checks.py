"""The wait_checks chop stays quiet while a receipted monitor follow-up boots."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from sase.notifications.store import load_notifications
from tests._agent_names_fixtures import DEAD_PID, make_agent
from tests._axe_chop_wait_checks_helpers import make_waiting_agent, run_wait_checks
from tests._monitor_wait_dependency_helpers import (
    agent_session_fork_source,
    identity_dep,
    update_meta,
    write_monitor_done,
)
from tests._monitor_wait_dependency_live_receipt_helpers import (
    FOLLOWUP,
    failed_handoff,
    write_dead_receipt,
    write_live_receipt,
)


def _failed_root_handoff(tmp_path: Path) -> tuple[Path, Path]:
    root_dir = make_agent(
        tmp_path,
        "proj",
        "20260813085800",
        "monitor-lane--plan",
        workflow_name="monitor-lane",
        agent_session="monitor-lane",
        role_suffix="--plan",
        done=True,
        outcome="failed",
    )
    monitor_dir = make_agent(
        tmp_path,
        "proj",
        "20260813090000",
        "monitor-lane--mon",
        workflow_name="monitor-lane",
        agent_session="monitor-lane",
        role_suffix="--mon",
        parent_timestamp=root_dir.name,
    )
    update_meta(
        monitor_dir,
        monitor_state="completed",
        monitor_followup_outcome="launched",
        monitor_followup_agent=FOLLOWUP,
    )
    write_monitor_done(
        monitor_dir,
        monitor_state="completed",
        followup_outcome="launched",
        followup_agent=FOLLOWUP,
    )
    return root_dir, monitor_dir


def test_session_root_wait_for_artifacts_stays_quiet_through_boot(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root_dir, monitor_dir = _failed_root_handoff(tmp_path)
    waiter = make_waiting_agent(
        tmp_path,
        wait_for_artifacts=[identity_dep(root_dir, name="monitor-lane")],
        suffix="20260813090200",
    )
    write_live_receipt(monitor_dir)
    run_wait_checks(tmp_path, monkeypatch)
    assert not (waiter / "ready.json").exists()
    assert load_notifications() == []

    successor = make_agent(
        tmp_path,
        "proj",
        "20260813090100",
        FOLLOWUP,
        workflow_name="monitor-lane",
        agent_session="monitor-lane",
        role_suffix="--1",
        parent_timestamp=root_dir.name,
    )
    run_wait_checks(tmp_path, monkeypatch)
    assert not (waiter / "ready.json").exists()
    assert load_notifications() == []

    (successor / "done.json").write_text(
        json.dumps({"outcome": "failed"}),
        encoding="utf-8",
    )
    run_wait_checks(tmp_path, monkeypatch)
    assert not (waiter / "ready.json").exists()
    notes = load_notifications()
    assert notes
    assert notes[0].action == "ExpireWaiters"


def test_session_root_without_proof_alerts_on_failed_root(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root_dir, _monitor_dir = _failed_root_handoff(tmp_path)
    waiter = make_waiting_agent(
        tmp_path,
        wait_for_artifacts=[identity_dep(root_dir, name="monitor-lane")],
        suffix="20260813090200",
    )
    run_wait_checks(tmp_path, monkeypatch)
    assert not (waiter / "ready.json").exists()
    notes = load_notifications()
    assert notes
    assert notes[0].action == "ExpireWaiters"


def test_direct_turn_target_keeps_the_failed_monitor(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _root_dir, monitor_dir = failed_handoff(tmp_path)
    write_live_receipt(monitor_dir)
    waiter = make_waiting_agent(
        tmp_path,
        wait_for_artifacts=[
            {
                **identity_dep(monitor_dir, name="monitor-lane--mon"),
                "target": "turn",
                "turn_name": "monitor-lane--mon",
            }
        ],
        suffix="20260813090200",
    )
    run_wait_checks(tmp_path, monkeypatch)
    assert not (waiter / "ready.json").exists()
    notes = load_notifications()
    assert notes
    assert notes[0].action == "ExpireWaiters"


def test_fork_waiter_does_not_write_ready_while_followup_boots(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root_dir, monitor_dir = failed_handoff(tmp_path)
    write_live_receipt(monitor_dir)
    waiter = make_waiting_agent(
        tmp_path,
        wait_for_fork_sources=[
            agent_session_fork_source(root_dir, name="monitor-lane")
        ],
        suffix="20260813090200",
    )
    run_wait_checks(tmp_path, monkeypatch)
    assert not (waiter / "ready.json").exists()
    assert load_notifications() == []


def test_wait_checks_reproduces_slow_bootstrap_incident(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _root_dir, monitor_dir = failed_handoff(tmp_path)
    bootstrap = make_agent(
        tmp_path,
        "proj",
        "20260813090100",
        FOLLOWUP,
        pid=DEAD_PID,
    )
    meta_path = bootstrap / "agent_meta.json"
    meta = json.loads(meta_path.read_text(encoding="utf-8"))
    meta.pop("name", None)
    meta.pop("agent_session", None)
    meta["pid"] = DEAD_PID
    meta_path.write_text(json.dumps(meta), encoding="utf-8")
    write_live_receipt(monitor_dir, receiver_artifacts_dir=str(bootstrap))
    waiter = make_waiting_agent(tmp_path, "monitor-lane", suffix="20260813090200")
    run_wait_checks(tmp_path, monkeypatch)
    assert not (waiter / "ready.json").exists()
    assert load_notifications() == []

    write_dead_receipt(monitor_dir, receiver_artifacts_dir=str(bootstrap))
    run_wait_checks(tmp_path, monkeypatch)
    notes = load_notifications()
    assert notes
    assert notes[0].action == "ExpireWaiters"
    assert notes[0].sender == "wait_checks"
