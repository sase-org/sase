"""Collector tests for declared bead actions and member lifecycles."""

from __future__ import annotations

from pathlib import Path

from sase.bead.stranded_facts import collect_stranded_work_input
from sase.core.agent_scan_wire import DoneMarkerWire
from tests._stranded_collector_helpers import (
    NOW,
    PROJECT,
    bead_facts,
    make_artifact_dir,
    phase,
    record,
    wire_collector,
    write_submission,
)


def test_keep_chain_records_declared_keep(monkeypatch, tmp_path: Path) -> None:
    artifact = make_artifact_dir(tmp_path, "sase-1n6.2")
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
                done=DoneMarkerWire(outcome="completed", finished_at=NOW - 3600),
            )
        ],
    )
    payload = collect_stranded_work_input(PROJECT, now=NOW)
    member = bead_facts(payload, "sase-1n6.2")["members"][0]
    assert member["lifecycle"] == "done"
    assert member["declared_bead_action"] == "keep"
    assert member["process_live"] is False


def test_unclosed_turn_has_no_declared_action(monkeypatch, tmp_path: Path) -> None:
    artifact = make_artifact_dir(tmp_path, "sase-1.2")
    wire_collector(
        monkeypatch,
        tmp_path,
        [phase("sase-1.2", assignee="sase-1.2")],
        [
            record(
                artifact,
                name="sase-1.2",
                session="sase-1.2",
                done=DoneMarkerWire(outcome="completed", finished_at=NOW - 10),
            )
        ],
    )
    member = bead_facts(collect_stranded_work_input(PROJECT, now=NOW), "sase-1.2")[
        "members"
    ][0]
    assert member["declared_bead_action"] is None
    assert member["lifecycle"] == "done"


def test_both_agent_members_keep_their_own_declared_action(
    monkeypatch, tmp_path: Path
) -> None:
    planner_dir = make_artifact_dir(tmp_path, "sase-1zk.8--plan")
    coder_dir = make_artifact_dir(tmp_path, "sase-1zk.8--code")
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
                done=DoneMarkerWire(outcome="completed", finished_at=NOW - 3600),
            ),
            record(
                coder_dir,
                name="sase-1zk.8--code",
                session="sase-1zk.8",
                timestamp="20261022120100",
                done=DoneMarkerWire(outcome="completed", finished_at=NOW - 3600),
            ),
        ],
    )
    members = bead_facts(collect_stranded_work_input(PROJECT, now=NOW), "sase-1zk.8")[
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

    planner_dir = make_artifact_dir(tmp_path, "sase-1zk.8--plan")
    coder_dir = make_artifact_dir(tmp_path, "sase-1zk.8--code")
    (planner_dir / "agent_meta.json").write_text(
        json.dumps({"name": "sase-1zk.8--plan"}), encoding="utf-8"
    )
    coder_done = {
        "name": "sase-1zk.8--code",
        "finished_at": NOW - 3600,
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
    payload = collect_stranded_work_input(PROJECT, now=NOW)
    report = reduce_stranded_work(payload)
    verdict = next(item for item in report.verdicts if item.bead_id == "sase-1zk.8")
    assert verdict.state == "stranded"
    assert verdict.reason == "kept"
    assert verdict.last_turn == "sase-1zk.8--code"
    assert verdict.last_turn_artifact_dir == str(coder_dir)


def test_failed_and_stopped_lifecycles(monkeypatch, tmp_path: Path) -> None:
    failed_dir = make_artifact_dir(tmp_path, "failed")
    stopped_dir = make_artifact_dir(tmp_path, "stopped")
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
                done=DoneMarkerWire(outcome="failed", finished_at=NOW - 10),
            ),
            record(
                stopped_dir,
                name="sase-1.3",
                session="sase-1.3",
                done=DoneMarkerWire(
                    outcome="completed",
                    repeat_stopped=True,
                    finished_at=NOW - 10,
                ),
            ),
        ],
    )
    payload = collect_stranded_work_input(PROJECT, now=NOW)
    assert bead_facts(payload, "sase-1.2")["members"][0]["lifecycle"] == "failed"
    assert bead_facts(payload, "sase-1.3")["members"][0]["lifecycle"] == "stopped"


def test_declared_close_while_bead_still_open(monkeypatch, tmp_path: Path) -> None:
    artifact = make_artifact_dir(tmp_path, "sase-1.2")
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
                done=DoneMarkerWire(outcome="completed", finished_at=NOW - 10),
            )
        ],
    )
    member = bead_facts(collect_stranded_work_input(PROJECT, now=NOW), "sase-1.2")[
        "members"
    ][0]
    assert member["declared_bead_action"] == "close"
