"""Compact vs full row parity for home running rows."""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from sase.ace.tui.models._loaders._compact_running_loaders import (
    _load_running_home_agents_from_compact_records,
    _resolve_compact_running_home_records,
)
from sase.ace.tui.models._loaders._running_loaders import (
    load_running_home_agents_from_snapshot,
)
from sase.core.agent_scan_facade import (
    scan_agent_artifact_dirs,
    scan_agent_artifact_dirs_list,
)
from sase.macro.queue_directive import format_queue_capacity_multiplier
from sase.core.agent_scan_list_conversion import (
    _records_from_dicts as agent_artifact_list_records_from_dicts,
    agent_artifact_list_scan_wire_from_dict,
)
from tests._agent_compact_parity_helpers import (
    artifact_layout,
    assert_parity,
    compact_identity,
    write_markers,
)


def test_running_home_row_parity(tmp_path: Path) -> None:
    ts = "20261117122000"
    projects_root, artifact_dir = artifact_layout(tmp_path, "home", "ace-run", ts)
    live_pid = os.getpid()
    write_markers(
        artifact_dir,
        {
            "agent_meta.json": {
                "name": "home-agent",
                "cl_name": "cl-home",
                "run_started_at": "2026-11-17T11:00:01Z",
                "model": "gpt-6.2-sol",
            },
            "running.json": {
                "pid": live_pid,
                "cl_name": "cl-home",
                "model": "gpt-6.2-sol",
                "llm_provider": "codex",
                "workspace_dir": "/tmp/ws-home",
            },
            "waiting.json": {"waiting_for": ["slot-1"]},
        },
    )
    full_snapshot = scan_agent_artifact_dirs(projects_root, [artifact_dir])
    full_agents = load_running_home_agents_from_snapshot(full_snapshot)
    assert len(full_agents) == 1

    compact_record = compact_identity(
        full_snapshot.records[0],
        meta={
            "name": "home-agent",
            "cl_name": "cl-home",
            "run_started_at": "2026-11-17T11:00:01Z",
            "model": "gpt-6.2-sol",
        },
        running={
            "pid": live_pid,
            "cl_name": "cl-home",
            "model": "gpt-6.2-sol",
            "llm_provider": "codex",
            "workspace_dir": "/tmp/ws-home",
        },
        waiting={"waiting_for": ["slot-1"]},
    )
    (decoded,) = agent_artifact_list_records_from_dicts([compact_record])
    compact_agents = _load_running_home_agents_from_compact_records(
        _resolve_compact_running_home_records(
            agent_artifact_list_scan_wire_from_dict(
                {
                    "schema_version": 1,
                    "projects_root": str(projects_root),
                    "options": {},
                    "stats": {},
                    "records": [compact_record],
                }
            )
        ),
        project_file=full_agents[0].project_file,
    )
    assert len(compact_agents) == 1
    assert_parity(full_agents[0], compact_agents[0])
    assert compact_agents[0].status == "WAITING"


@pytest.mark.parametrize(("value", "label"), [(0.625, "5/8"), (1 / 3, "1/3")])
def test_fraction_survives_both_marker_scans_and_loaders(
    tmp_path: Path, value: float, label: str
) -> None:
    root, directory = artifact_layout(tmp_path, "home", "ace-run", "20261117122000")
    write_markers(
        directory,
        {
            "agent_meta.json": {
                "name": "scaled",
                "cl_name": "scaled",
                "queue_capacity_multiplier": value,
            },
            "running.json": {"pid": os.getpid(), "cl_name": "scaled"},
            "waiting.json": {
                "waiting_for": ["slot-1"],
                "queue_capacity_multiplier": value,
            },
        },
    )
    full = scan_agent_artifact_dirs(root, [directory])
    compact = scan_agent_artifact_dirs_list(root, [directory])
    for marker in (
        full.records[0].agent_meta,
        full.records[0].waiting,
        compact.records[0].meta,
        compact.records[0].waiting,
    ):
        assert marker is not None
        assert (
            format_queue_capacity_multiplier(marker.queue_capacity_multiplier) == label
        )
    (row,) = load_running_home_agents_from_snapshot(full)
    (compact_row,) = _load_running_home_agents_from_compact_records(
        _resolve_compact_running_home_records(compact),
        project_file=row.project_file,
    )
    for agent in (row, compact_row):
        assert (
            format_queue_capacity_multiplier(agent.queue_capacity_multiplier) == label
        )
