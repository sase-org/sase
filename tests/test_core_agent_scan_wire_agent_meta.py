from __future__ import annotations

import copy
from dataclasses import fields

from sase.core.agent_scan_wire import (
    AGENT_SCAN_WIRE_SCHEMA_VERSION,
    AgentMetaWire,
    agent_scan_wire_from_dict,
    agent_scan_wire_to_json_dict,
)


def test_clan_context_round_trips_with_source_identity() -> None:
    snapshot = agent_scan_wire_from_dict(
        {
            "schema_version": AGENT_SCAN_WIRE_SCHEMA_VERSION,
            "projects_root": "/tmp/projects",
            "records": [],
            "clan_context": [
                {
                    "agent_clan": "toobig-0",
                    "agent_clan_generation": "g1",
                    "clan_tribe": "chop",
                    "clan_summary": "Chop generation",
                    "clan_tribe_source_launch_timestamp": "20260701000000",
                    "clan_tribe_source_identity": "/tmp/declarer",
                    "clan_summary_source_launch_timestamp": "20260701000000",
                    "clan_summary_source_identity": "/tmp/declarer",
                }
            ],
        }
    )

    assert snapshot.clan_context[0].clan_tribe == "chop"
    assert snapshot.clan_context[0].clan_summary == "Chop generation"
    assert agent_scan_wire_to_json_dict(snapshot)["clan_context"] == [
        {
            "agent_clan": "toobig-0",
            "agent_clan_generation": "g1",
            "clan_tribe": "chop",
            "clan_summary": "Chop generation",
            "clan_tribe_source_launch_timestamp": "20260701000000",
            "clan_tribe_source_identity": "/tmp/declarer",
            "clan_summary_source_launch_timestamp": "20260701000000",
            "clan_summary_source_identity": "/tmp/declarer",
        }
    ]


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


def test_agent_meta_queue_weight_round_trip() -> None:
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
                    "agent_meta": {
                        "queue_weight": 0.25,
                        "queue_weight_explicit": True,
                    },
                    "waiting": {
                        "queue_weight": 0.5,
                        "queue_weight_explicit": True,
                    },
                }
            ],
        }
    )

    record = snapshot.records[0]
    assert record.agent_meta is not None
    assert record.waiting is not None
    assert record.agent_meta.queue_weight == 0.25
    assert record.agent_meta.queue_weight_explicit is True
    assert record.waiting.queue_weight == 0.5
    assert record.waiting.queue_weight_explicit is True


def test_capacity_multiplier_round_trips_and_integer_wins_conflicts() -> None:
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
                    "agent_meta": {"queue_capacity_multiplier": 1.5},
                    "waiting": {"queue_capacity_multiplier": 1.25},
                },
                {
                    "project_name": "proj",
                    "project_dir": "/tmp/projects/proj",
                    "project_file": "/tmp/projects/proj/proj.sase",
                    "workflow_dir_name": "ace-run",
                    "artifact_dir": "/tmp/projects/proj/artifacts/ace-run/2",
                    "timestamp": "2",
                    "agent_meta": {
                        "queue_capacity": 4,
                        "queue_capacity_explicit": True,
                        "queue_capacity_multiplier": 1.5,
                    },
                },
            ],
        }
    )

    multiplier_record, integer_record = snapshot.records
    assert multiplier_record.agent_meta is not None
    assert multiplier_record.waiting is not None
    assert multiplier_record.agent_meta.queue_capacity_multiplier == 1.5
    assert multiplier_record.waiting.queue_capacity_multiplier == 1.25
    assert integer_record.agent_meta is not None
    assert integer_record.agent_meta.queue_capacity == 4
    assert integer_record.agent_meta.queue_capacity_multiplier is None

    serialized = agent_scan_wire_to_json_dict(snapshot)
    assert serialized["records"][0]["waiting"]["queue_capacity_multiplier"] == 1.25
    assert serialized["records"][1]["agent_meta"]["queue_capacity_multiplier"] is None


