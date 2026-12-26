"""Guard tests: compact row constructors never use the full-record path.

They fail the run if the compact path ever touches the full-record Python
decoder or the full snapshot constructors.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

from sase.ace.tui.models._loaders._compact_done_loaders import (
    _build_done_agent_from_compact_record,
)
from sase.ace.tui.models._loaders._compact_running_loaders import (
    load_running_home_agents_from_compact_snapshot,
)
from sase.core.agent_scan_facade import scan_agent_artifact_dirs
from sase.core.agent_scan_list_conversion import (
    _records_from_dicts as agent_artifact_list_records_from_dicts,
    agent_artifact_list_scan_wire_from_dict,
)
from tests._agent_compact_parity_helpers import (
    artifact_layout,
    compact_identity,
    write_markers,
)


def _boom(*args: Any, **kwargs: Any) -> Any:
    raise AssertionError("full-record path must not be used")


def test_compact_path_does_not_use_full_decoder(monkeypatch: Any) -> None:
    monkeypatch.setattr("sase.core.agent_scan_wire_conversion._record_from_dict", _boom)
    monkeypatch.setattr(
        "sase.core.agent_scan_wire_conversion.agent_scan_wire_from_dict", _boom
    )
    record = {
        "project_name": "home",
        "project_dir": "/tmp/x/home",
        "project_file": "/tmp/x/home/home.sase",
        "workflow_dir_name": "ace-run",
        "artifact_dir": "/tmp/x/home/artifacts/ace-run/20261117120000",
        "timestamp": "20261117120000",
        "has_done_marker": True,
        "record_shape": "compact",
        "meta": {"name": "bob", "run_started_at": "2026-11-17T11:00:01Z"},
        "done": {"outcome": "completed", "cl_name": "cl1"},
    }
    (decoded,) = agent_artifact_list_records_from_dicts([record])
    agent = _build_done_agent_from_compact_record(decoded, {}, {})
    assert agent is not None and agent.status == "DONE"


def test_compact_constructors_do_not_call_full_loaders(
    monkeypatch: Any, tmp_path: Path
) -> None:
    monkeypatch.setattr(
        "sase.ace.tui.models._loaders._done_snapshot_loaders."
        "build_done_agent_from_record",
        _boom,
    )
    monkeypatch.setattr(
        "sase.ace.tui.models._loaders._meta_enrichment_wire."
        "enrich_agent_from_meta_wire",
        _boom,
    )
    ts = "20261117123000"
    projects_root, artifact_dir = artifact_layout(tmp_path, "home", "ace-run", ts)
    live_pid = os.getpid()
    write_markers(
        artifact_dir,
        {
            "agent_meta.json": {"name": "g", "cl_name": "cl-g"},
            "running.json": {"pid": live_pid, "cl_name": "cl-g"},
        },
    )
    full_snapshot = scan_agent_artifact_dirs(projects_root, [artifact_dir])
    compact_record = compact_identity(
        full_snapshot.records[0],
        meta={"name": "g", "cl_name": "cl-g"},
        running={"pid": live_pid, "cl_name": "cl-g"},
    )
    snapshot = agent_artifact_list_scan_wire_from_dict(
        {
            "schema_version": 1,
            "projects_root": str(projects_root),
            "options": {},
            "stats": {},
            "records": [compact_record],
        }
    )
    agents = load_running_home_agents_from_compact_snapshot(snapshot)
    assert len(agents) == 1 and agents[0].cl_name == "cl-g"
