from __future__ import annotations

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


def test_finalizer_status_is_trailing_wire_field() -> None:
    """Additive wire fields stay last so older payloads keep key order."""
    names = [field.name for field in fields(AgentMetaWire)]
    assert names[-20:] == [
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
        "launch_bead_id",
        "launch_bead_close_event",
        "agent_role",
        "role_grant",
        "queue_roles",
        "role_capacity",
        "urgency_level",
        "urgency_source",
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
    assert AgentMetaWire().launch_bead_id is None
    assert AgentMetaWire().launch_bead_close_event is None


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