def test_agent_meta_output_variables_round_trip_with_legacy_parallel_meta() -> None:
    snapshot = agent_scan_wire_from_dict(
        {
            "schema_version": AGENT_SCAN_WIRE_SCHEMA_VERSION,
            "projects_root": "/tmp/projects",
            "options": {},
            "stats": {},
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
                        # legacy agent-family spelling: pre-rename parallel
                        # markers still hydrate as an agent clan.
                        "agent_family": "legacy_clan",
                        "agent_family_role": "phase",
                        "agent_family_parallel": True,
                        "clan_summary": "[bold]Research[/bold]",
                        "output_path": "/tmp/producer.log",
                        "linked_repos": [
                            {
                                "name": "sase-core",
                                "workspace_dir": "/tmp/sase-core_7",
                                "workspace_strategy": "suffix",
                            }
                        ],
                        "output_variables": {
                            "attempts": 2,
                            "duration_s": 42.5,
                            "findings": [
                                {
                                    "file": "src/a.py",
                                    "severity": "high",
                                },
                                {
                                    "file": "src/b.py",
                                    "severity": "low",
                                },
                            ],
                            "missing": None,
                            "passed": True,
                            "report_path": "/tmp/report.md",
                            "status": "ok",
                            "suites": ["unit", "integration"],
                        },
                    },
                    "done": None,
                    "running": None,
                    "waiting": None,
                    "pending_question": None,
                    "workflow_state": None,
                    "plan_path": None,
                    "prompt_steps": [],
                    "raw_prompt_snippet": None,
                    "has_done_marker": False,
                }
            ],
        }
    )

    record = snapshot.records[0]
    assert record.agent_meta is not None
    assert record.agent_meta.agent_session_parallel is True
    assert record.agent_meta.agent_clan == "legacy_clan"
    assert record.agent_meta.clan_summary == "[bold]Research[/bold]"
    assert record.agent_meta.agent_session is None
    assert record.agent_meta.agent_session_role is None
    assert record.agent_meta.output_variables == {
        "attempts": 2,
        "duration_s": 42.5,
        "findings": [
            {"file": "src/a.py", "severity": "high"},
            {"file": "src/b.py", "severity": "low"},
        ],
        "missing": None,
        "passed": True,
        "report_path": "/tmp/report.md",
        "status": "ok",
        "suites": ["unit", "integration"],
    }
    assert record.agent_meta.output_path == "/tmp/producer.log"
    assert record.agent_meta.linked_repos == [
        {
            "name": "sase-core",
            "workspace_dir": "/tmp/sase-core_7",
            "workspace_strategy": "suffix",
        }
    ]
    payload = agent_scan_wire_to_json_dict(snapshot)
    assert payload["records"][0]["agent_meta"]["agent_session_parallel"] is True
    assert payload["records"][0]["agent_meta"]["agent_clan"] == "legacy_clan"
    assert payload["records"][0]["agent_meta"]["clan_summary"] == (
        "[bold]Research[/bold]"
    )
    assert payload["records"][0]["agent_meta"]["agent_session"] is None
    assert payload["records"][0]["agent_meta"]["linked_repos"] == [
        {
            "name": "sase-core",
            "workspace_dir": "/tmp/sase-core_7",
            "workspace_strategy": "suffix",
        }
    ]
    assert payload["records"][0]["agent_meta"]["output_variables"] == {
        "attempts": 2,
        "duration_s": 42.5,
        "findings": [
            {"file": "src/a.py", "severity": "high"},
            {"file": "src/b.py", "severity": "low"},
        ],
        "missing": None,
        "passed": True,
        "report_path": "/tmp/report.md",
        "status": "ok",
        "suites": ["unit", "integration"],
    }
    assert payload["records"][0]["agent_meta"]["agent_session_parallel"] is True
    assert payload["records"][0]["agent_meta"]["output_path"] == "/tmp/producer.log"


def test_agent_meta_clan_field_order_matches_rust_wire() -> None:
    names = [field.name for field in fields(AgentMetaWire)]
    workflow_index = names.index("workflow_name")
    assert names[workflow_index : workflow_index + 8] == [
        "workflow_name",
        "agent_clan",
        "agent_clan_generation",
        "clan_tribe",
        "clan_summary",
        "agent_session",
        "agent_session_role",
        "agent_session_parallel",
    ]


