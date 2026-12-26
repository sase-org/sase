"""Compact vs full row parity for monitor and custom-gate session turns."""

from __future__ import annotations

from pathlib import Path

import pytest

from sase.ace.tui.models._agent_status_apply import apply_status_overrides
from sase.ace.tui.models._loaders._compact_done_loaders import (
    _build_done_agent_from_compact_record,
    load_done_agents_from_compact_snapshot,
)
from sase.ace.tui.models._loaders._done_snapshot_loaders import (
    build_done_agent_from_record,
    load_done_agents_from_snapshot,
)
from sase.agent.status_buckets import agent_status_bucket
from sase.core.agent_scan_facade import (
    scan_agent_artifact_dirs,
    scan_agent_artifact_dirs_list,
)
from sase.core.agent_scan_list_conversion import (
    _records_from_dicts as agent_artifact_list_records_from_dicts,
)
from tests._agent_compact_parity_helpers import (
    artifact_layout,
    assert_parity,
    compact_identity,
    parity_facts,
    scan_full_record,
    write_markers,
)


def test_monitored_row_parity(tmp_path: Path) -> None:
    ts = "20261117120300"
    projects_root, artifact_dir = artifact_layout(tmp_path, "proj", "ace-run", ts)
    monitor_turn = {
        "kind": "monitor",
        "id": "mon-1",
        "state": "settled",
        "stop_status": "MONITORED",
        "followup_outcome": "done",
        "host_completion_status": "ok",
        "monitor": {"exit_code": 0, "command": "deferred-cmd"},
    }
    write_markers(
        artifact_dir,
        {
            "agent_meta.json": {
                "name": "mon-agent",
                "cl_name": "cl-mon",
                "run_started_at": "2026-11-17T11:00:01Z",
                "agent_session": "sess-mon",
                "agent_session_role": "monitor",
            },
            "done.json": {
                "outcome": "monitored",
                "cl_name": "cl-mon",
                "status_label": "MONITORED",
                "agent_session_turn": monitor_turn,
            },
        },
    )
    full_record = scan_full_record(projects_root, artifact_dir)
    full = build_done_agent_from_record(full_record, {}, {})

    compact_turn = {
        "kind": "monitor",
        "id": "mon-1",
        "state": "settled",
        "stop_status": "MONITORED",
        "followup_outcome": "done",
        "host_completion_status": "ok",
        "monitor": {"exit_code": 0},
    }
    compact_record = compact_identity(
        full_record,
        meta={
            "name": "mon-agent",
            "cl_name": "cl-mon",
            "run_started_at": "2026-11-17T11:00:01Z",
            "agent_session": "sess-mon",
            "agent_session_role": "monitor",
        },
        done={
            "outcome": "monitored",
            "cl_name": "cl-mon",
            "status_label": "MONITORED",
            "agent_session_turn": compact_turn,
        },
    )
    (decoded,) = agent_artifact_list_records_from_dicts([compact_record])
    compact = _build_done_agent_from_compact_record(decoded, {}, {})

    assert full is not None and compact is not None
    assert full.status == "MONITORED" == compact.status
    # The done-turn monitor command flows on neither path (the full done
    # branch never forwards it); only meta-turn commands reach the row.
    assert full.monitor_command is None
    assert compact.monitor_command is None
    assert parity_facts(full) == parity_facts(compact)


def _write_custom_gate_session(
    projects_root: Path, *, next_action: str | None
) -> list[Path]:
    """Write a finished turn and its custom gate, caught in mid-settlement.

    ``done.json`` already says answered, but metadata still says settling and
    no follow-up outcome exists yet. Only metadata carries the prompt.
    """
    runs = projects_root / "proj" / "artifacts" / "ace-run"
    root_dir, gate_dir = runs / "20261226100000", runs / "20261226100500"
    session = {"agent_session": "alpha", "cl_name": "cl-alpha"}
    write_markers(
        root_dir,
        {
            "agent_meta.json": {
                **session,
                "name": "alpha--plan",
                "agent_session_role": "root",
                "role_suffix": "--plan",
            },
            "done.json": {"outcome": "completed", "cl_name": "cl-alpha"},
        },
    )
    gate = {"gate_id": "g1", "gate_kind": "custom"}
    gate_meta = {
        **session,
        **gate,
        "name": "alpha--gate",
        "agent_session_role": "gate",
        "role_suffix": "--gate",
        "parent_timestamp": root_dir.name,
        "gate_state": "settling",
        "gate_start_status": "REPAIR?",
        "gate_stop_status": "ANSWERED",
    }
    if next_action is not None:
        gate_meta["gate_next_action"] = next_action
    write_markers(
        gate_dir,
        {
            "agent_meta.json": gate_meta,
            "done.json": {
                **gate,
                "outcome": "gated",
                "cl_name": "cl-alpha",
                "gate_state": "answered",
                "status_label": "ANSWERED",
            },
        },
    )
    return [root_dir, gate_dir]


@pytest.mark.parametrize(
    ("next_action", "requested", "node_status"),
    [(None, False, "DONE"), ("", False, "DONE"), (" ", True, "ANSWERED")],
)
def test_real_scan_custom_gate_shows_done_only_without_a_request(
    tmp_path: Path, next_action: str | None, requested: bool, node_status: str
) -> None:
    projects_root = tmp_path / "projects"
    dirs = _write_custom_gate_session(projects_root, next_action=next_action)

    full = load_done_agents_from_snapshot(
        scan_agent_artifact_dirs(projects_root, dirs), {}, {}
    )
    compact = load_done_agents_from_compact_snapshot(
        scan_agent_artifact_dirs_list(projects_root, dirs), {}, {}
    )

    assert len(full) == len(compact) == 2
    for full_row, compact_row in zip(full, compact, strict=True):
        assert_parity(full_row, compact_row)
    for rows in (full, compact):
        by_role = {row.agent_session_role: row for row in rows}
        root, gate = by_role["root"], by_role["gate"]
        assert gate.gate_followup_requested is requested
        apply_status_overrides(rows)
        assert (root.status, agent_status_bucket(root)) == (node_status, "Done")
        assert (gate.status, agent_status_bucket(gate)) == ("ANSWERED", "Done")


def test_compact_gate_from_an_older_core_leaves_the_request_unknown(
    tmp_path: Path,
) -> None:
    projects_root = tmp_path / "projects"
    _, gate_dir = _write_custom_gate_session(projects_root, next_action=None)
    full_record = scan_full_record(projects_root, gate_dir)
    full = build_done_agent_from_record(full_record, {}, {})
    turn = {
        "kind": "gate",
        "id": "g1",
        "state": "answered",
        "start_status": "REPAIR?",
        "stop_status": "ANSWERED",
        "gate": {"kind": "custom"},
    }
    compact_record = compact_identity(
        full_record,
        meta={
            "name": "alpha--gate",
            "agent_session": "alpha",
            "agent_session_role": "gate",
            "agent_session_turn": turn,
        },
        done={
            "outcome": "gated",
            "cl_name": "cl-alpha",
            "status_label": "ANSWERED",
            "agent_session_turn": turn,
        },
    )
    (decoded,) = agent_artifact_list_records_from_dicts([compact_record])
    compact = _build_done_agent_from_compact_record(decoded, {}, {})

    assert full is not None and compact is not None
    assert full.gate_followup_requested is False
    assert compact.gate_followup_requested is None
