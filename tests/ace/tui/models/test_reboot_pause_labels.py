"""One done marker drives listing, mobile, local and fleet recovery labels."""

from __future__ import annotations

import json
import time
from dataclasses import replace
from pathlib import Path

import pytest

from sase.ace.tui.models._dedup import dedup_running_vs_workflow
from sase.ace.tui.models._loaders._compact_done_loaders import (
    load_done_agents_from_compact_snapshot,
)
from sase.ace.tui.models._loaders._done_loaders import (
    _load_done_agent_for_dir,
    load_done_agents_from_snapshot,
)
from sase.ace.tui.models.agent import Agent, AgentType
from sase.ace.tui.models.fleet_agents import project_fleet_agents
from sase.ace.tui.widgets._agent_list_render_agent_signature import runtime_signature
from sase.ace.tui.widgets._agent_list_rendering import format_agent_option
from sase.ace.tui.widgets.prompt_panel._identity_header_compact import (
    build_hijack_header_callout,
)
from sase.agent.running import list_all_agents, list_running_agents
from sase.agent.status_buckets import agent_status_bucket
from sase.agents.cli_list import _agent_to_json, _print_pretty, _status_badge
from sase.core.agent_scan_facade import (
    rebuild_agent_artifact_index,
    scan_agent_artifacts,
    scan_agent_artifacts_list,
)
from sase.core.rust import require_rust_binding
from sase.integrations.agent_list_entries import agent_list_entries
from sase.integrations._mobile_agent_summary import agent_summary, list_mobile_agents
from tests._agent_names_fixtures import make_agent
from tests.ace.tui.fleet_fixture import fleet_host_response

_PAUSED = "⏻ PAUSED · reboot"


def _hold(
    tmp_path: Path,
    *,
    state: str = "pending",
    reboot: bool = True,
    changed: bool = False,
    child: bool = False,
) -> Path:
    artifact = make_agent(
        tmp_path,
        "proj",
        "20261227100000",
        "held",
        pid=123456789,
        parent_timestamp="20261227090000" if child else None,
        extra_meta={"status_bucket": "Failed"},
    )
    project = artifact.parents[2]
    spec = project / "proj.sase"
    spec.write_text(
        f"PROJECT_NAME: Pretty\nWORKSPACE_DIR: {project}\nPROJECT_STATE: enabled\n"
    )
    recovery = {
        "state": state,
        "kind": "hijack",
        "hijack_id": "h-1",
        "model_changed": changed,
    }
    if reboot:
        recovery.update(origin="reboot", restart_id="restart-1")
    (artifact / "done.json").write_text(
        json.dumps(
            {
                "name": "held",
                "workspace_num": 4,
                "project_file": str(spec),
                "outcome": "hijacked",
                "error": "old error",
                "status_label": "FAILED",
                "finished_at": time.time(),
                "recovery": recovery,
            }
        )
    )
    return artifact


def _local_rows(artifact: Path) -> tuple[Agent, ...]:
    projects = artifact.parents[3]
    fs_row = _load_done_agent_for_dir(artifact, "ace-run", {}, {})
    assert fs_row is not None
    (full,) = load_done_agents_from_snapshot(scan_agent_artifacts(projects), {}, {})
    (compact,) = load_done_agents_from_compact_snapshot(
        scan_agent_artifacts_list(projects), {}, {}
    )
    return fs_row, full, compact


def _assert_paused(row: Agent) -> None:
    assert row.status == "HIJACKED"
    assert row.display_status == _PAUSED
    assert agent_status_bucket(row) == "Stopped"
    assert row.pid is None and not row.runner_is_live
    assert row.error_message is None
    left, _, _ = format_agent_option(row, 0, is_selected=False)
    assert _PAUSED in left.plain and "HIJACKED" not in left.plain
    callout = build_hijack_header_callout(row)
    assert callout and _PAUSED in callout.plain