def test_explicit_agent_clan_preserves_sequential_agent_session_fields() -> None:
    meta = AgentMetaWire(
        agent_clan="alpha",
        agent_clan_generation="g1",
        clan_tribe="quality",
        agent_session="alpha.session",
        agent_session_role="code",
    )
    assert meta.agent_clan == "alpha"
    assert meta.agent_clan_generation == "g1"
    assert meta.clan_tribe == "quality"
    assert meta.agent_session == "alpha.session"
    assert meta.agent_session_role == "code"


def test_agent_meta_imported_source_owner_round_trips() -> None:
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
                    "agent_meta": {
                        "name": "bob.zeus.crew--code",
                        "source_machine": "zeus",
                        "imported_source_owner": {
                            "username": "bob",
                            "machine_name": "zeus",
                        },
                    },
                }
            ],
        }
    )

    meta = snapshot.records[0].agent_meta
    assert meta is not None
    assert meta.source_machine == "zeus"
    assert meta.imported_source_owner == {
        "username": "bob",
        "machine_name": "zeus",
    }
    payload = agent_scan_wire_to_json_dict(snapshot)
    assert payload["records"][0]["agent_meta"]["source_machine"] == "zeus"


def test_agent_meta_plan_committed_preserves_true_false_and_absent() -> None:
    values = [True, False, None, "false"]
    records = []
    for index, value in enumerate(values):
        meta = {"name": f"agent-{index}"}
        if value is not None:
            meta["plan_committed"] = value
        records.append(
            {
                "project_name": "myproj",
                "project_dir": "/tmp/projects/myproj",
                "project_file": "/tmp/projects/myproj/myproj.sase",
                "workflow_dir_name": "ace-run",
                "artifact_dir": f"/tmp/projects/myproj/artifacts/ace-run/{index}",
                "timestamp": str(index),
                "agent_meta": meta,
                "prompt_steps": [],
                "has_done_marker": False,
            }
        )

    snapshot = agent_scan_wire_from_dict(
        {
            "schema_version": AGENT_SCAN_WIRE_SCHEMA_VERSION,
            "projects_root": "/tmp/projects",
            "options": {},
            "stats": {},
            "records": records,
        }
    )

    assert [
        record.agent_meta.plan_committed  # type: ignore[union-attr]
        for record in snapshot.records
    ] == [True, False, None, None]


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


def _agent_meta_with_status(raw: object) -> AgentMetaWire | None:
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
                    "agent_meta": {"finalizer_status": raw},
                }
            ],
        }
    )
    record = snapshot.records[0]
    assert record.agent_meta is not None
    return record.agent_meta


def test_finalizer_status_is_trailing_wire_field() -> None:
    """Additive wire fields stay last so older payloads keep key order."""
    names = [field.name for field in fields(AgentMetaWire)]
    assert names[-12:] == [
        "proc_id",
        "finalizer_status",
        "created_epics",
        "wait_for_epics_of",
        "wait_epic_follows",
        "auto_approve_argument",
        "autonomy",
        "auto_restart",
        "wait_turn_bindings",
        "wait_identity_targets",
        "bare_wait",
        "escalation_lineage",
    ]
    assert AgentMetaWire().finalizer_status is None
    assert AgentMetaWire().created_epics == []
    assert AgentMetaWire().wait_for_epics_of == []
    assert AgentMetaWire().wait_epic_follows == []
    assert AgentMetaWire().auto_approve_argument is None
    assert AgentMetaWire().autonomy is None
    assert AgentMetaWire().auto_restart is None
    assert AgentMetaWire().wait_turn_bindings == []
    assert AgentMetaWire().wait_identity_targets == []
    assert AgentMetaWire().bare_wait is None
    assert AgentMetaWire().escalation_lineage is None


