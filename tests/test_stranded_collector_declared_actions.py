"""Collector tests for declared bead actions and member lifecycles."""

from __future__ import annotations

import json
from dataclasses import replace
from pathlib import Path

import pytest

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


@pytest.mark.parametrize("reverse", [False, True])
@pytest.mark.parametrize("gated", [False, True])
def test_late_root_yields_to_its_last_member(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, reverse: bool, gated: bool
) -> None:
    """The ``dev-3w.1.2`` shape: the ``@large`` root ended 7s after ``--esc``."""
    from sase.agent.escalation_strand_facts import strand_eligibility
    from sase.core.stranded_work_facade import reduce_stranded_work

    session = "dev-3w.1.2"
    ended = NOW - 3600
    root_stamp, esc_stamp, gate_stamp = (f"2026102212{n:02}00" for n in range(3))
    members = [
        ("plan", root_stamp, None, "root", "agent", ended, "@large"),
        ("esc", esc_stamp, root_stamp, "esc", "agent", ended - 7, "@xlarge"),
    ]
    if gated:
        members.append(
            ("gate", gate_stamp, esc_stamp, "gate", "gate", ended - 5, "@xlarge")
        )
    records = []
    for name, stamp, parent, role, kind, finished, alias in members:
        artifact = make_artifact_dir(tmp_path, f"{session}--{name}")
        meta = {"name": f"{session}--{name}", "model_alias": alias}
        (artifact / "agent_meta.json").write_text(json.dumps(meta), encoding="utf-8")
        done = DoneMarkerWire(outcome="completed", finished_at=finished)
        base = record(
            artifact,
            name=f"{session}--{name}",
            session=session,
            timestamp=stamp,
            turn_kind=kind,
            done=done,
        )
        assert base.agent_meta is not None
        linked = replace(
            base.agent_meta, agent_session_role=role, parent_timestamp=parent
        )
        records.append(replace(base, agent_meta=linked))
    write_submission(tmp_path / "artifacts" / f"{session}--esc", "keep")
    if reverse:
        records.reverse()
    wire_collector(monkeypatch, tmp_path, [phase(session, assignee=session)], records)

    report = reduce_stranded_work(collect_stranded_work_input(PROJECT, now=NOW))
    [verdict] = report.verdicts
    assert (verdict.state, verdict.reason) == ("stranded", "kept")
    assert verdict.last_turn == f"{session}--esc"
    assert verdict.last_turn_artifact_dir == str(
        tmp_path / "artifacts" / f"{session}--esc"
    )

    decision, _facts = strand_eligibility(
        PROJECT, verdict, now=NOW, rollout_cutoff=0.0, ledger={}
    )
    assert decision is not None
    assert decision["eligible"] is False
    assert decision["reason"] == "at_or_above_floor"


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
