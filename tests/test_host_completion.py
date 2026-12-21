from __future__ import annotations

import json
import subprocess
import sys
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

import pytest

from sase.agent import host_completion
from sase.core.agent_scan_facade import scan_agent_artifact_dirs
from sase.core.agent_scan_wire import AgentArtifactIndexCompletenessWire


def _snapshot(*, records: list[object], complete: bool = True) -> SimpleNamespace:
    return SimpleNamespace(
        records=records,
        stats=SimpleNamespace(json_decode_errors=0, os_errors=0),
        index_completeness=SimpleNamespace(
            complete_history=complete,
            source_reconciled=True,
        ),
    )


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
    monkeypatch.setattr(host_completion, "projects_root", lambda: "/projects")
    monkeypatch.setattr(
        host_completion,
        "scan_agent_artifact_dirs",
        lambda *_a, **_k: _snapshot(records=[record]),
    )
    monkeypatch.setattr(
        host_completion,
        "query_agent_artifact_index",
        lambda *_a, **_k: _snapshot(records=[record], complete=False),
    )
    monkeypatch.setattr(
        host_completion,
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
    monkeypatch.setattr(host_completion, "projects_root", lambda: "/projects")
    monkeypatch.setattr(
        host_completion,
        "scan_agent_artifact_dirs",
        lambda *_a, **_k: _snapshot(records=[record]),
    )
    stale = _snapshot(records=[record])
    stale.index_completeness.source_reconciled = False
    monkeypatch.setattr(
        host_completion,
        "query_agent_artifact_index",
        lambda *_a, **_k: stale,
    )
    monkeypatch.setattr(
        host_completion,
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
    monkeypatch.setattr(host_completion, "projects_root", lambda: "/projects")
    monkeypatch.setattr(
        host_completion,
        "scan_agent_artifact_dirs",
        lambda *_a, **_k: _snapshot(records=[record]),
    )
    query_calls = []

    def query_index(_path, _root, query):
        query_calls.append(query)
        return _snapshot(records=[record, successor, unrelated])

    monkeypatch.setattr(host_completion, "query_agent_artifact_index", query_index)
    monkeypatch.setattr(
        host_completion,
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
        host_completion,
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
    monkeypatch.setattr(host_completion, "projects_root", lambda: "/projects")
    monkeypatch.setattr(
        host_completion,
        "scan_agent_artifact_dirs",
        lambda *_a, **_k: _snapshot(records=[record]),
    )
    monkeypatch.setattr(
        host_completion,
        "query_agent_artifact_index",
        lambda *_a, **_k: _snapshot(records=[record]),
    )
    monkeypatch.setattr(
        host_completion,
        "agent_scan_wire_to_json_dict",
        lambda _records: [],
    )
    monkeypatch.setattr(
        host_completion,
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
    monkeypatch.setattr(host_completion, "projects_root", lambda: "/projects")
    monkeypatch.setattr(
        host_completion,
        "scan_agent_artifact_dirs",
        lambda *_a, **_k: _snapshot(records=[record]),
    )
    monkeypatch.setattr(
        host_completion,
        "query_agent_artifact_index",
        lambda *_a, **_k: _snapshot(records=[record]),
    )
    monkeypatch.setattr(
        host_completion,
        "agent_scan_wire_to_json_dict",
        lambda _records: [],
    )
    monkeypatch.setattr(
        host_completion,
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
    monkeypatch.setattr(host_completion, "projects_root", lambda: "/projects")
    monkeypatch.setattr(
        host_completion,
        "scan_agent_artifact_dirs",
        lambda *_a, **_k: _snapshot(records=[record]),
    )
    monkeypatch.setattr(
        host_completion,
        "query_agent_artifact_index",
        lambda *_a, **_k: _snapshot(records=[record]),
    )
    monkeypatch.setattr(
        host_completion,
        "agent_scan_wire_to_json_dict",
        lambda _records: [],
    )
    monkeypatch.setattr(
        host_completion,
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
    monkeypatch.setattr(host_completion, "projects_root", lambda: "/projects")
    monkeypatch.setattr(
        host_completion,
        "scan_agent_artifact_dirs",
        lambda *_a, **_k: _snapshot(records=[record]),
    )
    monkeypatch.setattr(
        host_completion,
        "query_agent_artifact_index",
        lambda *_a, **_k: _snapshot(records=[record]),
    )
    monkeypatch.setattr(
        host_completion,
        "agent_scan_wire_to_json_dict",
        lambda _records: [],
    )
    monkeypatch.setattr(
        host_completion,
        "require_rust_binding",
        lambda _name: lambda _records: {"verdict": "needs_you"},
    )

    result = host_completion.lookup("worker")

    assert result is not None
    assert result.pending_gate_id is None
    assert result.pending_notification_id is None
    assert result.pending_gate_kind is None


def test_lookup_research_report_accepts_only_explicit_canonical_reports(
    monkeypatch,
) -> None:
    monkeypatch.setattr(
        host_completion,
        "find_named_agent",
        lambda name, **_k: SimpleNamespace(
            name=name, artifacts_dir=f"/projects/demo/artifacts/ace-run/{name}"
        ),
    )
    rows = [
        SimpleNamespace(
            id="explicit:canon1",
            label="research:202612/my_topic/my_topic.md",
            agent_name="research.sase_1.final",
            explicit=True,
            source_path="/research/202612/my_topic/my_topic.md",
        ),
        SimpleNamespace(
            id="explicit:final_draft",
            label="research:202612/my_topic/my_topic__final.md",
            agent_name="research.sase_1.final",
            explicit=True,
            source_path="/research/202612/my_topic/my_topic__final.md",
        ),
        SimpleNamespace(
            id="explicit:cdx_draft",
            label="research:202612/my_topic/my_topic__cdx.md",
            agent_name="research.sase_1.final",
            explicit=True,
            source_path=None,
        ),
        SimpleNamespace(
            id="explicit:assets_md",
            label="research:202612/my_topic_assets/notes.md",
            agent_name="research.sase_1.final",
            explicit=True,
            source_path=None,
        ),
        SimpleNamespace(
            id="explicit:assets_sub",
            label="research:202612/my_topic/my_topic_assets/diagram.md",
            agent_name="research.sase_1.final",
            explicit=True,
            source_path=None,
        ),
        SimpleNamespace(
            id="default:implicit",
            label="research:202612/my_topic/my_topic.md",
            agent_name="research.sase_1.final",
            explicit=False,
            source_path=None,
        ),
        SimpleNamespace(
            id="explicit:wrong_owner",
            label="research:202612/other/other.md",
            agent_name="research.sase_1.linker",
            explicit=True,
            source_path=None,
        ),
        SimpleNamespace(
            id="explicit:unowned",
            label="research:202612/unowned/unowned.md",
            agent_name=None,
            explicit=True,
            source_path=None,
        ),
        SimpleNamespace(
            id="explicit:followup_canon",
            label="research:202612/second/second.md",
            agent_name="research.sase_1.final--1",
            explicit=True,
            source_path=None,
        ),
    ]
    monkeypatch.setattr(
        host_completion,
        "query_artifact_file_associations",
        lambda **_k: (rows, SimpleNamespace(missing=False)),
    )

    reports = host_completion.lookup_research_report("research.sase_1.final")
    assert [r.ref for r in reports] == [
        "file:explicit:canon1",
        "file:explicit:followup_canon",
    ]
    assert reports[0].label == "research:202612/my_topic/my_topic.md"
    assert reports[0].source_path == "/research/202612/my_topic/my_topic.md"


def test_lookup_research_clan_tracks_members_waiting_and_fail_closed(
    monkeypatch,
) -> None:
    def _clan_record(name: str, *, clan: str = "research.task_1") -> SimpleNamespace:
        return SimpleNamespace(
            artifact_dir=f"/projects/demo/artifacts/ace-run/{name}",
            project_name="demo",
            agent_meta=SimpleNamespace(
                name=name,
                agent_session=None,
                agent_clan=clan,
            ),
        )

    cdx = _clan_record("research.task_1.cdx")
    lead = _clan_record("research.task_1.final")
    linker = _clan_record("research.task_1.linker")
    monkeypatch.setattr(host_completion, "projects_root", lambda: "/projects")
    monkeypatch.setattr(
        host_completion,
        "agent_scan_wire_to_json_dict",
        lambda recs: [
            {"artifact_dir": r.artifact_dir, "name": r.agent_meta.name} for r in recs
        ],
    )

    # Index read error and incomplete stats must fail closed to unknown.
    monkeypatch.setattr(
        host_completion,
        "query_agent_artifact_index",
        lambda *_a, **_k: (_ for _ in ()).throw(RuntimeError("index corrupted")),
    )
    errored = host_completion.lookup_research_clan("research.task_1")
    assert errored is not None
    assert errored.lead is not None and errored.lead.verdict == "unknown"

    bad_stats = _snapshot(records=[cdx, lead], complete=True)
    bad_stats.stats.json_decode_errors = 1
    monkeypatch.setattr(
        host_completion,
        "query_agent_artifact_index",
        lambda *_a, **_k: bad_stats,
    )
    corrupted = host_completion.lookup_research_clan("research.task_1")
    assert corrupted is not None
    assert corrupted.lead is not None and corrupted.lead.verdict == "unknown"

    # Incomplete index must fail closed to lead.verdict == "unknown".
    monkeypatch.setattr(
        host_completion,
        "query_agent_artifact_index",
        lambda *_a, **_k: _snapshot(records=[cdx, lead], complete=False),
    )
    degraded = host_completion.lookup_research_clan("research.task_1")
    assert degraded is not None
    assert degraded.lead_name == "research.task_1.final"
    assert degraded.lead is not None and degraded.lead.verdict == "unknown"

    # Absent clan returns None when index is complete.
    monkeypatch.setattr(
        host_completion,
        "query_agent_artifact_index",
        lambda *_a, **_k: _snapshot(records=[]),
    )
    assert host_completion.lookup_research_clan("research.task_1") is None

    # Complete clan with linker rejects .final's __final.md and picks .linker canonical report.
    monkeypatch.setattr(
        host_completion,
        "query_agent_artifact_index",
        lambda *_a, **_k: _snapshot(records=[cdx, lead, linker]),
    )

    def _fake_verdict(recs: list[dict[str, str]]) -> dict[str, object]:
        name = recs[0]["name"]
        if name.endswith(".cdx"):
            return {"verdict": "running", "waiting": False}
        if name.endswith(".final"):
            return {"verdict": "settled", "outcome": "completed", "waiting": False}
        return {"verdict": "running", "waiting": True}

    monkeypatch.setattr(
        host_completion, "require_rust_binding", lambda _name: _fake_verdict
    )
    monkeypatch.setattr(
        host_completion,
        "query_artifact_file_associations",
        lambda *, agent_artifacts_dir, **_k: (
            (
                [
                    SimpleNamespace(
                        id="explicit:final1",
                        label="research:202612/foo/foo__final.md",
                        agent_name="research.task_1.final",
                        explicit=True,
                        source_path=None,
                    )
                ]
                if agent_artifacts_dir.endswith(".final")
                else [
                    SimpleNamespace(
                        id="explicit:linker1",
                        label="research:202612/foo/foo.md",
                        agent_name="research.task_1.linker",
                        explicit=True,
                        source_path="/research/202612/foo/foo.md",
                    )
                ]
            ),
            SimpleNamespace(missing=False),
        ),
    )

    status = host_completion.lookup_research_clan("research.task_1")
    assert status is not None
    assert status.clan == "research.task_1"
    assert status.lead is not None and status.lead.verdict == "settled"
    assert status.linker_name == "research.task_1.linker"
    assert status.linker is not None and status.linker.waiting is True
    assert list(status.researchers) == ["research.task_1.cdx"]
    assert status.researchers["research.task_1.cdx"].verdict == "running"
    assert status.canonical_report is not None
    assert status.canonical_report.ref == "file:explicit:linker1"
    assert status.canonical_report.agent_name == "research.task_1.linker"

    # Without linker, default canonical report comes from .final.
    monkeypatch.setattr(
        host_completion,
        "query_agent_artifact_index",
        lambda *_a, **_k: _snapshot(records=[cdx, lead]),
    )
    monkeypatch.setattr(
        host_completion,
        "query_artifact_file_associations",
        lambda *, agent_artifacts_dir, **_k: (
            [
                SimpleNamespace(
                    id="explicit:lead_canon",
                    label="research:202612/default_rep/default_rep.md",
                    agent_name="research.task_1.final",
                    explicit=True,
                    source_path="/research/202612/default_rep/default_rep.md",
                )
            ],
            SimpleNamespace(missing=False),
        ),
    )
    default_status = host_completion.lookup_research_clan("research.task_1")
    assert default_status is not None
    assert default_status.linker_name is None
    assert default_status.linker is None
    assert default_status.canonical_report is not None
    assert default_status.canonical_report.ref == "file:explicit:lead_canon"
    assert default_status.canonical_report.agent_name == "research.task_1.final"


def _write_project_turn(
    projects_dir: Path,
    *,
    timestamp: str,
    name: str,
    pid: int | None,
    workspace_num: int = 7,
    agent_session: str | None = None,
    stopped_at: str | None = None,
    done: dict[str, object] | None = None,
) -> Path:
    artifact_dir = projects_dir / "demo" / "artifacts" / "ace-run" / timestamp
    artifact_dir.mkdir(parents=True, exist_ok=True)
    meta: dict[str, object] = {
        "name": name,
        "workspace_num": workspace_num,
    }
    if pid is not None:
        meta["pid"] = pid
        meta["process_identity"] = f"boot:{pid}"
    if agent_session is not None:
        meta["agent_session"] = agent_session
    if stopped_at is not None:
        meta["stopped_at"] = stopped_at
    (artifact_dir / "agent_meta.json").write_text(json.dumps(meta), encoding="utf-8")
    if done is not None:
        (artifact_dir / "done.json").write_text(json.dumps(done), encoding="utf-8")
    return artifact_dir


def _recovery_record(tmp_path: Path, *, bead_id: str = "sase-1") -> SimpleNamespace:
    tmp_path.mkdir(parents=True, exist_ok=True)
    (tmp_path / "agent_meta.json").write_text(
        json.dumps({"name": "worker--1", "bead_id": bead_id}),
        encoding="utf-8",
    )
    return SimpleNamespace(
        artifact_dir=str(tmp_path),
        project_name="demo",
        agent_meta=SimpleNamespace(
            name="worker--1",
            agent_session=None,
            agent_clan=None,
        ),
    )


def _patch_recovery_sources(
    monkeypatch: pytest.MonkeyPatch,
    *,
    recovery: str = "pending",
    chop_enabled: bool = True,
    concrete: bool = True,
    has_verdict: bool = True,
    collect_error: bool = False,
) -> list[dict[str, object]]:
    import sase.agent.escalation_ledger as escalation_ledger
    import sase.agent.escalation_strand_facts as strand_facts
    import sase.bead.stranded_facts as stranded_facts
    import sase.config as config
    import sase.core.stranded_work_facade as stranded_work

    calls: list[dict[str, object]] = []
    verdicts = (
        (
            SimpleNamespace(
                bead_id="sase-1",
                last_turn_artifact_dir="/projects/demo/turn",
            ),
        )
        if has_verdict
        else ()
    )

    def collect(project: str, *, now: float, bead_ids: list[str]) -> dict[str, object]:
        if collect_error:
            raise RuntimeError("collector failed")
        calls.append({"project": project, "now": now, "bead_ids": bead_ids})
        return {"collected": True}

    def check_eligibility(*args: object, **kwargs: object):
        calls.append({"eligibility": kwargs})
        return {"recovery": recovery}, object()

    monkeypatch.setattr(stranded_facts, "collect_stranded_work_input", collect)
    monkeypatch.setattr(
        stranded_work,
        "reduce_stranded_work",
        lambda _facts: SimpleNamespace(verdicts=verdicts),
    )
    monkeypatch.setattr(strand_facts, "strand_eligibility", check_eligibility)
    monkeypatch.setattr(
        strand_facts,
        "concrete_strand_recovery_decision",
        lambda _facts: {"concrete": "claude/sonnet"} if concrete else None,
    )
    monkeypatch.setattr(escalation_ledger, "strand_rollout_cutoff", lambda _p: None)
    monkeypatch.setattr(
        escalation_ledger, "eligibility_ledger_view", lambda: {"incidents": []}
    )
    monkeypatch.setattr(
        escalation_ledger,
        "_write_ledger_unlocked",
        lambda _ledger: (_ for _ in ()).throw(AssertionError("ledger write")),
    )
    monkeypatch.setattr(
        config,
        "get_escalation_config",
        lambda: SimpleNamespace(strand_chop_enabled=chop_enabled),
    )
    return calls


def test_settled_host_completion_reports_pending_strand_recovery_without_writing(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    record = _recovery_record(tmp_path / "worker")
    monkeypatch.setattr(
        host_completion,
        "find_named_agent",
        lambda *_a, **_k: SimpleNamespace(
            name="worker", artifacts_dir=record.artifact_dir
        ),
    )
    monkeypatch.setattr(host_completion, "projects_root", lambda: "/projects")
    monkeypatch.setattr(
        host_completion,
        "scan_agent_artifact_dirs",
        lambda *_a, **_k: _snapshot(records=[record]),
    )
    monkeypatch.setattr(
        host_completion,
        "query_agent_artifact_index",
        lambda *_a, **_k: _snapshot(records=[record]),
    )
    monkeypatch.setattr(
        host_completion,
        "agent_scan_wire_to_json_dict",
        lambda _records: [],
    )
    monkeypatch.setattr(
        host_completion,
        "require_rust_binding",
        lambda _name: (
            lambda _records: {
                "verdict": "settled",
                "latest_turn": "worker--1",
                "ended_at": 100.0,
            }
        ),
    )
    calls = _patch_recovery_sources(monkeypatch)

    result = host_completion.lookup("worker")

    assert result is not None
    assert result.verdict == "settled"
    assert result.recovery == "pending"
    assert calls[0]["bead_ids"] == ["sase-1"]
    eligibility = calls[1]["eligibility"]
    assert isinstance(eligibility, dict)
    assert eligibility["rollout_cutoff"] == eligibility["now"]


@pytest.mark.parametrize(
    ("kwargs", "expected"),
    [
        ({"chop_enabled": False}, "none"),
        ({"concrete": False}, "none"),
        ({"has_verdict": False}, "none"),
        ({"recovery": "active"}, "active"),
    ],
)
def test_recovery_state_demotes_pending_when_no_recovery_will_act(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    kwargs: dict[str, object],
    expected: str,
) -> None:
    record = _recovery_record(tmp_path / "worker")
    calls = _patch_recovery_sources(monkeypatch, **kwargs)

    result = host_completion._recovery_for_latest_turn(
        [record], latest_turn="worker--1", project="demo"
    )

    assert result == expected
    if kwargs.get("has_verdict") is False:
        assert len(calls) == 1
        assert "eligibility" not in calls[0]


def test_recovery_collector_exception_is_unknown_without_changing_verdict(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    record = _recovery_record(tmp_path / "worker")
    _patch_recovery_sources(monkeypatch, collect_error=True)
    monkeypatch.setattr(
        host_completion,
        "require_rust_binding",
        lambda _name: (
            lambda _records: {
                "verdict": "settled",
                "latest_turn": "worker--1",
            }
        ),
    )
    result = host_completion._verdict_from_records([record], recovery_project="demo")

    assert result.verdict == "settled"
    assert result.recovery == "unknown"


def _write_project_claims(
    projects_dir: Path, claims: list[tuple[int, int, str]]
) -> None:
    project_file = projects_dir / "demo" / "demo.sase"
    project_file.parent.mkdir(parents=True, exist_ok=True)
    lines = ["RUNNING:"]
    for workspace_num, pid, timestamp in claims:
        lines.append(f"  #{workspace_num} | {pid} | run | demo | {timestamp}")
    project_file.write_text("\n".join(lines) + "\n", encoding="utf-8")


def test_lookup_real_verdict_recognizes_live_project_and_successor_without_running_marker(
    monkeypatch, tmp_path: Path
) -> None:
    projects_dir = tmp_path / "projects"
    proc = subprocess.Popen(
        [sys.executable, "-c", "import time; time.sleep(60)"],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    try:
        root_dir = _write_project_turn(
            projects_dir,
            timestamp="20261219082151",
            name="worker",
            pid=proc.pid,
            done={"outcome": "completed", "model": "gpt-test"},
        )
        successor_dir = _write_project_turn(
            projects_dir,
            timestamp="20261219083000",
            name="worker--1",
            pid=proc.pid,
            agent_session="worker",
        )
        _write_project_claims(projects_dir, [(7, proc.pid, "20261219083000")])

        assert not (root_dir / "running.json").exists()
        assert not (successor_dir / "running.json").exists()

        monkeypatch.setattr(host_completion, "projects_root", lambda: projects_dir)
        monkeypatch.setattr(
            host_completion,
            "default_agent_artifact_index_path",
            lambda *_a, **_k: tmp_path / "agent_artifact_index.sqlite",
        )
        monkeypatch.setattr(
            host_completion,
            "find_named_agent",
            lambda *_a, **_k: SimpleNamespace(
                name="worker", artifacts_dir=str(root_dir)
            ),
        )

        # Latest turn is the live successor without running.json via real index.
        live = host_completion.lookup("worker")
        assert live is not None
        assert live.verdict == "running"
        assert live.latest_turn == "worker--1"

        # Single-turn project record without running.json (direct scan + real verdict).
        direct_scan = replace(
            scan_agent_artifact_dirs(projects_dir, [str(successor_dir)]),
            index_completeness=AgentArtifactIndexCompletenessWire(
                complete_history=True,
                source_reconciled=True,
            ),
        )
        monkeypatch.setattr(
            host_completion,
            "query_agent_artifact_index",
            lambda *_a, **_k: direct_scan,
        )
        single = host_completion.lookup("worker")
        assert single is not None
        assert single.verdict == "running"

        # Mismatched claim PID must fail closed to unknown.
        _write_project_claims(projects_dir, [(7, proc.pid + 1, "20261219083000")])
        mismatched = host_completion.lookup("worker")
        assert mismatched is not None
        assert mismatched.verdict == "unknown"

        # Restoring matching claim with stopped_at must stay unknown.
        _write_project_claims(projects_dir, [(7, proc.pid, "20261219083000")])
        _write_project_turn(
            projects_dir,
            timestamp="20261219083000",
            name="worker--1",
            pid=proc.pid,
            agent_session="worker",
            stopped_at="2026-12-19T08:31:00Z",
        )
        stopped_scan = replace(
            scan_agent_artifact_dirs(projects_dir, [str(successor_dir)]),
            index_completeness=AgentArtifactIndexCompletenessWire(
                complete_history=True,
                source_reconciled=True,
            ),
        )
        monkeypatch.setattr(
            host_completion,
            "query_agent_artifact_index",
            lambda *_a, **_k: stopped_scan,
        )
        stopped = host_completion.lookup("worker")
        assert stopped is not None
        assert stopped.verdict == "unknown"

        # Dead/reaped PID without stopped_at must stay unknown.
        _write_project_turn(
            projects_dir,
            timestamp="20261219083000",
            name="worker--1",
            pid=proc.pid,
            agent_session="worker",
        )
        live_again_scan = replace(
            scan_agent_artifact_dirs(projects_dir, [str(successor_dir)]),
            index_completeness=AgentArtifactIndexCompletenessWire(
                complete_history=True,
                source_reconciled=True,
            ),
        )
        monkeypatch.setattr(
            host_completion,
            "query_agent_artifact_index",
            lambda *_a, **_k: live_again_scan,
        )
    finally:
        proc.terminate()
        proc.wait(timeout=5)

    dead = host_completion.lookup("worker")
    assert dead is not None
    assert dead.verdict == "unknown"
