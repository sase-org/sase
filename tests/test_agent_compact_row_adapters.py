"""Parity tests: compact done-row constructors vs full snapshot loaders.

Each scenario writes real marker JSON into a scratch artifact directory,
builds the oracle row through the real filesystem scan plus the existing
full snapshot loaders, and builds the candidate row from a hand-written
compact payload (shaped like the ``sase-core`` projection output for the
same logical record) through the new compact constructors. Every
list/filter/action fact must match; only explicitly deferred detail
fields may differ.

Sibling modules cover the rest of the compact row constructors the same
way: ``test_agent_compact_row_adapters_turns.py`` (monitor and gate
turns), ``test_agent_compact_row_adapters_running.py`` (home running
rows), and ``test_agent_compact_row_adapters_guards.py`` (no full-record
fallback).
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from sase.ace.tui.models._loaders._compact_done_loaders import (
    _build_done_agent_from_compact_record,
    load_done_agents_from_compact_snapshot,
)
from sase.ace.tui.models._loaders._done_snapshot_loaders import (
    build_done_agent_from_record,
    load_done_agents_from_snapshot,
)
from sase.core.agent_scan_facade import scan_agent_artifact_dirs
from sase.core.agent_scan_list_conversion import (
    _records_from_dicts as agent_artifact_list_records_from_dicts,
    agent_artifact_list_scan_wire_from_dict,
)
from tests._agent_compact_parity_helpers import (
    artifact_layout,
    assert_parity,
    compact_identity,
    scan_full_record,
    write_markers,
)


RICH_META = {
    "name": "rich-agent",
    "cl_name": "cl-rich",
    "process_identity": "proc-1",
    "model": "gpt-6.2-sol",
    "llm_provider": "codex",
    "vcs_provider": "github",
    "workspace_dir": "/tmp/ws-rich",
    "workspace_num": 7,
    "plan_path": "/tmp/plan.md",
    "sdd_plan_path": "/tmp/sdd.md",
    "epic_plan_ref": "plan:202611/x.md",
    "plan": True,
    "plan_action": "execute",
    "plan_submitted_at": ["2026-11-17T11:00:00Z"],
    "bead_id": "sase-1t3.10",
    "epic_bead_id": "sase-1t3",
    "phase_bead_id": "sase-1t3.10",
    "created_epics": [{"bead_id": "sase-9", "project": "sase"}],
    "commit_diff_path": "/tmp/commit.diff",
    "tribe": "bench",
    "agent_tab": "review",
    "wait_for": ["other-agent"],
    "wait_for_beads": ["sase-2"],
    "wait_duration": 60.0,
    "queue_capacity": 2,
    "queue_capacity_explicit": True,
    "wait_priority": 5,
    "approve": True,
    "auto_approve_plan_action": "execute",
    "hidden": False,
    "role_suffix": "plan",
    "agent_session": "session-7",
    "agent_session_role": "code",
    "agent_clan": "clan-1",
    "agent_clan_generation": "g2",
    "clan_tribe": "chop",
    "clan_summary": "chopping",
    "parent_timestamp": "20261117110000",
    "retry_of_timestamp": "20261117100000",
    "retry_attempt": 1,
    "retry_chain_root_timestamp": "20261117090000",
    "retried_as_timestamp": "20261117130000",
    "retry_terminal": False,
    "retry_error_category": "timeout",
    "retry_started_at": ["2026-11-17T10:30:00Z"],
    "epic_started_at": "2026-11-17T10:00:00Z",
    "feedback_submitted_at": ["2026-11-17T10:15:00Z"],
    "questions_submitted_at": ["2026-11-17T10:20:00Z"],
    "run_started_at": "2026-11-17T11:00:01Z",
    "stopped_at": "2026-11-17T12:00:00Z",
    "question_request_path": "/tmp/q/request.json",
    "question_session_id": "qs-1",
    "imported_source_owner": {"username": "bryan", "machine_name": "apollo"},
    "source_machine": "apollo",
    "output_path": "/tmp/out.log",
    "auto_restart": {"evidence_dir": "/tmp/ev"},
    "finalizer_status": {
        "phase": "executing",
        "status": "running",
        "updated_at": 1.5,
        "instance_count": 1,
        "instances": [
            {"id": "fin-1", "status": "running", "op": "declare", "step": "s1"}
        ],
    },
}

RICH_COMPACT_META = dict(RICH_META)


def _rich_done_json() -> dict[str, Any]:
    return {
        "outcome": "completed",
        "cl_name": "cl-rich",
        "workspace_num": 7,
        "workspace_dir": "/tmp/ws-rich",
        "model": "gpt-6.2-sol",
        "llm_provider": "codex",
        "vcs_provider": "github",
        "name": "rich-agent",
        "plan_path": "/tmp/plan.md",
        "diff_path": "/tmp/done.diff",
        "step_output": {
            "meta_workspace": "7",
            "meta_commit_message": "rich commit",
            "diff_path": "/tmp/done.diff",
        },
        "markdown_pdf_paths": ["/tmp/deferred.pdf"],
        "response_path": "/tmp/response.md",
        "imported_source_owner": {"username": "bryan", "machine_name": "apollo"},
        "source_machine": "apollo",
    }


def _rich_compact_done() -> dict[str, Any]:
    return {
        "outcome": "completed",
        "cl_name": "cl-rich",
        "workspace_num": 7,
        "workspace_dir": "/tmp/ws-rich",
        "model": "gpt-6.2-sol",
        "llm_provider": "codex",
        "vcs_provider": "github",
        "name": "rich-agent",
        "plan_path": "/tmp/plan.md",
        "diff_path": "/tmp/done.diff",
        "step_output": {
            "meta": {
                "meta_workspace": "7",
                "meta_commit_message": "rich commit",
            },
            "diff_path": "/tmp/done.diff",
        },
        "imported_source_owner": {"username": "bryan", "machine_name": "apollo"},
        "source_machine": "apollo",
    }


def test_completed_row_parity(tmp_path: Path) -> None:
    ts = "20261117120000"
    projects_root, artifact_dir = artifact_layout(tmp_path, "proj", "ace-run", ts)
    write_markers(
        artifact_dir,
        {
            "agent_meta.json": dict(RICH_META),
            "done.json": _rich_done_json(),
            "waiting.json": {
                "waiting_for": ["other-agent"],
                "wait_duration": 60.0,
                "queue_capacity": 2,
                "queue_capacity_explicit": True,
                "wait_priority": 5,
                "slot_requested_at": "2026-11-17T11:30:00Z",
            },
            "pending_question.json": {
                "session_id": "qs-1",
                "request_path": "/tmp/q/request.json",
            },
            "plan_path.json": {"plan_path": "/tmp/p.md"},
            "prompt_step_a.json": {
                "output": {"meta_prompt": "keep", "other": "dropped?"}
            },
        },
    )
    full_record = scan_full_record(projects_root, artifact_dir)
    full = build_done_agent_from_record(full_record, {}, {})

    compact_record = compact_identity(
        full_record,
        meta=dict(RICH_COMPACT_META),
        done=_rich_compact_done(),
        waiting={
            "waiting_for": ["other-agent"],
            "wait_duration": 60.0,
            "queue_capacity": 2,
            "queue_capacity_explicit": True,
            "wait_priority": 5,
            "slot_requested_at": "2026-11-17T11:30:00Z",
        },
        pending_question={
            "session_id": "qs-1",
            "request_path": "/tmp/q/request.json",
        },
        plan_path="/tmp/p.md",
        prompt_steps=[
            {
                "file_name": "prompt_step_a.json",
                "step_name": "s",
                "step_type": "agent",
                "status": "done",
                "output": {"meta": {"meta_prompt": "keep"}},
            }
        ],
    )
    (decoded,) = agent_artifact_list_records_from_dicts([compact_record])
    compact = _build_done_agent_from_compact_record(decoded, {}, {})

    assert_parity(full, compact)
    # Deferred: full row carries the PDF and response path; compact does not.
    # (Both rows share the auto-restart provenance evidence entry.)
    assert full is not None and compact is not None
    assert "/tmp/deferred.pdf" in full.extra_files
    assert "/tmp/deferred.pdf" not in compact.extra_files
    assert full.extra_files[0] == compact.extra_files[0] == "/tmp/plan.md"
    assert full.response_path == "/tmp/response.md"
    assert full.response_path == "/tmp/response.md"
    # Terminal done rows keep DONE even with a waiting marker present: the
    # waiting override only applies to active (STARTING/RUNNING) rows on
    # both paths. The question marker likewise only flips active rows.
    assert compact.status == "DONE"
    # meta_workspace flows through reconstructed step output.
    assert compact.effective_workspace_num == 7


def test_failed_retried_row_parity(tmp_path: Path) -> None:
    ts = "20261117120100"
    projects_root, artifact_dir = artifact_layout(tmp_path, "proj", "run", ts)
    write_markers(
        artifact_dir,
        {
            "agent_meta.json": {"name": "fail-agent", "cl_name": "cl-fail"},
            "done.json": {
                "outcome": "failed",
                "cl_name": "cl-fail",
                "error": "boom",
                "traceback": "Traceback: ...",
                "retried_as_timestamp": "20261117120200",
                "retry_chain_root_timestamp": ts,
                "retry_error_category": "timeout",
                "recovery": {
                    "state": "declined",
                    "reason": "manual",
                    "episode_id": "ep-1",
                },
            },
        },
    )
    full_record = scan_full_record(projects_root, artifact_dir)
    full = build_done_agent_from_record(full_record, {}, {})

    compact_record = compact_identity(
        full_record,
        meta={"name": "fail-agent", "cl_name": "cl-fail"},
        done={
            "outcome": "failed",
            "cl_name": "cl-fail",
            "error": "boom",
            "retried_as_timestamp": "20261117120200",
            "retry_chain_root_timestamp": ts,
            "retry_error_category": "timeout",
            "recovery": {
                "state": "declined",
                "reason": "manual",
                "episode_id": "ep-1",
            },
        },
    )
    (decoded,) = agent_artifact_list_records_from_dicts([compact_record])
    compact = _build_done_agent_from_compact_record(decoded, {}, {})

    assert_parity(full, compact)
    assert compact is not None and compact.status == "FAILED (RETRIED)"
    assert compact.recovery_state == "declined"


def test_hijacked_expired_row_parity(tmp_path: Path) -> None:
    ts = "20261117120400"
    projects_root, artifact_dir = artifact_layout(tmp_path, "proj", "ace-run", ts)
    write_markers(
        artifact_dir,
        {
            "agent_meta.json": {"name": "hj", "cl_name": "cl-hj"},
            "done.json": {
                "outcome": "hijacked",
                "cl_name": "cl-hj",
                "recovery": {"state": "expired", "hijack_id": "h-1"},
            },
        },
    )
    full_record = scan_full_record(projects_root, artifact_dir)
    full = build_done_agent_from_record(full_record, {}, {})

    compact_record = compact_identity(
        full_record,
        meta={"name": "hj", "cl_name": "cl-hj"},
        done={
            "outcome": "hijacked",
            "cl_name": "cl-hj",
            "recovery": {"state": "expired", "hijack_id": "h-1"},
        },
    )
    (decoded,) = agent_artifact_list_records_from_dicts([compact_record])
    compact = _build_done_agent_from_compact_record(decoded, {}, {})

    assert_parity(full, compact)
    assert compact is not None and compact.hijack_expired is True


def test_noop_row_builds_nothing(tmp_path: Path) -> None:
    ts = "20261117120500"
    projects_root, artifact_dir = artifact_layout(tmp_path, "proj", "ace-run", ts)
    write_markers(
        artifact_dir,
        {
            "agent_meta.json": {"name": "np", "cl_name": "cl-np"},
            "done.json": {"outcome": "noop", "cl_name": "cl-np"},
        },
    )
    full_record = scan_full_record(projects_root, artifact_dir)
    assert build_done_agent_from_record(full_record, {}, {}) is None

    compact_record = compact_identity(
        full_record,
        meta={"name": "np", "cl_name": "cl-np"},
        done={"outcome": "noop", "cl_name": "cl-np"},
    )
    (decoded,) = agent_artifact_list_records_from_dicts([compact_record])
    assert _build_done_agent_from_compact_record(decoded, {}, {}) is None


def test_snapshot_loaders_agree_on_row_sets(tmp_path: Path) -> None:
    projects_root = tmp_path / "projects"
    dirs: list[Path] = []
    for offset, outcome in (
        ("20261117121000", "completed"),
        ("20261117121100", "noop"),
    ):
        artifact_dir = projects_root / "proj" / "artifacts" / "ace-run" / offset
        write_markers(
            artifact_dir,
            {
                "agent_meta.json": {"name": f"a-{offset}", "cl_name": "cl-x"},
                "done.json": {"outcome": outcome, "cl_name": "cl-x"},
            },
        )
        dirs.append(artifact_dir)
    full_snapshot = scan_agent_artifact_dirs(projects_root, dirs)
    full_agents = load_done_agents_from_snapshot(full_snapshot, {}, {})

    compact_snapshot = agent_artifact_list_scan_wire_from_dict(
        {
            "schema_version": 1,
            "projects_root": str(projects_root),
            "options": {},
            "stats": {},
            "records": [
                compact_identity(
                    record,
                    meta={"name": f"a-{record.timestamp}", "cl_name": "cl-x"},
                    done={"outcome": outcome, "cl_name": "cl-x"},
                )
                for record, outcome in zip(
                    full_snapshot.records, ("completed", "noop"), strict=True
                )
            ],
        }
    )
    compact_agents = load_done_agents_from_compact_snapshot(compact_snapshot, {}, {})
    assert len(full_agents) == len(compact_agents) == 1
    assert_parity(full_agents[0], compact_agents[0])
