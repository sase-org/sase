"""Gate-shell member artifact creation and direct projection."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from sase.core.agent_scan_wire import (
    AgentArtifactRecordWire,
    AgentMetaWire,
    AgentSessionTurnGateWire,
    AgentSessionTurnWire,
)
from sase.gate_turn.member import create_gate_turn_member
from sase.gate_turn.models import GateTurnRecord
import sase.gate_turn.store as gate_store
from sase.gate_turn.store import read_gate_turn_marker
from sase.notification_gates.model_turn import GateTurnSpec


@pytest.fixture(autouse=True)
def _sandbox_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SASE_HOME", str(tmp_path / ".sase"))


def test_create_gate_turn_member_projects_gate_metadata() -> None:
    shell = GateTurnSpec.from_mapping(
        {
            "pending_status": "WAIT",
            "settled_status": "DONE",
            "accent": "#00D7AF",
            "next": {
                "prompt": "continue",
                "fork": "shell",
                "model": "gpt-5",
                "output": ["results", "tail"],
            },
        },
        branches=(("accept",),),
    )

    artifacts_dir = create_gate_turn_member(
        "proj",
        {
            "name": "lane--0",
            "agent_session": "lane",
            "model": "gpt-5",
            "workspace_dir": "/work/lane",
            "agent_clan": "clan-a",
            "vcs_ref": ["gh", "sase"],
        },
        lane="lane",
        suffix="--gate",
        prev_artifacts_timestamp="20260812120000",
        workspace_num=7,
        gate_id="gate-1",
        gate_kind="custom",
        label="Review deploy",
        reason="wait for reviewer",
        creator_agent="lane--0",
        timeout_seconds=86400.0,
        request_fingerprint="abc123",
        turn=shell,
    )

    meta = json.loads((Path(artifacts_dir) / "agent_meta.json").read_text())
    assert meta["name"] == "lane--gate"
    assert meta["turn_kind"] == "gate"
    assert meta["agent_session_role"] == "gate"
    assert "agent_family_role" not in meta
    assert meta["gate_id"] == "gate-1"
    assert meta["gate_state"] == "pending"
    assert meta["gate_start_status"] == "WAIT"
    assert meta["gate_stop_status"] == "DONE"
    assert meta["gate_next_action"] == "continue"
    assert meta["gate_next_fork"] == "turn"
    assert meta["gate_next_model"] == "gpt-5"
    assert meta["gate_next_output"] == "results,tail"
    assert meta["pid"] is None
    assert "process_identity" not in meta
    assert meta["proc_id"] is None
    workflow_state = json.loads(
        (Path(artifacts_dir) / "workflow_state.json").read_text()
    )
    assert workflow_state["pid"] is None
    assert "process_identity" not in workflow_state
    assert meta["vcs_ref"] == ["gh", "sase"]

    record = read_gate_turn_marker("proj", artifacts_dir)
    assert record is not None
    assert record.gate_id == "gate-1"
    assert record.member_agent_name == "lane--gate"
    assert record.status_bucket == "Stopped"
    assert record.next_action == "continue"
    assert record.next_fork == "turn"
    assert record.next_output == "results,tail"


def test_create_gate_turn_member_inherits_explicit_zero_queue_weight() -> None:
    shell = GateTurnSpec.from_mapping(
        {
            "pending_status": "WAIT",
            "settled_status": "DONE",
            "accent": "#00D7AF",
            "next": {
                "prompt": "continue",
                "fork": "shell",
                "output": ["tail"],
            },
        },
        branches=(("accept",),),
    )

    artifacts_dir = create_gate_turn_member(
        "proj",
        {
            "name": "lane--0",
            "agent_session": "lane",
            "queue_weight": 0.0,
            "queue_weight_explicit": True,
        },
        lane="lane",
        suffix="--gate",
        prev_artifacts_timestamp="20260812120000",
        workspace_num=7,
        gate_id="gate-zero",
        gate_kind="custom",
        label="Review deploy",
        reason="wait for reviewer",
        creator_agent="lane--0",
        timeout_seconds=86400.0,
        request_fingerprint="abc123",
        turn=shell,
    )

    meta = json.loads((Path(artifacts_dir) / "agent_meta.json").read_text())
    assert meta["queue_weight"] == 0.0
    assert meta["queue_weight_explicit"] is True


@pytest.mark.parametrize(
    ("kind", "stop_status", "bucket"),
    [
        ("approval", "TALE APPROVED", "Running"),
        ("question", "ANSWERED", "Running"),
        # A custom gate's label is free text, not a handoff.
        ("custom", "ANSWERED", "Done"),
    ],
)
def test_answered_gate_record_bucket_depends_on_kind(
    kind: str, stop_status: str, bucket: str
) -> None:
    record = GateTurnRecord(
        gate_id="gate-1",
        member_agent_name="lane--gate",
        lane="lane",
        project_name="proj",
        artifacts_dir="/tmp/artifacts",
        timestamp="20260828120000",
        kind=kind,
        gate_state="answered",
        start_status="TALE",
        stop_status=stop_status,
        accent="#FF87AF",
        label="Review tale",
        reason="wait",
        creator_agent="lane--0",
        bundle_path="/tmp/bundle",
        notification_id="notif-1",
        timeout_seconds=86400.0,
        request_fingerprint=None,
        workspace_policy="inherit",
    )

    assert record.status_bucket == bucket


def test_list_gate_turns_orders_tied_timestamps_deterministically(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def wire(path: str) -> AgentArtifactRecordWire:
        return AgentArtifactRecordWire(
            project_name="proj",
            project_dir="/tmp/proj",
            project_file="/tmp/proj/proj.sase",
            workflow_dir_name="ace-run",
            artifact_dir=path,
            timestamp="20260812120000",
            agent_meta=AgentMetaWire(
                name=Path(path).name,
                agent_session="lane",
                agent_session_role="gate",
                agent_session_turn=AgentSessionTurnWire(
                    kind="gate",
                    id="gate-1",
                    state="pending",
                    gate=AgentSessionTurnGateWire(kind="custom"),
                ),
            ),
        )

    monkeypatch.setattr(
        gate_store,
        "project_records",
        lambda project_name: [
            wire("/tmp/proj/artifacts/ace-run/20260812120000-a"),
            wire("/tmp/proj/artifacts/ace-run/20260812120000-b"),
        ],
    )

    records = gate_store.list_gate_turns(project="proj")
    assert [record.artifacts_dir for record in records] == [
        "/tmp/proj/artifacts/ace-run/20260812120000-b",
        "/tmp/proj/artifacts/ace-run/20260812120000-a",
    ]
    assert gate_store.find_gate_turn_by_gate_id("proj", "gate-1") == records[0]


def _gate_wire(path: str, gate_id: str = "gate-1") -> AgentArtifactRecordWire:
    return AgentArtifactRecordWire(
        project_name="proj",
        project_dir="/tmp/proj",
        project_file="/tmp/proj/proj.sase",
        workflow_dir_name="ace-run",
        artifact_dir=path,
        timestamp="20260812120000",
        agent_meta=AgentMetaWire(
            name=Path(path).name,
            agent_session="lane",
            agent_session_role="gate",
            agent_session_turn=AgentSessionTurnWire(
                kind="gate",
                id=gate_id,
                state="pending",
                gate=AgentSessionTurnGateWire(kind="custom"),
            ),
        ),
    )


def _fail(*_args: object, **_kwargs: object) -> None:
    raise AssertionError("this lookup path must not run")


def test_find_gate_turn_by_gate_id_uses_indexed_lookup_when_index_exists(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """A healthy index resolves through the Rust binding, never the scan."""
    index_path = tmp_path / "agent_artifact_index.sqlite"
    index_path.write_bytes(b"")
    monkeypatch.setattr(
        gate_store, "default_agent_artifact_index_path", lambda: index_path
    )
    wire = _gate_wire("/tmp/proj/artifacts/ace-run/20260812120000")
    calls: list[tuple[Path, str | None, str]] = []

    def fake_lookup(
        index: Path, project_name: str | None, gate_id: str
    ) -> AgentArtifactRecordWire:
        calls.append((index, project_name, gate_id))
        return wire

    monkeypatch.setattr(gate_store, "_rust_find_gate_turn_by_gate_id", fake_lookup)
    monkeypatch.setattr(gate_store, "project_records", _fail)

    record = gate_store.find_gate_turn_by_gate_id("proj", "gate-1")
    assert record is not None
    assert record.artifacts_dir == wire.artifact_dir
    assert calls == [(index_path, "proj", "gate-1")]


def test_find_gate_turn_by_gate_id_indexed_miss_is_authoritative(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """A clean miss from a healthy index must not fall back to a full scan."""
    index_path = tmp_path / "agent_artifact_index.sqlite"
    index_path.write_bytes(b"")
    monkeypatch.setattr(
        gate_store, "default_agent_artifact_index_path", lambda: index_path
    )
    monkeypatch.setattr(
        gate_store, "_rust_find_gate_turn_by_gate_id", lambda *a, **k: None
    )
    monkeypatch.setattr(gate_store, "project_records", _fail)

    assert gate_store.find_gate_turn_by_gate_id("proj", "no-such-gate") is None


def test_find_gate_turn_by_gate_id_falls_back_when_index_unusable(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """A stale binding or corrupt index still resolves via the full scan."""
    index_path = tmp_path / "agent_artifact_index.sqlite"
    index_path.write_bytes(b"")
    monkeypatch.setattr(
        gate_store, "default_agent_artifact_index_path", lambda: index_path
    )

    def broken_lookup(*_args: object, **_kwargs: object) -> None:
        raise RuntimeError("index corrupt")

    monkeypatch.setattr(gate_store, "_rust_find_gate_turn_by_gate_id", broken_lookup)
    wire = _gate_wire("/tmp/proj/artifacts/ace-run/20260812120000")
    monkeypatch.setattr(gate_store, "project_records", lambda project_name: [wire])

    record = gate_store.find_gate_turn_by_gate_id("proj", "gate-1")
    assert record is not None
    assert record.artifacts_dir == wire.artifact_dir


def test_find_gate_turn_by_gate_id_skips_indexed_lookup_when_index_missing(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """A never-built index skips straight to the full scan, matching the
    prior full-history behavior for this rare, one-time-per-host case."""
    monkeypatch.setattr(
        gate_store,
        "default_agent_artifact_index_path",
        lambda: tmp_path / "agent_artifact_index.sqlite",
    )
    monkeypatch.setattr(gate_store, "_rust_find_gate_turn_by_gate_id", _fail)
    monkeypatch.setattr(gate_store, "project_records", lambda project_name: [])

    assert gate_store.find_gate_turn_by_gate_id("proj", "gate-1") is None
