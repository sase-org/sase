"""Collector tests for monitor follow-up receipts and published receivers."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from sase.agent.handoff_inflight import HANDOFF_INFLIGHT_MARKER
from sase.bead.stranded_facts import collect_stranded_work_input
from sase.core.agent_scan_wire import DoneMarkerWire
from sase.core.agent_scan_wire_agent_session_turn import AgentSessionTurnWire
from sase.core.paths import sase_projects_dir
from sase.core.stranded_work_facade import reduce_stranded_work
from tests._agent_names_fixtures import DEAD_PID
from tests._monitor_wait_dependency_helpers import (
    live_receiver_process,
    write_receiver_launch_receipt,
)
from tests._stranded_collector_helpers import (
    NOW,
    PROJECT,
    bead_facts,
    make_artifact_dir,
    phase,
    record,
    wire_collector,
)

_FOLLOWUP = "sase-1.2--1"


def _monitor_turn(followup_agent: str = _FOLLOWUP) -> AgentSessionTurnWire:
    return AgentSessionTurnWire(
        kind="monitor",
        state="timeout",
        followup_agent=followup_agent,
        followup_outcome="launched",
    )


def _monitor_record(
    artifact: Path,
    *,
    session: str = "sase-1.2",
    source_machine: str | None = None,
) -> object:
    turn = _monitor_turn()
    return record(
        artifact,
        name="sase-1.2--mon",
        session=session,
        turn_kind="monitor",
        source_machine=source_machine,
        agent_session_turn=turn,
        done=DoneMarkerWire(
            outcome="monitored",
            finished_at=NOW - 3600,
            agent_session_turn=turn,
        ),
    )


def test_live_monitor_followup_receipt_is_owned_handoff(
    monkeypatch, tmp_path: Path
) -> None:
    artifact = make_artifact_dir(tmp_path, "sase-1.2--mon")
    pid, token = live_receiver_process()
    write_receiver_launch_receipt(
        artifact,
        identity=_FOLLOWUP,
        pid=pid,
        process_identity=token,
    )
    wire_collector(
        monkeypatch,
        tmp_path,
        [phase("sase-1.2", assignee="sase-1.2")],
        [_monitor_record(artifact)],
    )
    payload = collect_stranded_work_input(PROJECT, now=NOW)
    member = bead_facts(payload, "sase-1.2")["members"][0]
    assert member["handoff_inflight"] is True
    verdict = next(
        item
        for item in reduce_stranded_work(payload).verdicts
        if item.bead_id == "sase-1.2"
    )
    assert verdict.state == "owned"
    assert verdict.reason == "handoff"


def test_dead_monitor_followup_receipt_is_stranded(monkeypatch, tmp_path: Path) -> None:
    artifact = make_artifact_dir(tmp_path, "sase-1.2--mon")
    write_receiver_launch_receipt(
        artifact,
        identity=_FOLLOWUP,
        pid=DEAD_PID,
        process_identity="boot:1",
    )
    wire_collector(
        monkeypatch,
        tmp_path,
        [phase("sase-1.2", assignee="sase-1.2")],
        [_monitor_record(artifact)],
    )
    payload = collect_stranded_work_input(PROJECT, now=NOW)
    member = bead_facts(payload, "sase-1.2")["members"][0]
    assert member["handoff_inflight"] is not True
    verdict = next(
        item
        for item in reduce_stranded_work(payload).verdicts
        if item.bead_id == "sase-1.2"
    )
    assert verdict.state == "stranded"


def test_remote_monitor_skips_receipt_probes(monkeypatch, tmp_path: Path) -> None:
    artifact = make_artifact_dir(tmp_path, "sase-1.2--mon")
    pid, token = live_receiver_process()
    write_receiver_launch_receipt(
        artifact,
        identity=_FOLLOWUP,
        pid=pid,
        process_identity=token,
    )
    wire_collector(
        monkeypatch,
        tmp_path,
        [phase("sase-1.2", assignee="sase-1.2")],
        [_monitor_record(artifact, source_machine="apollo")],
    )
    with pytest.MonkeyPatch.context() as nested:
        nested.setattr(
            "sase.monitor.delivery_receipts.receiver_launches_for_identity",
            lambda *_args, **_kwargs: (_ for _ in ()).throw(
                AssertionError("remote monitors must not probe receipts")
            ),
        )
        payload = collect_stranded_work_input(PROJECT, now=NOW)
    member = bead_facts(payload, "sase-1.2")["members"][0]
    assert member["handoff_inflight"] is not True
    assert member["remote"] is True


def test_existing_handoff_inflight_marker_survives_dead_receipt(
    monkeypatch, tmp_path: Path
) -> None:
    artifact = make_artifact_dir(tmp_path, "sase-1.2--mon")
    (artifact / HANDOFF_INFLIGHT_MARKER).write_text("{}", encoding="utf-8")
    write_receiver_launch_receipt(
        artifact,
        identity=_FOLLOWUP,
        pid=DEAD_PID,
        process_identity="boot:1",
    )
    wire_collector(
        monkeypatch,
        tmp_path,
        [phase("sase-1.2", assignee="sase-1.2")],
        [_monitor_record(artifact)],
    )
    member = bead_facts(collect_stranded_work_input(PROJECT, now=NOW), "sase-1.2")[
        "members"
    ][0]
    assert member["handoff_inflight"] is True


def test_published_receiver_joins_the_snapshot(monkeypatch, tmp_path: Path) -> None:
    monitor_dir = (
        sase_projects_dir() / PROJECT / "artifacts" / "ace-run" / "20261022120000"
    )
    receiver_dir = (
        sase_projects_dir() / PROJECT / "artifacts" / "ace-run" / "20261022120100"
    )
    monitor_dir.mkdir(parents=True)
    receiver_dir.mkdir(parents=True)
    (monitor_dir / "agent_meta.json").write_text(
        json.dumps(
            {
                "name": "sase-1.2--mon",
                "agent_session": "sase-1.2",
                "role_suffix": "--mon",
            }
        ),
        encoding="utf-8",
    )
    (receiver_dir / "agent_meta.json").write_text(
        json.dumps(
            {
                "name": _FOLLOWUP,
                "agent_session": "sase-1.2",
                "role_suffix": "--1",
            }
        ),
        encoding="utf-8",
    )
    (receiver_dir / "done.json").write_text(
        json.dumps({"outcome": "completed", "finished_at": NOW - 10}),
        encoding="utf-8",
    )
    write_receiver_launch_receipt(
        monitor_dir,
        identity=_FOLLOWUP,
        pid=DEAD_PID,
        process_identity="boot:1",
        receiver_artifacts_dir=str(receiver_dir),
    )
    wire_collector(
        monkeypatch,
        tmp_path,
        [phase("sase-1.2", assignee="sase-1.2")],
        [_monitor_record(monitor_dir)],
    )
    payload = collect_stranded_work_input(PROJECT, now=NOW)
    members = bead_facts(payload, "sase-1.2")["members"]
    names = [member["name"] for member in members]
    assert names.count(_FOLLOWUP) == 1
    followup = next(member for member in members if member["name"] == _FOLLOWUP)
    assert followup["lifecycle"] == "done"
    assert followup["artifact_dir"] == str(receiver_dir)


def test_published_receiver_wrong_session_is_ignored(
    monkeypatch, tmp_path: Path
) -> None:
    monitor_dir = (
        sase_projects_dir() / PROJECT / "artifacts" / "ace-run" / "20261022120000"
    )
    receiver_dir = (
        sase_projects_dir() / PROJECT / "artifacts" / "ace-run" / "20261022120100"
    )
    monitor_dir.mkdir(parents=True)
    receiver_dir.mkdir(parents=True)
    (receiver_dir / "agent_meta.json").write_text(
        json.dumps({"name": _FOLLOWUP, "agent_session": "other"}),
        encoding="utf-8",
    )
    write_receiver_launch_receipt(
        monitor_dir,
        identity=_FOLLOWUP,
        pid=DEAD_PID,
        process_identity="boot:1",
        receiver_artifacts_dir=str(receiver_dir),
    )
    wire_collector(
        monkeypatch,
        tmp_path,
        [phase("sase-1.2", assignee="sase-1.2")],
        [_monitor_record(monitor_dir)],
    )
    names = [
        member["name"]
        for member in bead_facts(
            collect_stranded_work_input(PROJECT, now=NOW), "sase-1.2"
        )["members"]
    ]
    assert _FOLLOWUP not in names


def test_indexed_successor_skips_receipt_refresh(monkeypatch, tmp_path: Path) -> None:
    monitor_dir = make_artifact_dir(tmp_path, "sase-1.2--mon")
    successor_dir = make_artifact_dir(tmp_path, "sase-1.2--1")
    write_receiver_launch_receipt(
        monitor_dir,
        identity=_FOLLOWUP,
        pid=DEAD_PID,
        process_identity="boot:1",
        receiver_artifacts_dir=str(successor_dir),
    )
    wire_collector(
        monkeypatch,
        tmp_path,
        [phase("sase-1.2", assignee="sase-1.2")],
        [
            _monitor_record(monitor_dir),
            record(
                successor_dir,
                name=_FOLLOWUP,
                session="sase-1.2",
                timestamp="20261022120100",
                done=DoneMarkerWire(outcome="completed", finished_at=NOW - 10),
            ),
        ],
    )
    with pytest.MonkeyPatch.context() as nested:
        nested.setattr(
            "sase.monitor.delivery_receipts.receiver_launches_for_identity",
            lambda *_args, **_kwargs: (_ for _ in ()).throw(
                AssertionError("indexed successor must not probe receipts")
            ),
        )
        members = bead_facts(collect_stranded_work_input(PROJECT, now=NOW), "sase-1.2")[
            "members"
        ]
    names = [member["name"] for member in members]
    assert names.count(_FOLLOWUP) == 1


def test_workflow_only_published_receiver_cannot_claim_ownership(
    monkeypatch, tmp_path: Path
) -> None:
    monitor_dir = (
        sase_projects_dir() / PROJECT / "artifacts" / "ace-run" / "20261022120000"
    )
    receiver_dir = (
        sase_projects_dir() / PROJECT / "artifacts" / "ace-run" / "20261022120100"
    )
    monitor_dir.mkdir(parents=True)
    receiver_dir.mkdir(parents=True)
    (receiver_dir / "agent_meta.json").write_text(
        json.dumps(
            {
                "name": _FOLLOWUP,
                "agent_session": "other",
                "workflow_name": "sase-1.2",
            }
        ),
        encoding="utf-8",
    )
    write_receiver_launch_receipt(
        monitor_dir,
        identity=_FOLLOWUP,
        pid=DEAD_PID,
        process_identity="boot:1",
        receiver_artifacts_dir=str(receiver_dir),
    )
    wire_collector(
        monkeypatch,
        tmp_path,
        [phase("sase-1.2", assignee="sase-1.2")],
        [_monitor_record(monitor_dir)],
    )
    names = [
        member["name"]
        for member in bead_facts(
            collect_stranded_work_input(PROJECT, now=NOW), "sase-1.2"
        )["members"]
    ]
    assert _FOLLOWUP not in names


def test_foreign_published_receiver_path_is_ignored(
    monkeypatch, tmp_path: Path
) -> None:
    monitor_dir = (
        sase_projects_dir() / PROJECT / "artifacts" / "ace-run" / "20261022120000"
    )
    foreign_dir = tmp_path / "foreign-receiver"
    foreign_dir.mkdir()
    (foreign_dir / "agent_meta.json").write_text(
        json.dumps({"name": _FOLLOWUP, "agent_session": "sase-1.2"}),
        encoding="utf-8",
    )
    monitor_dir.mkdir(parents=True)
    write_receiver_launch_receipt(
        monitor_dir,
        identity=_FOLLOWUP,
        pid=DEAD_PID,
        process_identity="boot:1",
        receiver_artifacts_dir=str(foreign_dir),
    )
    wire_collector(
        monkeypatch,
        tmp_path,
        [phase("sase-1.2", assignee="sase-1.2")],
        [_monitor_record(monitor_dir)],
    )
    names = [
        member["name"]
        for member in bead_facts(
            collect_stranded_work_input(PROJECT, now=NOW), "sase-1.2"
        )["members"]
    ]
    assert _FOLLOWUP not in names
