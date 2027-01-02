"""Deferred monitor and gate detail held beside the selected row."""

from __future__ import annotations

import json
from dataclasses import fields
from pathlib import Path
from typing import Any

import pytest

from sase.ace.tui.models import _projected_record_detail as detail_record
from sase.ace.tui.models import _projected_record_load as record_load
from sase.ace.tui.models import agent_loader
from sase.ace.tui.models._agent_graph import (
    copy_agent_graph,
    copy_agent_rows_delta_isolated,
    copy_agent_rows_relinked,
)
from sase.ace.tui.models._agent_session_lanes import monitor_row_lane_bucket
from sase.ace.tui.models._projected_record import (
    hydrate_projected_agent,
    load_projected_selection_detail,
)
from sase.ace.tui.models._session_turn_detail import (
    GATE_DETAIL_FIELDS,
    MONITOR_DETAIL_FIELDS,
    retain_turn_details,
    turn_detail_requests,
    turn_detail_signature,
    turn_detail_state,
    turn_display_row,
)
from sase.ace.tui.models.agent import Agent
from sase.ace.tui.models.agent_session_members import concrete_agent_session_turn_rows
from sase.core.agent_scan_facade import (
    default_agent_artifact_index_path,
    rebuild_agent_artifact_index,
)
from tests.ace.tui.models.test_monitor_roster_capacity import projects as projects

_ROOT = "20261026000000"
_SHARED = {"process_identity": "boot:100", "cl_name": "demo"}

#: Every monitor fact that a record can carry. Meta and done markers disagree
#: where both hold one, so a test can see which of them wins.
_MONITOR_META: dict[str, Any] = {
    "monitor_id": "mon123456789",
    "monitor_state": "failed",
    "monitor_label": "hourly backup",
    "monitor_start_status": "WAITING",
    "monitor_stop_status": "WAITED",
    "monitor_command": "until ssh athena true; do sleep 60; done",
    "monitor_cwd": "/work/demo",
    "monitor_reason": "Wait for the backup",
    "monitor_next_action": "Land the plan",
    "monitor_next_output": "tail",
    "monitor_next_model": "opus@high",
    "monitor_completion_ref": "cci:1",
    "monitor_profile": "verify",
    "monitor_policy_digest": "sha256:abc",
    "monitor_timeout_seconds": 10800.0,
    "monitor_idle_timeout_seconds": 600.0,
    "monitor_output_truncated": True,
    "monitor_diagnostic_manifest_ref": "artifact:meta-diag",
    "monitor_retained_log_ref": "artifact:meta-log",
    "continuation_monitor_result_id": "meta-result-id",
    "continuation_monitor_result_ref": "artifact:meta-result",
    "continuation_checkpoint_ref": "local:meta-checkpoint",
    "continuation_node_ref": "artifact:meta-node",
    "continuation_manifest_ref": "artifact:meta-manifest",
    "continuation_budget_decision_path": "/work/meta-budget.json",
    "monitor_followup_prompt_path": "/work/meta-prompt.md",
    "monitor_host_completion_message": "meta message",
    "monitor_host_completion_reason": "meta reason",
}
_MONITOR_DONE: dict[str, Any] = {
    "outcome": "monitored",
    "status_label": "WAITED",
    "monitor_id": "mon123456789",
    "monitor_state": "failed",
    "monitor_exit_code": 1,
    "monitor_diagnostic_manifest_ref": "artifact:done-diag",
    "monitor_retained_log_ref": "artifact:done-log",
    "continuation_monitor_result_id": "done-result-id",
    "continuation_monitor_result_ref": "artifact:done-result",
    "continuation_checkpoint_ref": "local:done-checkpoint",
    "continuation_node_ref": "artifact:done-node",
    "continuation_manifest_ref": "artifact:done-manifest",
    "continuation_budget_decision_path": "/work/done-budget.json",
    "monitor_followup_prompt_path": "/work/done-prompt.md",
    "monitor_host_completion_message": "done message",
    "monitor_host_completion_reason": "done reason",
}
_GATE_META: dict[str, Any] = {
    "gate_id": "gate12345678",
    "gate_kind": "custom",
    "gate_state": "answered",
    "gate_label": "Deploy?",
    "gate_start_status": "WAITING",
    "gate_stop_status": "ANSWERED",
    "gate_reason": "Release needs a person",
    "gate_timeout_seconds": 300.0,
    "gate_elapsed_seconds": 12.0,
    "gate_output_path": "/work/meta-gate.log",
    "gate_output_truncated": True,
    "gate_creator_agent": "demo--code",
    "gate_next_action": "Deploy it",
    "gate_next_fork": "demo--code",
    "gate_next_output": "tail",
    "gate_next_model": "opus",
    "gate_request_fingerprint": "fp",
    "gate_workspace_policy": "inherit",
    "gate_decision_path": "/work/decision.json",
    "gate_followup_prompt_path": "/work/meta-gate-prompt.md",
}
_GATE_DONE: dict[str, Any] = {
    "outcome": "gated",
    "status_label": "ANSWERED",
    "gate_id": "gate12345678",
    "gate_kind": "custom",
    "gate_state": "answered",
    "gate_elapsed_seconds": 42.0,
    "gate_output_path": "/work/done-gate.log",
    "gate_output_truncated": True,
    "gate_followup_prompt_path": "/work/done-gate-prompt.md",
}

