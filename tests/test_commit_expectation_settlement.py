"""Commit-expectation settlement: facts, projection, persistence, both paths."""

from __future__ import annotations

import json
from collections.abc import Iterator, Mapping
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from sase.core.agent_artifact_paths import canonical_agent_artifact_path
from sase.feature_flags import override_flags
from sase.finalizers import commit_expectation_settlement as settlement
from sase.finalizers.commit_expectation_facts import _AssignedBeadFact
from sase.finalizers.commit_expectation_settlement import (
    COMMIT_EXPECTATION_ERROR_FILENAME,
    COMMIT_EXPECTATION_STATUS_FILENAME,
    read_commit_expectation_record,
    settle_agent_turn_commit_expectation,
    _settle_commit_expectation,
    settle_monitor_turn_commit_expectation,
)

PROJECT = "proj"
ASSIGNMENT = "a" * 32
OTHER_ASSIGNMENT = "b" * 32
SHA = "c" * 40
REASON = "already_done: the fix landed in commit abc123 before this run"


@pytest.fixture
def policy_on(monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    monkeypatch.delenv("SASE_SDD_BEADS_DIR", raising=False)
    with override_flags(expected_commit_policy=True):
        yield


@pytest.fixture(autouse=True)
def _no_publication(monkeypatch: pytest.MonkeyPatch) -> None:
    """Keep settlement tests off the notification and bead-note channels.

    tests/test_commit_expectation_publish.py covers publication itself.
    """
    monkeypatch.setattr(settlement, "_publish_settled_outcome", lambda _root: None)


@pytest.fixture
def workspace(tmp_path: Path) -> Path:
    path = tmp_path / "ws"
    path.mkdir()
    return path


def _stamp(assignment_id: str = ASSIGNMENT, mode: str = "required") -> dict[str, Any]:
    return {
        "mode": mode,
        "source": "tag:work_phase_bead",
        "assignment_id": assignment_id,
        "inherited_from": None,
    }


def _turn(
    timestamp: str,
    workspace: Path,
    *,
    stamp: Mapping[str, Any] | None = None,
    markers: list[dict[str, Any]] | None = None,
    finalizer_result: Mapping[str, Any] | None = None,
    reason: str | None = None,
    **meta_extra: Any,
) -> Path:
    path = canonical_agent_artifact_path(PROJECT, "ace-run", timestamp)
    path.mkdir(parents=True)
    meta: dict[str, Any] = {
        "name": f"agent-{timestamp[-4:]}",
        "workspace_dir": str(workspace),
        **meta_extra,
    }
    if stamp is not None:
        meta["commit_expectation"] = dict(stamp)
    if reason is not None:
        meta["output_variables"] = {"NO_COMMIT_REASON": reason}
    (path / "agent_meta.json").write_text(json.dumps(meta), encoding="utf-8")
    if markers is not None:
        (path / "commit_results.json").write_text(json.dumps(markers), encoding="utf-8")
    if finalizer_result is not None:
        (path / "finalizer_result.json").write_text(
            json.dumps(finalizer_result), encoding="utf-8"
        )
    return path


def _marker(method: str = "create_commit", **overrides: Any) -> dict[str, Any]:
    marker: dict[str, Any] = {
        "method": method,
        "run_id": "run",
        "cwd": "/repo",
        "result": SHA,
        "commit_sha": SHA,
        "pushed": True,
    }
    marker.update(overrides)
    return marker


def _record(path: Path) -> dict[str, Any]:
    return json.loads((path / COMMIT_EXPECTATION_STATUS_FILENAME).read_text())


def test_flag_off_settles_nothing(workspace: Path) -> None:
    turn = _turn("20261215100000", workspace, stamp=_stamp(), markers=[_marker()])
    with override_flags(expected_commit_policy=False):
        assert _settle_commit_expectation(turn, terminal="settled") is None
        assert (
            settle_agent_turn_commit_expectation(str(turn), loop_outcome="completed")
            is None
        )
        assert settle_monitor_turn_commit_expectation(str(turn)) is None
    assert not (turn / COMMIT_EXPECTATION_STATUS_FILENAME).exists()


def test_unstamped_turn_is_never_settled(policy_on: None, workspace: Path) -> None:
    turn = _turn("20261215100000", workspace)
    assert _settle_commit_expectation(turn, terminal="settled") is None
    assert not (turn / COMMIT_EXPECTATION_STATUS_FILENAME).exists()


def test_committing_turn_settles_met_and_persists_core_wire(
    policy_on: None, workspace: Path
) -> None:
    turn = _turn("20261215100000", workspace, stamp=_stamp(), markers=[_marker()])
    status = _settle_commit_expectation(turn, terminal="settled")
    assert status is not None and status.status == "met"
    record = _record(turn)
    assert record["status"] == "met" and record["commit_count"] == 1
    assert record["settlement"]["assignment_id"] == ASSIGNMENT
    assert record["settlement"]["project"] == PROJECT
    loaded = read_commit_expectation_record(turn)
    assert loaded is not None
    assert loaded.status.status == "met" and not loaded.status.loud
    assert "settlement" not in loaded.status.wire
    assert loaded.turn_artifacts_dirs == (str(turn),)


def test_sdd_commit_only_session_is_not_met(policy_on: None, workspace: Path) -> None:
    turn = _turn(
        "20261215100000",
        workspace,
        stamp=_stamp(),
        markers=[_marker("sdd_commit", repo_name="beads")],
    )
    status = _settle_commit_expectation(turn, terminal="settled")
    assert status is not None
    assert status.status == "unexplained" and status.cause_code == "missing_reason"
    assert status.loud


def test_beads_sidecar_create_commit_does_not_qualify(
    policy_on: None, workspace: Path
) -> None:
    sidecar = workspace / "sase" / "repos" / "beads"
    turn = _turn(
        "20261215100000",
        workspace,
        stamp=_stamp(),
        markers=[_marker(cwd=str(sidecar))],
    )
    status = _settle_commit_expectation(turn, terminal="settled")
    assert status is not None and status.status == "unexplained"


def test_linked_repo_only_commit_is_met(policy_on: None, workspace: Path) -> None:
    linked = workspace / "sase" / "repos" / "linked" / "sase-core"
    turn = _turn(
        "20261215100000",
        workspace,
        stamp=_stamp(),
        markers=[_marker(cwd=str(linked), repo_name="sase-core")],
    )
    status = _settle_commit_expectation(turn, terminal="settled")
    assert status is not None and status.status == "met"


def test_mixed_commit_and_upheld_deferral_is_met(
    policy_on: None, workspace: Path
) -> None:
    turn = _turn(
        "20261215100000",
        workspace,
        stamp=_stamp(),
        markers=[_marker()],
        finalizer_result={
            "schema_version": 1,
            "status": "deferred",
            "instances": [
                {
                    "instance_id": "commit",
                    "status": "deferred",
                    "deferral": {"reason": "generated_output", "paths": ["a"]},
                    "evidence": [
                        {"kind": "deferred_repo", "value": "chezmoi:generated:a"}
                    ],
                }
            ],
        },
    )
    status = _settle_commit_expectation(turn, terminal="settled")
    assert status is not None and status.status == "met"
    assert status.commit_count == 1 and status.deferral_count == 1


def test_disabled_finalizers_settle_on_the_reason(
    policy_on: None, workspace: Path
) -> None:
    # `%final:none` or disabled finalizers leave no finalizer result and no
    # commit markers; the stamp, not the finalizer plan, still decides.
    bare = _turn("20261215100000", workspace, stamp=_stamp())
    status = _settle_commit_expectation(bare, terminal="settled")
    assert status is not None and status.status == "unexplained"
    explained = _turn(
        "20261215100100", workspace, stamp=_stamp(OTHER_ASSIGNMENT), reason=REASON
    )
    status = _settle_commit_expectation(explained, terminal="settled")
    assert status is not None and status.status == "explained"
    assert status.reason_kind == "already_done" and not status.loud


def test_earlier_turn_commit_counts_through_parent_links(
    policy_on: None, workspace: Path
) -> None:
    starter = _turn("20261215100000", workspace, stamp=_stamp(), markers=[_marker()])
    monitor = _turn(
        "20261215100100",
        workspace,
        stamp=_stamp(),
        parent_timestamp="20261215100000",
        monitor_starter_artifacts_dir=str(starter),
        role_suffix="mon",
        monitor_state="completed",
        monitor_followup_outcome="host-completed",
    )
    status = settle_monitor_turn_commit_expectation(str(monitor))
    assert status is not None and status.status == "met"
    assert _record(monitor)["settlement"]["turn_artifacts_dirs"] == [
        str(starter),
        str(monitor),
    ]


def test_earlier_turn_commit_counts_through_the_ledger(
    policy_on: None, workspace: Path
) -> None:
    # The follow-up's attach parent is the session root, which no metadata
    # link connects to the committing starter; the ledger does.
    root = _turn("20261215090000", workspace, stamp=_stamp(OTHER_ASSIGNMENT))
    starter = _turn("20261215100000", workspace, stamp=_stamp(), markers=[_marker()])
    pending = settle_agent_turn_commit_expectation(
        str(starter), loop_outcome="monitored"
    )
    assert pending is not None and pending.status == "pending"
    followup = _turn(
        "20261215100200",
        workspace,
        stamp=_stamp(),
        parent_timestamp=root.name,
    )
    status = settle_agent_turn_commit_expectation(
        str(followup), loop_outcome="completed"
    )
    assert status is not None and status.status == "met"


def test_failed_attempt_reason_never_satisfies_its_retry(
    policy_on: None, workspace: Path
) -> None:
    failed = _turn("20261215100000", workspace, stamp=_stamp(), reason=REASON)
    (failed / "done.json").write_text(
        json.dumps({"outcome": "failed", "retried_as_timestamp": "20261215100100"})
    )
    assert (
        settle_agent_turn_commit_expectation(
            str(failed), loop_outcome="failed_retried"
        ).status
        == "pending"
    )  # type: ignore[union-attr]
    retry = _turn(
        "20261215100100", workspace, stamp=_stamp(), parent_timestamp=failed.name
    )
    status = _settle_commit_expectation(retry, terminal="settled")
    assert status is not None and status.status == "unexplained"
    assert status.cause_code == "missing_reason"


def test_new_assignment_never_inherits_old_commits(
    policy_on: None, workspace: Path
) -> None:
    _turn(
        "20261215100000", workspace, stamp=_stamp(OTHER_ASSIGNMENT), markers=[_marker()]
    )
    fresh = _turn(
        "20261215100100", workspace, stamp=_stamp(), parent_timestamp="20261215100000"
    )
    status = _settle_commit_expectation(fresh, terminal="settled")
    assert status is not None and status.status == "unexplained"


def test_stopped_monitor_chain_settles_unexplained(
    policy_on: None, workspace: Path
) -> None:
    # Regression anchor sase-1ra.11.1.1: a phase worker handed off to a
    # polling monitor that was stopped, so no follow-up ever ran.
    starter = _turn("20261215100000", workspace, stamp=_stamp())
    assert (
        settle_agent_turn_commit_expectation(
            str(starter), loop_outcome="monitored"
        ).status
        == "pending"
    )  # type: ignore[union-attr]
    monitor = _turn(
        "20261215100100",
        workspace,
        stamp=_stamp(),
        parent_timestamp="20261215100000",
        monitor_starter_artifacts_dir=str(starter),
        role_suffix="mon",
        monitor_state="stopped",
        monitor_next_action="#resume",
        monitor_followup_outcome="suppressed",
    )
    status = settle_monitor_turn_commit_expectation(str(monitor))
    assert status is not None and status.status == "unexplained"
    assert status.cause_code == "dead_chain"
    assert status.cause == "ended at --mon stopped"
    assert status.loud


def test_committed_starter_with_dead_monitor_is_still_met(
    policy_on: None, workspace: Path
) -> None:
    starter = _turn("20261215100000", workspace, stamp=_stamp(), markers=[_marker()])
    monitor = _turn(
        "20261215100100",
        workspace,
        stamp=_stamp(),
        monitor_starter_artifacts_dir=str(starter),
        role_suffix="mon",
        monitor_state="completed",
    )
    status = settle_monitor_turn_commit_expectation(str(monitor))
    assert status is not None and status.status == "met"


@pytest.mark.parametrize(
    ("meta", "terminal", "cause"),
    [
        ({"monitor_followup_outcome": "launched"}, "handoff_pending", None),
        ({"monitor_followup_outcome": "launched-degraded"}, "handoff_pending", None),
        ({"monitor_followup_outcome": "host-completed"}, "settled", None),
        (
            {"monitor_state": "lost", "monitor_followup_outcome": "not-launchable"},
            "dead_chain",
            "--mon lost",
        ),
        (
            {"monitor_state": "failed", "monitor_followup_outcome": "not-launchable"},
            "dead_chain",
            "--mon failed (follow-up not launched)",
        ),
        ({"monitor_state": "completed"}, "dead_chain", "--mon completed (no --next)"),
        (
            {"monitor_state": "completed", "role_suffix": "mon-0"},
            "dead_chain",
            "--mon-0 completed (no --next)",
        ),
    ],
)
def test_monitor_terminal_classification(
    meta: dict[str, Any], terminal: str, cause: str | None
) -> None:
    assert settlement._monitor_terminal(meta) == (terminal, cause)


def test_hijacked_monitor_ends_the_chain() -> None:
    assert settlement._monitor_terminal({}, hijacked=True) == (
        "dead_chain",
        "--mon hijacked",
    )


@pytest.mark.parametrize(
    ("loop_outcome", "terminal", "cause"),
    [
        ("monitored", "handoff_pending", None),
        ("gated", "handoff_pending", None),
        ("failed_retried", "handoff_pending", None),
        ("completed", "settled", None),
        ("epic_approved", "settled", None),
        ("failed", "dead_chain", "agent failed"),
        ("killed", "dead_chain", "agent killed"),
        ("plan_rejected", "dead_chain", "agent plan_rejected"),
        (None, "dead_chain", "agent unknown"),
    ],
)
def test_agent_terminal_classification(
    tmp_path: Path, loop_outcome: str | None, terminal: str, cause: str | None
) -> None:
    assert settlement._agent_terminal(str(tmp_path), loop_outcome) == (terminal, cause)


def test_detached_successor_with_same_assignment_leaves_pending(
    policy_on: None, workspace: Path
) -> None:
    origin = _turn("20261215100000", workspace, stamp=_stamp())
    successor = _turn("20261215100100", workspace, stamp=_stamp())
    receipt = {
        "staged_id": "s1",
        "outcome": "adopted",
        "refs": {"successor_artifacts_dir": str(successor)},
    }
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(
            "sase.agent._staged_handoff_receipts.read_adoption_receipt",
            lambda artifacts_dir=None: receipt,
        )
        status = settle_agent_turn_commit_expectation(
            str(origin), loop_outcome="completed"
        )
        assert status is not None and status.status == "pending"
        receipt["refs"] = {"successor_artifacts_dir": str(origin)}
        assert settlement._agent_terminal(str(origin), "completed") == (
            "settled",
            None,
        )


def test_settlement_is_idempotent_and_pending_never_blocks(
    policy_on: None, workspace: Path
) -> None:
    turn = _turn("20261215100000", workspace, stamp=_stamp())
    pending = _settle_commit_expectation(turn, terminal="handoff_pending")
    assert pending is not None and pending.status == "pending"
    first = _settle_commit_expectation(turn, terminal="settled")
    assert first is not None and first.status == "unexplained"
    before = (turn / COMMIT_EXPECTATION_STATUS_FILENAME).read_text()
    (turn / "commit_results.json").write_text(json.dumps([_marker()]))
    replay = _settle_commit_expectation(turn, terminal="settled")
    assert replay is not None and replay.status == "unexplained"
    assert (turn / COMMIT_EXPECTATION_STATUS_FILENAME).read_text() == before
    from sase.core.paths import sase_projects_dir

    ledger_path = sase_projects_dir() / PROJECT / "commit_expectation"
    ledger = json.loads((ledger_path / f"{ASSIGNMENT}.json").read_text())
    assert ledger["turns"] == [str(turn)]
    assert [item["status"] for item in ledger["settlements"]] == ["unexplained"]


def test_unreadable_commit_evidence_settles_unavailable(
    policy_on: None, workspace: Path
) -> None:
    turn = _turn("20261215100000", workspace, stamp=_stamp())
    (turn / "commit_results.json").write_text("{not json")
    status = _settle_commit_expectation(turn, terminal="settled")
    assert status is not None and status.status == "unavailable"
    assert status.error and "commit_results.json" in status.error


def test_any_failure_falls_back_and_records_a_diagnostic(
    policy_on: None, workspace: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    turn = _turn("20261215100000", workspace, stamp=_stamp())

    def _boom(_facts: Mapping[str, Any]) -> None:
        raise RuntimeError("core unavailable")

    monkeypatch.setattr(settlement, "project_session_commit_status", _boom)
    assert _settle_commit_expectation(turn, terminal="settled") is None
    assert not (turn / COMMIT_EXPECTATION_STATUS_FILENAME).exists()
    error = json.loads((turn / COMMIT_EXPECTATION_ERROR_FILENAME).read_text())
    assert "core unavailable" in error["error"]


def test_blocked_reason_contradicted_by_own_bead_close(
    policy_on: None, workspace: Path
) -> None:
    turn = _turn(
        "20261215100000",
        workspace,
        stamp=_stamp(),
        phase_bead_id="sase-9.1",
        reason="blocked: waiting on the reviewer to approve the gate",
    )

    def _reader(
        bead_id: str, _dir: Path, _meta: Mapping[str, Any]
    ) -> _AssignedBeadFact:
        return _AssignedBeadFact(
            bead_id=bead_id, closed=True, close_artifacts_dir=str(turn)
        )

    status = _settle_commit_expectation(turn, terminal="settled", bead_reader=_reader)
    assert status is not None and status.status == "unexplained"
    assert status.cause_code == "contradicted_reason"
    assert _record(turn)["settlement"]["assigned_bead_id"] == "sase-9.1"


def test_unreadable_bead_only_drops_adjudication(
    policy_on: None, workspace: Path
) -> None:
    turn = _turn(
        "20261215100000", workspace, stamp=_stamp(), bead_id="sase-9", reason=REASON
    )

    def _reader(*_args: Any) -> _AssignedBeadFact:
        raise OSError("store locked")

    status = _settle_commit_expectation(turn, terminal="settled", bead_reader=_reader)
    assert status is not None and status.status == "explained"
    assert any(
        "store locked" in item for item in _record(turn)["settlement"]["diagnostics"]
    )


def test_optional_mode_without_commit_settles_optional_none(
    policy_on: None, workspace: Path
) -> None:
    turn = _turn("20261215100000", workspace, stamp=_stamp(mode="optional"))
    status = _settle_commit_expectation(turn, terminal="settled")
    assert status is not None and status.status == "optional_none"
    assert not status.loud


def test_finalize_hook_settles_the_current_turn(
    policy_on: None, workspace: Path
) -> None:
    from sase.axe.run_agent_exec_finalize import _settle_commit_expectation

    root = _turn("20261215090000", workspace)
    current = _turn(
        "20261215100000",
        workspace,
        stamp=_stamp(),
        markers=[_marker()],
        parent_timestamp=root.name,
    )
    ctx = SimpleNamespace(artifacts_dir=str(root))
    state = SimpleNamespace(
        current_artifacts_dir=str(current), loop_outcome="completed"
    )
    _settle_commit_expectation(ctx, state)  # type: ignore[arg-type]
    assert _record(current)["status"] == "met"
    assert not (root / COMMIT_EXPECTATION_STATUS_FILENAME).exists()


def test_monitor_hook_never_raises(
    policy_on: None, workspace: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from sase.monitor.settlement import settle_monitor_commit_expectation

    def _boom(*_args: Any, **_kwargs: Any) -> None:
        raise RuntimeError("boom")

    monkeypatch.setattr(settlement, "settle_monitor_turn_commit_expectation", _boom)
    settle_monitor_commit_expectation(str(workspace))


def test_malformed_record_reads_as_none(tmp_path: Path) -> None:
    (tmp_path / COMMIT_EXPECTATION_STATUS_FILENAME).write_text('{"status": "bogus"}')
    assert read_commit_expectation_record(tmp_path) is None
    assert read_commit_expectation_record(tmp_path / "missing") is None
