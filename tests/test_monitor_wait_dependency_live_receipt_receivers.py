"""Which receiver a follow-up receipt names decides whether it hides the monitor."""

from __future__ import annotations

import json
from pathlib import Path

from sase.core.wait_dependency_resolution import WaitDependencyIndex
from tests._agent_names_fixtures import make_agent
from tests._monitor_wait_dependency_helpers import (
    monitor_handoff_agent_session,
)
from tests._monitor_wait_dependency_live_receipt_helpers import (
    FOLLOWUP,
    build_index,
    failed_handoff,
    write_dead_receipt,
    write_live_receipt,
)


def _scan_member(index: WaitDependencyIndex, artifact_dir: Path) -> None:
    done_path = artifact_dir / "done.json"
    index.add_scan_record(
        artifact_dir,
        json.loads((artifact_dir / "agent_meta.json").read_text(encoding="utf-8")),
        project_name="proj",
        done_data=(
            json.loads(done_path.read_text(encoding="utf-8"))
            if done_path.exists()
            else None
        ),
    )


def test_waiter_self_exclusion_skips_the_receipt(tmp_path: Path) -> None:
    _root_dir, monitor_dir = failed_handoff(tmp_path)
    write_dead_receipt(monitor_dir)
    waiter = make_agent(
        tmp_path,
        "proj",
        "20260813090030",
        FOLLOWUP,
        workflow_name="waiter",
        agent_session="waiter",
    )
    index = build_index(tmp_path)
    assert index.terminal_blocking_artifacts_for_name("monitor-lane") == (
        index.artifacts_by_dir[str(monitor_dir)],
    )
    assert (
        index.terminal_blocking_artifacts_for_name(
            "monitor-lane",
            exclude_artifact_dir=waiter,
        )
        == ()
    )


def test_hood_cutoff_before_the_receiver_keeps_the_blocker(tmp_path: Path) -> None:
    root_dir, monitor_dir = failed_handoff(tmp_path)
    receiver_dir = tmp_path / ".sase/projects/proj/artifacts/ace-run" / "20260813090100"
    receiver_dir.mkdir(parents=True)
    (receiver_dir / "agent_meta.json").write_text(
        json.dumps(
            {
                "name": FOLLOWUP,
                "agent_session": "monitor-lane",
                "parent_timestamp": root_dir.name,
            }
        ),
        encoding="utf-8",
    )
    write_live_receipt(monitor_dir, receiver_artifacts_dir=str(receiver_dir))
    index = WaitDependencyIndex.empty()
    _scan_member(index, root_dir)
    _scan_member(index, monitor_dir)
    assert index.terminal_blocking_artifacts_for_hood(
        "monitor-lane",
        launched_at_or_before="20260813090030",
    ) == (index.artifacts_by_dir[str(monitor_dir)],)
    assert (
        index.terminal_blocking_artifacts_for_hood(
            "monitor-lane",
            launched_at_or_before="20260813090200",
        )
        == ()
    )


def test_stale_published_receiver_suppresses_alert(tmp_path: Path) -> None:
    root_dir, monitor_dir = failed_handoff(tmp_path)
    receiver_dir = tmp_path / ".sase/projects/proj/artifacts/ace-run" / "20260813090100"
    receiver_dir.mkdir(parents=True)
    (receiver_dir / "agent_meta.json").write_text(
        json.dumps(
            {
                "name": FOLLOWUP,
                "agent_session": "monitor-lane",
                "workflow_name": "monitor-lane",
                "parent_timestamp": root_dir.name,
            }
        ),
        encoding="utf-8",
    )
    write_dead_receipt(monitor_dir, receiver_artifacts_dir=str(receiver_dir))
    index = WaitDependencyIndex.empty()
    _scan_member(index, root_dir)
    _scan_member(index, monitor_dir)
    session = index.agent_session_candidate("monitor-lane")
    assert session is not None
    assert session.is_failed is False
    assert index.terminal_blocking_artifacts_for_name("monitor-lane") == ()


def test_stale_published_wrong_session_does_not_suppress(tmp_path: Path) -> None:
    root_dir, monitor_dir = failed_handoff(tmp_path)
    receiver_dir = tmp_path / ".sase/projects/proj/artifacts/ace-run" / "20260813090100"
    receiver_dir.mkdir(parents=True)
    (receiver_dir / "agent_meta.json").write_text(
        json.dumps(
            {
                "name": FOLLOWUP,
                "agent_session": "other",
                "parent_timestamp": root_dir.name,
            }
        ),
        encoding="utf-8",
    )
    write_dead_receipt(monitor_dir, receiver_artifacts_dir=str(receiver_dir))
    index = WaitDependencyIndex.empty()
    _scan_member(index, root_dir)
    _scan_member(index, monitor_dir)
    session = index.agent_session_candidate("monitor-lane")
    assert session is not None
    assert session.is_failed is True


def test_receiver_indexed_outside_the_entity_does_not_suppress(tmp_path: Path) -> None:
    _root_dir, monitor_dir = failed_handoff(tmp_path)
    make_agent(
        tmp_path,
        "proj",
        "20260813090100",
        FOLLOWUP,
        workflow_name="other",
        agent_session="other",
        role_suffix="--1",
    )
    write_live_receipt(
        monitor_dir,
        receiver_artifacts_dir=str(
            tmp_path / ".sase/projects/proj/artifacts/ace-run" / "20260813090100"
        ),
    )
    index = build_index(tmp_path)
    session = index.agent_session_candidate("monitor-lane")
    assert session is not None
    assert session.is_failed is True
    assert index.terminal_blocking_artifacts_for_name("monitor-lane") == (
        index.artifacts_by_dir[str(monitor_dir)],
    )


def test_indexed_failed_successor_is_the_blocker(tmp_path: Path) -> None:
    _root_dir, monitor_dir, successor = monitor_handoff_agent_session(
        tmp_path,
        successor_outcome="failed",
    )
    assert successor is not None
    write_live_receipt(monitor_dir)
    index = build_index(tmp_path)
    assert index.terminal_blocking_artifacts_for_name("monitor-lane") == (
        index.artifacts_by_dir[str(successor)],
    )
