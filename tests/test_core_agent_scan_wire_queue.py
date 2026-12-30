from __future__ import annotations

import json
from typing import Any

import pytest

from sase.core.agent_scan_wire import (
    AGENT_SCAN_WIRE_SCHEMA_VERSION,
    agent_scan_wire_from_dict,
    agent_scan_wire_to_json_dict,
)
from sase.macro.queue_directive import resolve_authored_queue_capacity_multiplier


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


def _wire(**markers: Any) -> dict[str, Any]:
    return {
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
                **markers,
            }
        ],
    }


def test_capacity_multiplier_survives_a_json_round_trip() -> None:
    """The serialized form writes both integer keys as null."""
    first = agent_scan_wire_from_dict(
        _wire(
            agent_meta={"queue_capacity_multiplier": 1.5},
            waiting={"queue_capacity_multiplier": 0.6},
        )
    )
    payload = json.loads(json.dumps(agent_scan_wire_to_json_dict(first)))
    assert payload["records"][0]["waiting"]["queue_capacity"] is None

    (record,) = agent_scan_wire_from_dict(payload).records
    assert record.agent_meta is not None and record.waiting is not None
    assert record.agent_meta.queue_capacity_multiplier == 1.5
    assert record.waiting.queue_capacity_multiplier == 0.6


@pytest.mark.parametrize("marker", ["agent_meta", "waiting"])
@pytest.mark.parametrize("key", ["queue_capacity", "wait_runners"])
@pytest.mark.parametrize(
    ("integer", "expected_capacity", "expected_multiplier"),
    [
        (None, None, 0.6),
        (0, 0, None),
        (4, 4, None),
        ("bad", None, None),
        (-1, None, None),
        (False, None, None),
    ],
)
def test_only_a_null_integer_lets_the_multiplier_through(
    marker: str,
    key: str,
    integer: object,
    expected_capacity: int | None,
    expected_multiplier: float | None,
) -> None:
    marker_payload = {
        key: integer,
        f"{key}_explicit": False,
        "queue_capacity_multiplier": 0.6,
    }
    assert (
        resolve_authored_queue_capacity_multiplier(marker_payload)
        == expected_multiplier
    )

    snapshot = agent_scan_wire_from_dict(_wire(**{marker: marker_payload}))
    (record,) = snapshot.records
    parsed = getattr(record, marker)
    assert parsed is not None
    assert parsed.queue_capacity == expected_capacity
    assert parsed.queue_capacity_multiplier == expected_multiplier

    round_tripped = agent_scan_wire_from_dict(agent_scan_wire_to_json_dict(snapshot))
    (rt_record,) = round_tripped.records
    rt_parsed = getattr(rt_record, marker)
    assert rt_parsed is not None
    assert rt_parsed.queue_capacity == expected_capacity
    assert rt_parsed.queue_capacity_multiplier == expected_multiplier
