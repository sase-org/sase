"""Collector tests over fixture artifact directories."""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from sase.agent.handoff_inflight import HANDOFF_INFLIGHT_MARKER
from sase.agent.pending_handoff import PENDING_HANDOFF_MARKERS
from sase.bead.stranded import load_stranded_report
from sase.bead.stranded_facts import collect_issue_titles, collect_stranded_work_input
from sase.core.agent_scan_wire import DoneMarkerWire
from sase.core.agent_scan_wire_agent_session_turn import AgentSessionTurnWire
from sase.core.paths import sase_projects_dir
from sase.core.stranded_work_facade import StrandedWorkReport, reduce_stranded_work
from tests._agent_names_fixtures import DEAD_PID
from tests._monitor_wait_dependency_helpers import (
    live_receiver_process,
    write_receiver_launch_receipt,
)
from tests._stranded_collector_helpers import (
    PROJECT,
    bead_facts,
    child_plan,
    epic,
    phase,
    record,
    task,
    wire_collector,
    write_submission,
)

_NOW = 1_700_000_000.0
_PID = os.getpid()


def _dir(tmp_path: Path, name: str) -> Path:
    path = tmp_path / "artifacts" / name
    path.mkdir(parents=True)
    return path


def test_keep_chain_records_declared_keep(monkeypatch, tmp_path: Path) -> None:
    artifact = _dir(tmp_path, "sase-1n6.2")
    write_submission(artifact, "keep")
    wire_collector(
        monkeypatch,
        tmp_path,
        [phase("sase-1n6.2", assignee="sase-1n6.2")],
        [
            record(
                artifact,
                name="sase-1n6.2",
                session="sase-1n6.2",
                done=DoneMarkerWire(outcome="completed", finished_at=_NOW - 3600),
            )
        ],
    )
    payload = collect_stranded_work_input(PROJECT, now=_NOW)
    member = bead_facts(payload, "sase-1n6.2")["members"][0]
    assert member["lifecycle"] == "done"
    assert member["declared_bead_action"] == "keep"
    assert member["process_live"] is False


def test_unclosed_turn_has_no_declared_action(monkeypatch, tmp_path: Path) -> None:
    artifact = _dir(tmp_path, "sase-1.2")
    wire_collector(
        monkeypatch,
        tmp_path,
        [phase("sase-1.2", assignee="sase-1.2")],
        [
            record(
                artifact,
                name="sase-1.2",
                session="sase-1.2",
                done=DoneMarkerWire(outcome="completed", finished_at=_NOW - 10),
            )
        ],
    )
    member = bead_facts(collect_stranded_work_input(PROJECT, now=_NOW), "sase-1.2")[
        "members"
    ][0]
    assert member["declared_bead_action"] is None
    assert member["lifecycle"] == "done"


def test_both_agent_members_keep_their_own_declared_action(
    monkeypatch, tmp_path: Path
) -> None:
    planner_dir = _dir(tmp_path, "sase-1zk.8--plan")
    coder_dir = _dir(tmp_path, "sase-1zk.8--code")
    write_submission(planner_dir, "close")
    write_submission(coder_dir, "keep")
    wire_collector(
        monkeypatch,
        tmp_path,
        [phase("sase-1zk.8", assignee="sase-1zk.8")],
        [
            record(
                planner_dir,
                name="sase-1zk.8--plan",
                session="sase-1zk.8",
                timestamp="20261022120000",
                done=DoneMarkerWire(outcome="completed", finished_at=_NOW - 3600),
            ),
            record(
                coder_dir,
                name="sase-1zk.8--code",
                session="sase-1zk.8",
                timestamp="20261022120100",
                done=DoneMarkerWire(outcome="completed", finished_at=_NOW - 3600),
            ),
        ],
    )
    members = bead_facts(collect_stranded_work_input(PROJECT, now=_NOW), "sase-1zk.8")[
        "members"
    ]
    by_name = {member["name"]: member for member in members}
    assert by_name["sase-1zk.8--plan"]["declared_bead_action"] == "close"
    assert by_name["sase-1zk.8--code"]["declared_bead_action"] == "keep"


