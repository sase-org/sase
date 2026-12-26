"""Strand-recovery state reported alongside host-completion verdicts."""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from sase.agent import (
    _host_completion_history,
    _host_completion_verdict,
    host_completion,
)
from tests._host_completion_fakes import patch_projects_root, snapshot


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

    result = _host_completion_verdict._recovery_for_latest_turn(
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
        _host_completion_verdict,
        "require_rust_binding",
        lambda _name: (
            lambda _records: {
                "verdict": "settled",
                "latest_turn": "worker--1",
            }
        ),
    )
    result = _host_completion_verdict.verdict_from_records(
        [record], recovery_project="demo"
    )

    assert result.verdict == "settled"
    assert result.recovery == "unknown"