def test_escalation_lineage_passes_through_full_and_compact_wires() -> None:
    lineage = {
        "incident_id": "inc-1",
        "trigger": "question",
        "from_rung": "@medium",
        "to_rung": "@xlarge",
        "predecessor": "demo",
    }
    snapshot = agent_scan_wire_from_dict(
        {
            "schema_version": AGENT_SCAN_WIRE_SCHEMA_VERSION,
            "projects_root": "/tmp/projects",
            "records": [
                {
                    "project_name": "proj",
                    "project_dir": "/tmp/projects/proj",
                    "project_file": "/tmp/projects/proj/project.yml",
                    "workflow_dir_name": "ace-run",
                    "artifact_dir": "/tmp/projects/proj/artifacts/ace-run/1",
                    "timestamp": "1",
                    "agent_meta": {"name": "demo--esc", "escalation_lineage": lineage},
                }
            ],
        }
    )
    meta = snapshot.records[0].agent_meta
    assert meta is not None
    assert meta.escalation_lineage == lineage

    from sase.core.agent_scan_list_conversion import _meta_from_dict

    compact = _meta_from_dict({"name": "demo--esc", "escalation_lineage": lineage})
    assert compact.escalation_lineage == lineage


def test_autonomy_record_passes_through_wire() -> None:
    """The core-owned autonomy record survives the wire untouched."""
    record = {"profile": "tale", "selection": "tale", "revision": 1}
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
                    "agent_meta": {"name": "planner", "autonomy": record},
                }
            ],
        }
    )
    meta = snapshot.records[0].agent_meta
    assert meta is not None
    assert meta.autonomy == record
    payload = agent_scan_wire_to_json_dict(meta)
    assert payload["autonomy"] == record


def test_finalizer_status_round_trip() -> None:
    meta = _agent_meta_with_status(
        {
            "schema_version": 1,
            "phase": "executing",
            "status": "failed",
            "run_id": "abc123",
            "started_at": 1727440000.0,
            "runner": {"pid": 1234, "identity": "tok"},
            "instances": [{"id": "commit", "status": "running", "op": "stitch main"}],
            "instance_count": 1,
        }
    )
    assert meta is not None
    status = meta.finalizer_status
    assert status is not None
    assert status.phase == "executing"
    assert status.status == "failed"
    assert status.run_id == "abc123"
    assert status.started_at == 1727440000.0
    assert status.runner is not None
    assert status.runner.pid == 1234
    assert [entry.id for entry in status.instances] == ["commit"]
    assert status.instance_count == 1
    payload = agent_scan_wire_to_json_dict(meta)
    assert payload["finalizer_status"]["phase"] == "executing"
    assert payload["finalizer_status"]["instances"][0]["id"] == "commit"


def test_finalizer_status_tolerance_table() -> None:
    # Valid summary with extra keys survives; unknown keys are ignored.
    meta = _agent_meta_with_status(
        {"phase": "settled", "status": "success", "future_key": "x"}
    )
    assert meta is not None
    assert meta.finalizer_status is not None
    assert meta.finalizer_status.phase == "settled"
    # Malformed nested values degrade instead of failing the meta.
    meta = _agent_meta_with_status(
        {
            "phase": "executing",
            "started_at": "not-a-number",
            "attempt": None,
            "instances": [
                {"id": "commit", "attempt": -1, "max_attempts": float("nan")},
                {"no_id": True},
                "not-a-mapping",
            ],
        }
    )
    assert meta is not None
    status = meta.finalizer_status
    assert status is not None
    assert status.started_at is None
    assert [entry.id for entry in status.instances] == ["commit"]
    assert status.instances[0].attempt is None
    assert status.instances[0].max_attempts is None
    # Oversize strings are capped at 120 characters.
    meta = _agent_meta_with_status({"phase": "x" * 200})
    assert meta is not None
    assert meta.finalizer_status is not None
    assert meta.finalizer_status.phase == "x" * 120
    # At most 16 instances are kept.
    meta = _agent_meta_with_status(
        {
            "phase": "executing",
            "instances": [{"id": f"i{n}"} for n in range(17)],
        }
    )
    assert meta is not None
    assert meta.finalizer_status is not None
    assert len(meta.finalizer_status.instances) == 16
    # A non-object value gives None.
    assert _agent_meta_with_status("executing") is not None
    assert _agent_meta_with_status("executing").finalizer_status is None  # type: ignore[union-attr]
    # A missing or empty phase gives None.
    assert _agent_meta_with_status({}).finalizer_status is None  # type: ignore[union-attr]
    assert _agent_meta_with_status({"phase": ""}).finalizer_status is None  # type: ignore[union-attr]