def test_root_mirror_tie_reports_coder_keep_end_to_end(
    monkeypatch, tmp_path: Path
) -> None:
    import json

    from sase.axe.run_agent_exec_finalize import _root_done_marker
    from sase.core.stranded_work_facade import reduce_stranded_work

    planner_dir = _dir(tmp_path, "sase-1zk.8--plan")
    coder_dir = _dir(tmp_path, "sase-1zk.8--code")
    (planner_dir / "agent_meta.json").write_text(
        json.dumps({"name": "sase-1zk.8--plan"}), encoding="utf-8"
    )
    coder_done = {
        "name": "sase-1zk.8--code",
        "finished_at": _NOW - 3600,
        "outcome": "completed",
    }
    root_done = _root_done_marker(str(planner_dir), dict(coder_done))
    assert root_done["finished_at"] == coder_done["finished_at"]
    write_submission(coder_dir, "keep")
    wire_collector(
        monkeypatch,
        tmp_path,
        [phase("sase-1zk.8", assignee="sase-1zk.8")],
        [
            record(
                planner_dir,
                name="sase-1zk.8--plan",
                session="sase-1zk.8",
                timestamp="20261022120000",
                run_started_at="2026-10-22T12:00:00-04:00",
                done=DoneMarkerWire(
                    outcome="completed", finished_at=root_done["finished_at"]
                ),
            ),
            record(
                coder_dir,
                name="sase-1zk.8--code",
                session="sase-1zk.8",
                timestamp="20261022120100",
                run_started_at="2026-10-22T12:01:00-04:00",
                done=DoneMarkerWire(
                    outcome="completed", finished_at=coder_done["finished_at"]
                ),
            ),
        ],
    )
    payload = collect_stranded_work_input(PROJECT, now=_NOW)
    report = reduce_stranded_work(payload)
    verdict = next(item for item in report.verdicts if item.bead_id == "sase-1zk.8")
    assert verdict.state == "stranded"
    assert verdict.reason == "kept"
    assert verdict.last_turn == "sase-1zk.8--code"
    assert verdict.last_turn_artifact_dir == str(coder_dir)


def test_failed_and_stopped_lifecycles(monkeypatch, tmp_path: Path) -> None:
    failed_dir = _dir(tmp_path, "failed")
    stopped_dir = _dir(tmp_path, "stopped")
    wire_collector(
        monkeypatch,
        tmp_path,
        [
            phase("sase-1.2", assignee="sase-1.2"),
            phase("sase-1.3", assignee="sase-1.3"),
        ],
        [
            record(
                failed_dir,
                name="sase-1.2",
                session="sase-1.2",
                done=DoneMarkerWire(outcome="failed", finished_at=_NOW - 10),
            ),
            record(
                stopped_dir,
                name="sase-1.3",
                session="sase-1.3",
                done=DoneMarkerWire(
                    outcome="completed",
                    repeat_stopped=True,
                    finished_at=_NOW - 10,
                ),
            ),
        ],
    )
    payload = collect_stranded_work_input(PROJECT, now=_NOW)
    assert bead_facts(payload, "sase-1.2")["members"][0]["lifecycle"] == "failed"
    assert bead_facts(payload, "sase-1.3")["members"][0]["lifecycle"] == "stopped"


def test_declared_close_while_bead_still_open(monkeypatch, tmp_path: Path) -> None:
    artifact = _dir(tmp_path, "sase-1.2")
    write_submission(artifact, "close")
    wire_collector(
        monkeypatch,
        tmp_path,
        [phase("sase-1.2", assignee="sase-1.2")],
        [
            record(
                artifact,
                name="sase-1.2",
                session="sase-1.2",
                done=DoneMarkerWire(outcome="completed", finished_at=_NOW - 10),
            )
        ],
    )
    member = bead_facts(collect_stranded_work_input(PROJECT, now=_NOW), "sase-1.2")[
        "members"
    ][0]
    assert member["declared_bead_action"] == "close"


def test_dismissed_session_is_still_collected(monkeypatch, tmp_path: Path) -> None:
    artifact = _dir(tmp_path, "sase-1.2")
    write_submission(artifact, "keep")
    wire_collector(
        monkeypatch,
        tmp_path,
        [phase("sase-1.2", assignee="sase-1.2")],
        [
            record(
                artifact,
                name="sase-1.2",
                session="sase-1.2",
                hidden=True,
                done=DoneMarkerWire(outcome="completed", finished_at=_NOW - 10),
            )
        ],
    )
    bead = bead_facts(collect_stranded_work_input(PROJECT, now=_NOW), "sase-1.2")
    assert len(bead["members"]) == 1
    assert bead["members"][0]["declared_bead_action"] == "keep"


def test_remote_non_terminal_member_is_live_owner(monkeypatch, tmp_path: Path) -> None:
    artifact = _dir(tmp_path, "sase-1.2")
    wire_collector(
        monkeypatch,
        tmp_path,
        [phase("sase-1.2", assignee="sase-1.2")],
        [
            record(
                artifact,
                name="sase-1.2",
                session="sase-1.2",
                run_started_at="2026-10-22T12:00:00-04:00",
                source_machine="apollo",
            )
        ],
    )
    member = bead_facts(collect_stranded_work_input(PROJECT, now=_NOW), "sase-1.2")[
        "members"
    ][0]
    assert member["remote"] is True
    assert member["lifecycle"] == "running"
    assert member["process_live"] is False