#: The core index does not project this fact, so no loader can restore it yet.
_NOT_INDEXED = {"continuation_checkpoint_ref"}

#: Only a canceled turn has this fact; ``test_stopped_turn_loading`` covers it.
_CANCELED_ONLY = {"stop_reason"}


def _write_turn(
    projects: Path,
    timestamp: str,
    *,
    role: str,
    meta: dict[str, Any],
    done: dict[str, Any] | None,
) -> Path:
    directory = projects / "demo" / "artifacts" / "ace-run" / timestamp
    directory.mkdir(parents=True)
    is_root = timestamp == _ROOT
    identity = {
        "name": "demo" if is_root else f"demo--{role}",
        "agent_session": "demo",
        "agent_session_role": role,
        "role_suffix": "--plan" if is_root else f"--{role}",
        "parent_timestamp": None if is_root else _ROOT,
        "plan_chain_root": is_root,
        "run_started_at": "2026-10-26T00:00:00Z",
        "stopped_at": "2026-10-26T00:12:00Z",
    }
    (directory / "agent_meta.json").write_text(json.dumps(_SHARED | identity | meta))
    if done is not None:
        (directory / "done.json").write_text(json.dumps(_SHARED | done))
    return directory


def _load_session(projects: Path) -> Agent:
    index_path = default_agent_artifact_index_path(projects.parent)
    rebuild_agent_artifact_index(index_path, projects)
    agents, state = agent_loader.load_tiered_agents(patch_snapshot=[])
    assert state.used_artifact_index
    [root] = [row for row in agents if row.is_agent_session_container_row]
    return root


def _write_session(projects: Path) -> None:
    _write_turn(projects, _ROOT, role="root", meta={}, done={"outcome": "completed"})
    _write_turn(
        projects,
        "20261026000100",
        role="monitor",
        meta=_MONITOR_META,
        done=_MONITOR_DONE,
    )
    _write_turn(
        projects, "20261026000200", role="gate", meta=_GATE_META, done=_GATE_DONE
    )


def _turns(root: Agent) -> tuple[Agent, Agent]:
    rows = concrete_agent_session_turn_rows(root)
    [monitor] = [row for row in rows if row.is_monitor]
    [gate] = [row for row in rows if row.is_gate]
    return monitor, gate


def _hydrate_turns(root: Agent) -> bool:
    loaded = load_projected_selection_detail(None, turn_detail_requests(root))
    return retain_turn_details(root, loaded.turn_details)


@pytest.fixture(autouse=True)
def _fresh_owner() -> None:
    detail_record._detail_owner.clear()


def _turn_facts(row: Agent) -> dict[str, Any]:
    return {
        field.name: getattr(row, field.name)
        for field in fields(Agent)
        if field.name.startswith(("monitor_", "gate_", "continuation_"))
        # A caller-proven liveness fact, not something a record carries.
        and field.name != "monitor_settling"
    }