@pytest.mark.parametrize("compact", [False, True])
def test_same_pause_in_cli_mobile_and_local_and_fleet_rows(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    compact: bool,
) -> None:
    home = tmp_path / ".sase"
    monkeypatch.setenv("SASE_HOME", str(home))
    artifact = _hold(tmp_path)
    rebuild_agent_artifact_index(
        home / "agent_artifact_index.sqlite", home / "projects"
    )

    for listing in (list_running_agents(), list_all_agents()):
        (info,) = listing
        assert (info.status, info.status_bucket) == ("HIJACKED", "Stopped")
        assert info.paused_for_reboot and info.pid is None
        # Even stale monitor metadata must not resurrect a kill action.
        assert not agent_summary(replace(info, monitor_state="running"))["actions"][
            "can_kill"
        ]
    (entry,) = agent_list_entries()
    assert _status_badge(entry).plain == _PAUSED
    _print_pretty([entry], include_all=False)
    assert _PAUSED in capsys.readouterr().out
    output = _agent_to_json(entry)
    assert output["status_label"] == _PAUSED and output["paused_for_reboot"]
    assert output["status_bucket"] == "Stopped"
    (mobile,) = list_mobile_agents({"status": "paused"})["agents"]
    assert mobile["display"]["status_label"] == _PAUSED
    assert mobile["status"] == "paused" and not mobile["actions"]["can_kill"]

    for local in _local_rows(artifact):
        _assert_paused(local)
        assert local.hijack_id == "h-1"
    payload = require_rust_binding("assemble_fleet_catalog")(
        {
            "sase_home": str(home),
            "agents_list_projection": compact,
            "observations": {str(artifact): "dead"},
        }
    )
    (summary,) = payload["summaries"]
    assert summary["status"] == _PAUSED and summary["status_bucket"] == "stopped"
    assert summary["needs_attention"] and not summary["occupied_runner_slot"]
    installation = summary["logical_locator"]["project"]["origin"]["installation_id"]
    response = fleet_host_response(summaries=[summary], installation_id=installation)
    (remote,) = project_fleet_agents(catalog_response=response).fleet_rows
    _assert_paused(remote)


@pytest.mark.parametrize(
    ("state", "reboot", "changed", "status"),
    [
        ("pending", False, False, "HIJACKED"),
        ("expired", True, False, "HIJACKED"),
        ("dismissed", True, False, "INTERRUPTED"),
        ("resolved", True, False, "CONTINUED"),
        ("resolved", True, True, "ESCALATED"),
    ],
)
def test_only_pending_reboot_holds_have_a_pause_label(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    state: str,
    reboot: bool,
    changed: bool,
    status: str,
) -> None:
    home = tmp_path / ".sase"
    monkeypatch.setenv("SASE_HOME", str(home))
    artifact = _hold(tmp_path, state=state, reboot=reboot, changed=changed)
    rebuild_agent_artifact_index(
        home / "agent_artifact_index.sqlite", home / "projects"
    )
    (entry,) = agent_list_entries(include_recent=True)
    assert entry.status == status and entry.status_bucket != "Failed"
    assert "paused_for_reboot" not in _agent_to_json(entry)
    (mobile,) = list_mobile_agents({"include_recent": True})["agents"]
    assert mobile["status"] == status.lower()
    assert not mobile["actions"]["can_kill"]
    payload = require_rust_binding("assemble_fleet_catalog")(
        {"sase_home": str(home), "observations": {str(artifact): "dead"}}
    )
    (summary,) = payload["summaries"]
    assert summary["status"] == status
    for row in _local_rows(artifact):
        assert row.status == row.display_status == status
        assert row.hijack_expired == (state == "expired")
        assert not row.paused_for_reboot


def test_session_member_pause_survives_stale_workflow_and_changes_render_key(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("SASE_HOME", str(tmp_path / ".sase"))
    artifact = _hold(tmp_path, child=True)
    (info,) = list_running_agents()
    assert info.paused_for_reboot
    row = _local_rows(artifact)[-1]
    stale = replace(
        row,
        agent_type=AgentType.WORKFLOW,
        status="FAILED",
        status_bucket="Failed",
        paused_for_reboot=False,
        hijack_id=None,
        error_message="dead PID",
        pid=123456789,
    )
    (merged,) = dedup_running_vs_workflow([stale, row])
    _assert_paused(merged)
    assert merged.hijack_id == "h-1"
    assert runtime_signature(merged, None) != runtime_signature(
        replace(merged, paused_for_reboot=False), None
    )