@pytest.mark.parametrize("marker", PENDING_HANDOFF_MARKERS)
def test_pending_handoff_marker_owns_the_bead(
    monkeypatch, tmp_path: Path, marker: str
) -> None:
    artifact = _dir(tmp_path, f"sase-1.2-{marker}")
    (artifact / marker).write_text("", encoding="utf-8")
    wire_collector(
        monkeypatch,
        tmp_path,
        [phase("sase-1.2", assignee="sase-1.2")],
        [
            record(
                artifact,
                name="sase-1.2",
                session="sase-1.2",
                done=DoneMarkerWire(outcome="completed", finished_at=_NOW - 5),
            )
        ],
    )
    member = bead_facts(collect_stranded_work_input(PROJECT, now=_NOW), "sase-1.2")[
        "members"
    ][0]
    assert member["pending_handoff"] is not None
    assert member["lifecycle"] == "done"


def test_handoff_inflight_marker_is_collected(monkeypatch, tmp_path: Path) -> None:
    artifact = _dir(tmp_path, "sase-1.2")
    (artifact / HANDOFF_INFLIGHT_MARKER).write_text("{}", encoding="utf-8")
    wire_collector(
        monkeypatch,
        tmp_path,
        [phase("sase-1.2", assignee="sase-1.2")],
        [record(artifact, name="sase-1.2", session="sase-1.2", pid=_PID)],
    )
    member = bead_facts(collect_stranded_work_input(PROJECT, now=_NOW), "sase-1.2")[
        "members"
    ][0]
    assert member["handoff_inflight"] is True


def test_plan_root_shares_the_session(monkeypatch, tmp_path: Path) -> None:
    artifact = _dir(tmp_path, "sase-1.2--plan")
    wire_collector(
        monkeypatch,
        tmp_path,
        [phase("sase-1.2", assignee="sase-1.2")],
        [
            record(
                artifact,
                name="sase-1.2--plan",
                session="sase-1.2",
                plan=True,
                pid=_PID,
            )
        ],
    )
    members = bead_facts(collect_stranded_work_input(PROJECT, now=_NOW), "sase-1.2")[
        "members"
    ]
    assert members[0]["name"] == "sase-1.2--plan"
    assert members[0]["process_live"] is True


def test_fork_assignee_matches_record_name(monkeypatch, tmp_path: Path) -> None:
    artifact = _dir(tmp_path, "forked")
    wire_collector(
        monkeypatch,
        tmp_path,
        [phase("sase-1.2", assignee="forked")],
        [record(artifact, name="forked", session="sase-1.2", pid=_PID)],
    )
    bead = bead_facts(collect_stranded_work_input(PROJECT, now=_NOW), "sase-1.2")
    assert bead["assignee"] == "forked"
    assert bead["members"][0]["name"] == "forked"
    assert bead["members"][0]["process_live"] is True


def test_child_epic_is_candidate_context_for_the_phase(
    monkeypatch, tmp_path: Path
) -> None:
    parent_dir = _dir(tmp_path, "sase-1.2")
    child_dir = _dir(tmp_path, "sase-1.2.1")
    write_submission(parent_dir, "keep")
    wire_collector(
        monkeypatch,
        tmp_path,
        [
            phase("sase-1.2", assignee="sase-1.2"),
            epic("sase-1.2.1", assignee="sase-1.2.1", parent_id="sase-1.2"),
        ],
        [
            record(
                parent_dir,
                name="sase-1.2",
                session="sase-1.2",
                done=DoneMarkerWire(outcome="completed", finished_at=_NOW - 100),
            ),
            record(
                child_dir,
                name="sase-1.2.1",
                session="sase-1.2.1",
                pid=_PID,
                run_started_at="2026-10-22T12:00:00-04:00",
            ),
        ],
    )
    payload = collect_stranded_work_input(PROJECT, now=_NOW)
    parent = bead_facts(payload, "sase-1.2")
    child = bead_facts(payload, "sase-1.2.1")
    assert parent["kind"] == "phase"
    assert parent["candidate"] is True
    assert child["kind"] == "epic"
    assert child["candidate"] is True
    assert child["parent_id"] == "sase-1.2"
    assert child["members"][0]["process_live"] is True


def test_closed_child_plan_is_context_not_candidate(
    monkeypatch, tmp_path: Path
) -> None:
    artifact = _dir(tmp_path, "sase-1.2")
    wire_collector(
        monkeypatch,
        tmp_path,
        [
            phase("sase-1.2", assignee="sase-1.2"),
            child_plan(
                "sase-1.2.1",
                parent_id="sase-1.2",
                closed_at="20261022130000",
            ),
        ],
        [
            record(
                artifact,
                name="sase-1.2",
                session="sase-1.2",
                done=DoneMarkerWire(outcome="completed", finished_at=_NOW - 10),
            )
        ],
    )
    payload = collect_stranded_work_input(PROJECT, now=_NOW)
    child = bead_facts(payload, "sase-1.2.1")
    assert child["candidate"] is False
    assert child["kind"] == "plan"
    assert child["closed_at"] is not None
    assert child["members"] == []