def test_display_rows_restore_every_fact_the_compact_adapter_drops(
    projects: Path,
) -> None:
    _write_session(projects)
    root = _load_session(projects)
    compact = _turns(root)
    full = {
        row.raw_suffix: row
        for row in agent_loader.load_all_agents(patch_snapshot=[])
        if row.is_monitor or row.is_gate
    }
    assert _hydrate_turns(root)

    for row, names in zip(
        compact, (MONITOR_DETAIL_FIELDS, GATE_DETAIL_FIELDS), strict=True
    ):
        complete = _turn_facts(full[row.raw_suffix])
        dropped = {
            name for name, value in _turn_facts(row).items() if value != complete[name]
        }
        # Not vacuous: the fixture fills every deferred field.
        assert dropped == set(names) - _NOT_INDEXED - _CANCELED_ONLY
        shown = turn_display_row(root, row)
        assert _turn_facts(shown) == complete
        assert turn_detail_state(shown) == "loaded"
        # The done marker wins where both markers hold a fact.
        prefix = "monitor" if row.is_monitor else "gate"
        assert "done" in getattr(shown, f"{prefix}_followup_prompt_path")


def test_one_read_fills_what_it_can_and_never_writes_the_roster(
    projects: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _write_session(projects)
    root = _load_session(projects)
    monitor, gate = _turns(root)
    before = (vars(monitor).copy(), monitor_row_lane_bucket(monitor))
    assert before[1] == "Failed"
    reads: list[list[str]] = []
    real = record_load.load_agent_artifact_records

    def read(index: Path, dirs: list[str]) -> Any:
        reads.append(dirs)
        records = real(index, dirs)
        assert records is not None
        return [r for r in reversed(records) if r.artifact_dir != gate.index_record_dir]

    monkeypatch.setattr(record_load, "load_agent_artifact_records", read)
    requests = turn_detail_requests(root)
    loaded = load_projected_selection_detail(root.index_record_dir, requests)
    assert reads == [
        [root.index_record_dir, monitor.index_record_dir, gate.index_record_dir]
    ]
    assert loaded.record is not None
    assert loaded.record.artifact_dir == root.index_record_dir
    assert retain_turn_details(root, loaded.turn_details)

    shown = turn_display_row(root, monitor)
    assert shown.monitor_reason == "Wait for the backup"
    assert shown.monitor_next_action == "Land the plan"
    # A pending action would turn the failed lane back into a running one.
    assert monitor_row_lane_bucket(shown) == "Running"
    assert (vars(monitor), monitor_row_lane_bucket(monitor)) == before
    # The missing gate is settled as unavailable instead of being reread.
    assert turn_detail_state(turn_display_row(root, gate)) == "unavailable"
    assert turn_detail_requests(root) == ()


def test_a_record_without_the_matching_turn_proves_nothing(projects: Path) -> None:
    _write_session(projects)
    root = _load_session(projects)
    monitor, _gate = _turns(root)
    monitor.monitor_id = "another-turn"
    assert _hydrate_turns(root)

    shown = turn_display_row(root, monitor)
    assert turn_detail_state(shown) == "unavailable"
    assert shown.monitor_next_action is None


@pytest.mark.parametrize("change", ["fleet", "archive", "full", "no_record"])
def test_rows_on_their_own_paths_are_never_requested(
    projects: Path, change: str
) -> None:
    _write_session(projects)
    root = _load_session(projects)
    for row in _turns(root):
        if change == "fleet":
            row.fleet_origin_alias = "apollo"
        elif change == "archive":
            row._archive_read_only = True
        elif change == "full":
            row.record_shape = "full"
        else:
            row.index_record_dir = None

    assert turn_detail_requests(root) == ()


def test_legacy_starter_requests_its_direct_followups(projects: Path) -> None:
    _write_session(projects)
    root = _load_session(projects)
    monitor, gate = _turns(root)
    starter = copy_agent_graph([root])[0]
    starter.plan_chain_root = False
    starter.agent_session_role = "code"
    starter.followup_agents = [monitor, gate]
    # A starter carries its monitor's id without being the monitor.
    starter.monitor_id = monitor.monitor_id
    assert not starter.is_agent_session_container_row

    assert [request.kind for request in turn_detail_requests(starter)] == [
        "monitor",
        "gate",
    ]


def test_a_changed_or_replaced_member_drops_its_late_result(projects: Path) -> None:
    _write_session(projects)
    root = _load_session(projects)
    monitor, gate = _turns(root)
    loaded = load_projected_selection_detail(None, turn_detail_requests(root))
    monitor.monitor_state = "lost"
    replacement = copy_agent_graph([gate])[0]
    root.followup_agents = [
        replacement if row is gate else row for row in root.followup_agents
    ]
    root.runtime_children = [
        replacement if row is gate else row for row in root.runtime_children
    ]

    assert not retain_turn_details(root, loaded.turn_details)
    assert len(turn_detail_requests(root)) == 2


def test_roster_copies_never_carry_turn_detail(projects: Path) -> None:
    _write_session(projects)
    root = _load_session(projects)
    monitor, gate = _turns(root)
    assert _hydrate_turns(root)
    rows = [root, monitor, gate]

    for copies in (
        copy_agent_graph(rows),
        copy_agent_rows_relinked(rows),
        copy_agent_rows_delta_isolated(rows),
    ):
        assert not any(hasattr(row, detail_record.TURN_DETAILS_ATTR) for row in copies)
        assert copies[1].monitor_next_action is None
        assert turn_detail_state(turn_display_row(copies[0], copies[1])) == "loading"


def test_selections_release_their_own_detail_only(projects: Path) -> None:
    _write_session(projects)
    root = _load_session(projects)
    monitor, _gate = _turns(root)
    root.record_shape = "full"
    others = copy_agent_graph([root, root.followup_agents[0]])

    # Session, then its monitor, then a third row: the session goes first.
    assert _hydrate_turns(root)
    assert hydrate_projected_agent(monitor)
    detail_record.note_projected_detail_retained(others[0])
    assert not hasattr(root, detail_record.TURN_DETAILS_ATTR)
    assert root.record_shape == "full"
    assert turn_display_row(root, monitor).monitor_reason == "Wait for the backup"

    # The other way round: the monitor's own copy goes, the session's stays.
    detail_record.release_projected_agent_detail(monitor)
    detail_record._detail_owner.clear()
    assert monitor.record_shape == "list"
    assert hydrate_projected_agent(monitor)
    assert detail_record.release_projected_agent_detail(monitor)
    assert _hydrate_turns(root)
    assert turn_display_row(root, monitor).monitor_reason == "Wait for the backup"
    assert len(detail_record._detail_owner) <= 2


def test_selecting_a_monitor_keeps_its_list_facts(projects: Path) -> None:
    _write_session(projects)
    monitor, _gate = _turns(_load_session(projects))
    grouping = (monitor.status, monitor.status_bucket, monitor_row_lane_bucket(monitor))

    assert hydrate_projected_agent(monitor)

    assert monitor.monitor_next_action is None
    assert grouping == (
        monitor.status,
        monitor.status_bucket,
        monitor_row_lane_bucket(monitor),
    )
    shown = turn_display_row(monitor, monitor)
    assert shown.monitor_next_action == "Land the plan"
    assert turn_detail_state(shown) == "loaded"


def test_hydration_does_not_repeat_the_timeline(projects: Path) -> None:
    submitted = "2026-10-26T00:05:00Z"
    _write_turn(
        projects,
        _ROOT,
        role="root",
        meta={"plan_submitted_at": [submitted], "retry_started_at": [submitted]},
        done={"outcome": "completed"},
    )
    _write_turn(
        projects,
        "20261026000100",
        role="monitor",
        meta=_MONITOR_META,
        done=_MONITOR_DONE,
    )
    root = _load_session(projects)
    before = (list(root.plan_times), list(root.retry_times))
    assert all(before)

    assert hydrate_projected_agent(root)

    assert (root.plan_times, root.retry_times) == before


def test_signature_changes_when_detail_arrives(projects: Path) -> None:
    _write_session(projects)
    root = _load_session(projects)
    before = turn_detail_signature(root)
    assert _hydrate_turns(root)

    assert turn_detail_signature(root) != before
