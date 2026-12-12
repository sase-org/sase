from __future__ import annotations

import copy

from sase.core.agent_scan_wire import (
    AGENT_SCAN_WIRE_SCHEMA_VERSION,
    agent_scan_wire_from_dict,
    agent_scan_wire_to_json_dict,
)


def test_legacy_metadata_tag_hydrates_canonical_tribe_only() -> None:
    snapshot = agent_scan_wire_from_dict(
        {
            "schema_version": AGENT_SCAN_WIRE_SCHEMA_VERSION,
            "projects_root": "/tmp/projects",
            "records": [
                {
                    "project_name": "proj",
                    "project_dir": "/tmp/projects/proj",
                    "project_file": "/tmp/projects/proj/proj.sase",
                    "workflow_dir_name": "ace-run",
                    "artifact_dir": "/tmp/projects/proj/artifacts/ace-run/1",
                    "timestamp": "1",
                    "agent_meta": {"tag": "legacy"},
                }
            ],
        }
    )

    assert snapshot.records[0].agent_meta is not None
    assert snapshot.records[0].agent_meta.tribe == "legacy"
    serialized = agent_scan_wire_to_json_dict(snapshot)
    metadata = serialized["records"][0]["agent_meta"]
    assert metadata["tribe"] == "legacy"
    assert "tag" not in metadata


def test_scan_wire_rehydration_does_not_mutate_legacy_source_payload() -> None:
    payload = {
        "schema_version": AGENT_SCAN_WIRE_SCHEMA_VERSION,
        "projects_root": "/tmp/projects",
        "records": [
            {
                "project_name": "myproj",
                "project_dir": "/tmp/projects/myproj",
                "project_file": "/tmp/projects/myproj/myproj.sase",
                "workflow_dir_name": "ace-run",
                "artifact_dir": "/tmp/projects/myproj/artifacts/ace-run/20260601010101",
                "timestamp": "20260601010101",
                "agent_meta": {
                    "name": "producer",
                    "tag": "legacy",
                    "cl_name": "patch-a",
                    "wait_runners": 2,
                    "wait_runners_explicit": True,
                    # legacy agent-family spelling: pre-rename parallel marker.
                    "agent_family": "clan-a",
                    "agent_family_role": "phase",
                    "agent_family_parallel": True,
                    "plan_committed": "false",
                },
                "done": {"cl_name": "patch-b"},
                "waiting": {
                    "cl_name": "patch-c",
                    "wait_runners": 1,
                    "wait_runners_explicit": True,
                },
                "prompt_steps": [],
                "has_done_marker": True,
            }
        ],
    }
    original = copy.deepcopy(payload)

    snapshot = agent_scan_wire_from_dict(payload)

    assert payload == original
    record = snapshot.records[0]
    assert record.agent_meta is not None
    assert record.agent_meta.tribe == "legacy"
    assert record.agent_meta.patch_name == "patch-a"
    assert record.agent_meta.queue_capacity == 2
    assert record.agent_meta.queue_capacity_explicit is True
    assert record.agent_meta.agent_clan == "clan-a"
    assert record.agent_meta.agent_session is None
    assert record.agent_meta.agent_session_role is None
    assert record.agent_meta.plan_committed is None
    assert record.done is not None
    assert record.done.patch_name == "patch-b"
    assert record.waiting is not None
    assert record.waiting.patch_name == "patch-c"
    assert record.waiting.queue_capacity == 1


def test_rehydration_ignores_unknown_marker_keys() -> None:
    """A newer Rust core (or marker files written by a newer sase) may carry
    fields this reader does not know yet; they must be dropped, not raise.

    Regression guard for the released-pair crash where ``sase-core-rs``
    0.3.4 added ``video_paths`` to the done-marker wire and every published
    sase TUI died with ``TypeError`` on scan rehydration.
    """
    snapshot = agent_scan_wire_from_dict(
        {
            "schema_version": AGENT_SCAN_WIRE_SCHEMA_VERSION,
            "projects_root": "/tmp/projects",
            "options": {"added_by_newer_writer": True},
            "stats": {"added_by_newer_writer": 7},
            "records": [
                {
                    "project_name": "myproj",
                    "project_dir": "/tmp/projects/myproj",
                    "project_file": "/tmp/projects/myproj/myproj.sase",
                    "workflow_dir_name": "ace-run",
                    "artifact_dir": "/tmp/projects/myproj/artifacts/ace-run/20260601010101",
                    "timestamp": "20260601010101",
                    "agent_meta": {
                        "name": "producer",
                        "added_by_newer_writer": "ignored",
                    },
                    "done": {
                        "outcome": "completed",
                        "cl_name": "myproj",
                        "source_machine": "apollo",
                        "added_by_newer_writer": ["ignored"],
                    },
                    "running": {"pid": 123, "added_by_newer_writer": None},
                    "waiting": {"added_by_newer_writer": 1},
                    "pending_question": {"added_by_newer_writer": 1},
                    "workflow_state": {
                        "cl_name": "myproj",
                        "added_by_newer_writer": 1,
                        "steps": [
                            {"name": "main", "added_by_newer_writer": 1},
                        ],
                    },
                    "plan_path": {"added_by_newer_writer": 1},
                    "prompt_steps": [
                        {
                            "file_name": "prompt_step_main.json",
                            "added_by_newer_writer": 1,
                        }
                    ],
                    "raw_prompt_snippet": None,
                    "has_done_marker": True,
                }
            ],
        }
    )

    record = snapshot.records[0]
    assert record.done is not None
    assert record.done.outcome == "completed"
    assert record.done.cl_name == "myproj"
    assert record.done.source_machine == "apollo"
    assert record.running is not None
    assert record.running.pid == 123
    assert record.agent_meta is not None
    assert record.agent_meta.name == "producer"
    assert record.workflow_state is not None
    assert record.workflow_state.cl_name == "myproj"
    assert [step.name for step in record.workflow_state.steps] == ["main"]
    assert [step.file_name for step in record.prompt_steps] == ["prompt_step_main.json"]
    assert not hasattr(record.done, "added_by_newer_writer")
    payload = agent_scan_wire_to_json_dict(snapshot)
    assert payload["records"][0]["done"]["source_machine"] == "apollo"