def test_in_progress_task_beads_are_candidates(monkeypatch, tmp_path: Path) -> None:
    artifact = _dir(tmp_path, "sase-9")
    wire_collector(
        monkeypatch,
        tmp_path,
        [task("sase-9", assignee="sase-9")],
        [
            record(
                artifact,
                name="sase-9",
                session="sase-9",
                done=DoneMarkerWire(outcome="completed", finished_at=_NOW - 10),
            )
        ],
    )
    bead = bead_facts(collect_stranded_work_input(PROJECT, now=_NOW), "sase-9")
    assert bead["kind"] == "task"
    assert bead["candidate"] is True
    titles = collect_issue_titles(PROJECT)
    assert titles["sase-9"] == "Task"


def test_missing_index_marks_records_unavailable(monkeypatch, tmp_path: Path) -> None:
    wire_collector(
        monkeypatch,
        tmp_path,
        [phase("sase-1.2", assignee="sase-1.2")],
        [],
    )
    monkeypatch.setattr(
        "sase.bead._stranded_facts_snapshot.default_agent_artifact_index_path",
        lambda: tmp_path / "missing.sqlite",
    )
    bead = bead_facts(collect_stranded_work_input(PROJECT, now=_NOW), "sase-1.2")
    assert bead["records_available"] is False
    assert bead["members"] == []


def test_load_stranded_report_fail_open(monkeypatch, tmp_path: Path) -> None:
    wire_collector(
        monkeypatch,
        tmp_path,
        [phase("sase-1.2", assignee="sase-1.2")],
        [],
    )

    def boom(_facts: object) -> StrandedWorkReport:
        raise RuntimeError("reducer down")

    monkeypatch.setattr("sase.bead.stranded.reduce_stranded_work", boom)
    report = load_stranded_report(PROJECT, now=_NOW)
    assert report.generated_at == _NOW
    assert report.report.verdicts == ()
    assert report.titles == {}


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
            finished_at=_NOW - 3600,
            agent_session_turn=turn,
        ),
    )


def test_live_monitor_followup_receipt_is_owned_handoff(
    monkeypatch, tmp_path: Path
) -> None:
    artifact = _dir(tmp_path, "sase-1.2--mon")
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
    payload = collect_stranded_work_input(PROJECT, now=_NOW)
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
    artifact = _dir(tmp_path, "sase-1.2--mon")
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
    payload = collect_stranded_work_input(PROJECT, now=_NOW)
    member = bead_facts(payload, "sase-1.2")["members"][0]
    assert member["handoff_inflight"] is not True
    verdict = next(
        item
        for item in reduce_stranded_work(payload).verdicts
        if item.bead_id == "sase-1.2"
    )
    assert verdict.state == "stranded"


def test_remote_monitor_skips_receipt_probes(monkeypatch, tmp_path: Path) -> None:
    artifact = _dir(tmp_path, "sase-1.2--mon")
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
        payload = collect_stranded_work_input(PROJECT, now=_NOW)
    member = bead_facts(payload, "sase-1.2")["members"][0]
    assert member["handoff_inflight"] is not True
    assert member["remote"] is True


def test_existing_handoff_inflight_marker_survives_dead_receipt(
    monkeypatch, tmp_path: Path
) -> None:
    artifact = _dir(tmp_path, "sase-1.2--mon")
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
    member = bead_facts(collect_stranded_work_input(PROJECT, now=_NOW), "sase-1.2")[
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
        json.dumps({"outcome": "completed", "finished_at": _NOW - 10}),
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
    payload = collect_stranded_work_input(PROJECT, now=_NOW)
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
            collect_stranded_work_input(PROJECT, now=_NOW), "sase-1.2"
        )["members"]
    ]
    assert _FOLLOWUP not in names


def test_indexed_successor_skips_receipt_refresh(monkeypatch, tmp_path: Path) -> None:
    monitor_dir = _dir(tmp_path, "sase-1.2--mon")
    successor_dir = _dir(tmp_path, "sase-1.2--1")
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
                done=DoneMarkerWire(outcome="completed", finished_at=_NOW - 10),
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
        members = bead_facts(
            collect_stranded_work_input(PROJECT, now=_NOW), "sase-1.2"
        )["members"]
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
            collect_stranded_work_input(PROJECT, now=_NOW), "sase-1.2"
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
            collect_stranded_work_input(PROJECT, now=_NOW), "sase-1.2"
        )["members"]
    ]
    assert _FOLLOWUP not in names
