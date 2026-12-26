"""Named-agent lookup: verdict passthrough, waiting, gates, and fail-closed reads."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from sase.agent import (
    _host_completion_history,
    _host_completion_verdict,
    host_completion,
)
from tests._host_completion_fakes import patch_projects_root, snapshot


def _record(
    name: str = "worker",
    artifact_dir: str | None = None,
    agent_session: str | None = None,
) -> SimpleNamespace:
    if artifact_dir is None:
        artifact_dir = f"/projects/demo/artifacts/ace-run/{name}"
    return SimpleNamespace(
        artifact_dir=artifact_dir,
        project_name="demo",
        agent_meta=SimpleNamespace(
            name=name,
            agent_session=agent_session,
            agent_clan=None,
        ),
    )


def test_lookup_returns_none_when_the_named_agent_is_absent(monkeypatch) -> None:
    monkeypatch.setattr(host_completion, "find_named_agent", lambda *_a, **_k: None)
    assert host_completion.lookup("missing") is None


def test_lookup_returns_unknown_when_session_history_is_incomplete(monkeypatch) -> None:
    record = _record()
    monkeypatch.setattr(
        host_completion,
        "find_named_agent",
        lambda *_a, **_k: SimpleNamespace(
            name="worker", artifacts_dir=record.artifact_dir
        ),
    )
    patch_projects_root(monkeypatch, "/projects")
    monkeypatch.setattr(
        host_completion,
        "scan_agent_artifact_dirs",
        lambda *_a, **_k: snapshot(records=[record]),
    )
    monkeypatch.setattr(
        _host_completion_history,
        "query_agent_artifact_index",
        lambda *_a, **_k: snapshot(records=[record], complete=False),
    )
    monkeypatch.setattr(
        _host_completion_verdict,
        "require_rust_binding",
        lambda *_a, **_k: (_ for _ in ()).throw(AssertionError("must fail closed")),
    )

    assert host_completion.lookup("worker").verdict == "unknown"


def test_lookup_returns_unknown_when_index_source_is_not_reconciled(
    monkeypatch,
) -> None:
    record = _record()
    monkeypatch.setattr(
        host_completion,
        "find_named_agent",
        lambda *_a, **_k: SimpleNamespace(
            name="worker", artifacts_dir=record.artifact_dir
        ),
    )
    patch_projects_root(monkeypatch, "/projects")
    monkeypatch.setattr(
        host_completion,
        "scan_agent_artifact_dirs",
        lambda *_a, **_k: snapshot(records=[record]),
    )
    stale = snapshot(records=[record])
    stale.index_completeness.source_reconciled = False
    monkeypatch.setattr(
        _host_completion_history,
        "query_agent_artifact_index",
        lambda *_a, **_k: stale,
    )
    monkeypatch.setattr(
        _host_completion_verdict,
        "require_rust_binding",
        lambda *_a, **_k: (_ for _ in ()).throw(AssertionError("must fail closed")),
    )

    assert host_completion.lookup("worker").verdict == "unknown"


def test_lookup_passes_full_session_records_to_the_core_binding(monkeypatch) -> None:
    record = _record()
    successor = _record("worker--1")
    unrelated = _record("workerish--1")
    monkeypatch.setattr(
        host_completion,
        "find_named_agent",
        lambda *_a, **_k: SimpleNamespace(
            name="worker", artifacts_dir=record.artifact_dir
        ),
    )
    patch_projects_root(monkeypatch, "/projects")
    monkeypatch.setattr(
        host_completion,
        "scan_agent_artifact_dirs",
        lambda *_a, **_k: snapshot(records=[record]),
    )
    query_calls = []

    def query_index(_path, _root, query):
        query_calls.append(query)
        return snapshot(records=[record, successor, unrelated])

    monkeypatch.setattr(
        _host_completion_history, "query_agent_artifact_index", query_index
    )
    monkeypatch.setattr(
        _host_completion_verdict,
        "agent_scan_wire_to_json_dict",
        lambda records: [
            {"artifact_dir": row.artifact_dir, "name": row.agent_meta.name}
            for row in records
        ],
    )
    calls: list[list[dict[str, str]]] = []

    def verdict_binding(records: list[dict[str, str]]) -> dict[str, object]:
        calls.append(records)
        return {
            "verdict": "settled",
            "outcome": "completed",
            "finalizer_status": "success",
            "commits": ["abc123"],
            "artifacts": ["/tmp/result.patch"],
            "host": "athena",
            "model": "gpt-test",
            "launched_at": "20261216120000",
            "ended_at": 1797441600.0,
            "latest_turn": "worker--1",
        }

    monkeypatch.setattr(
        _host_completion_verdict,
        "require_rust_binding",
        lambda name: verdict_binding if name == "host_completion_verdict" else None,
    )

    result = host_completion.lookup("worker")

    assert result is not None
    assert result.verdict == "settled"
    assert result.commits == ("abc123",)
    assert result.latest_turn == "worker--1"
    assert calls == [
        [
            {"artifact_dir": record.artifact_dir, "name": "worker"},
            {"artifact_dir": successor.artifact_dir, "name": "worker--1"},
        ]
    ]
    assert query_calls[0].freshness == "revalidate"
    assert query_calls[0].include_full_history is True
    assert query_calls[0].candidate_filter["filters"][1] == {
        "kind": "any",
        "filters": [
            {"kind": "equals", "field": "agent_name", "value": "worker"},
            {"kind": "equals", "field": "agent_session", "value": "worker"},
            {"kind": "contains", "field": "agent_name", "value": "worker"},
        ],
    }


@pytest.mark.parametrize(
    "verdict",
    ["running", "needs_you", "settled", "finalizer_failed", "failed", "unknown"],
)
def test_lookup_exposes_each_core_verdict(monkeypatch, verdict: str) -> None:
    record = _record()
    monkeypatch.setattr(
        host_completion,
        "find_named_agent",
        lambda *_a, **_k: SimpleNamespace(
            name="worker", artifacts_dir=record.artifact_dir
        ),
    )
    patch_projects_root(monkeypatch, "/projects")
    monkeypatch.setattr(
        host_completion,
        "scan_agent_artifact_dirs",
        lambda *_a, **_k: snapshot(records=[record]),
    )
    monkeypatch.setattr(
        _host_completion_history,
        "query_agent_artifact_index",
        lambda *_a, **_k: snapshot(records=[record]),
    )
    monkeypatch.setattr(
        _host_completion_verdict,
        "agent_scan_wire_to_json_dict",
        lambda _records: [],
    )
    monkeypatch.setattr(
        _host_completion_verdict,
        "require_rust_binding",
        lambda _name: lambda _records: {"verdict": verdict},
    )

    result = host_completion.lookup("worker")

    assert result is not None
    assert result.verdict == verdict


def test_lookup_degrades_named_lookup_errors_to_unknown(monkeypatch) -> None:
    def unavailable(*_args, **_kwargs):
        raise RuntimeError("index unavailable")

    monkeypatch.setattr(host_completion, "find_named_agent", unavailable)
    assert host_completion.lookup("worker").verdict == "unknown"


def test_lookup_populates_waiting_boolean_from_verdict(monkeypatch) -> None:
    record = _record()
    monkeypatch.setattr(
        host_completion,
        "find_named_agent",
        lambda *_a, **_k: SimpleNamespace(
            name="worker", artifacts_dir=record.artifact_dir
        ),
    )
    patch_projects_root(monkeypatch, "/projects")
    monkeypatch.setattr(
        host_completion,
        "scan_agent_artifact_dirs",
        lambda *_a, **_k: snapshot(records=[record]),
    )
    monkeypatch.setattr(
        _host_completion_history,
        "query_agent_artifact_index",
        lambda *_a, **_k: snapshot(records=[record]),
    )
    monkeypatch.setattr(
        _host_completion_verdict,
        "agent_scan_wire_to_json_dict",
        lambda _records: [],
    )
    monkeypatch.setattr(
        _host_completion_verdict,
        "require_rust_binding",
        lambda _name: lambda _records: {"verdict": "running", "waiting": True},
    )

    result = host_completion.lookup("worker")
    assert result is not None
    assert result.verdict == "running"
    assert result.waiting is True


@pytest.mark.parametrize(
    ("verdict", "expected_gate_id", "expected_notification_id", "expected_kind"),
    [
        ("needs_you", "gate-1", "notification-1", "plan"),
        ("running", None, None, None),
        ("settled", None, None, None),
    ],
)
def test_lookup_exposes_pending_gate_identity_only_while_needs_you(
    monkeypatch,
    verdict: str,
    expected_gate_id: str | None,
    expected_notification_id: str | None,
    expected_kind: str | None,
) -> None:
    record = _record()
    monkeypatch.setattr(
        host_completion,
        "find_named_agent",
        lambda *_a, **_k: SimpleNamespace(
            name="worker", artifacts_dir=record.artifact_dir
        ),
    )
    patch_projects_root(monkeypatch, "/projects")
    monkeypatch.setattr(
        host_completion,
        "scan_agent_artifact_dirs",
        lambda *_a, **_k: snapshot(records=[record]),
    )
    monkeypatch.setattr(
        _host_completion_history,
        "query_agent_artifact_index",
        lambda *_a, **_k: snapshot(records=[record]),
    )
    monkeypatch.setattr(
        _host_completion_verdict,
        "agent_scan_wire_to_json_dict",
        lambda _records: [],
    )
    monkeypatch.setattr(
        _host_completion_verdict,
        "require_rust_binding",
        lambda _name: (
            lambda _records: {
                "verdict": verdict,
                "pending_gate_id": "gate-1",
                "pending_notification_id": "notification-1",
                "pending_gate_kind": "plan",
            }
        ),
    )

    result = host_completion.lookup("worker")

    assert result is not None
    assert result.pending_gate_id == expected_gate_id
    assert result.pending_notification_id == expected_notification_id
    assert result.pending_gate_kind == expected_kind


def test_lookup_leaves_pending_gate_identity_empty_when_core_has_no_gate_turn(
    monkeypatch,
) -> None:
    record = _record()
    monkeypatch.setattr(
        host_completion,
        "find_named_agent",
        lambda *_a, **_k: SimpleNamespace(
            name="worker", artifacts_dir=record.artifact_dir
        ),
    )
    patch_projects_root(monkeypatch, "/projects")
    monkeypatch.setattr(
        host_completion,
        "scan_agent_artifact_dirs",
        lambda *_a, **_k: snapshot(records=[record]),
    )
    monkeypatch.setattr(
        _host_completion_history,
        "query_agent_artifact_index",
        lambda *_a, **_k: snapshot(records=[record]),
    )
    monkeypatch.setattr(
        _host_completion_verdict,
        "agent_scan_wire_to_json_dict",
        lambda _records: [],
    )
    monkeypatch.setattr(
        _host_completion_verdict,
        "require_rust_binding",
        lambda _name: lambda _records: {"verdict": "needs_you"},
    )

    result = host_completion.lookup("worker")

    assert result is not None
    assert result.pending_gate_id is None
    assert result.pending_notification_id is None
    assert result.pending_gate_kind is None
