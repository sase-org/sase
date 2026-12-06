"""Vacated recovery successors return to held with workspace custody restored."""

from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any

from sase.agent.hijack import ledger
from sase.agent.hijack.core import hijack_recovery_reconcile
from sase.agent.hijack.recover_reconcile import (
    ReconcileDeps,
    gather_reconcile_facts,
    reconcile_recovery,
)
from sase.running_field import get_claimed_workspaces
from tests._agent_hijack_recover_reconcile_support import dead_seams, resolving_record


def _vacated_record(tmp_path: Path, **overrides: Any) -> dict[str, Any]:
    predecessor_artifacts = tmp_path / "artifacts" / "20261206082116"
    predecessor_artifacts.mkdir(parents=True)
    (predecessor_artifacts / "agent_meta.json").write_text(
        json.dumps(
            {
                "workflow_name": "ace(run)-20261206082116",
                "cl_name": "acme--3",
            }
        ),
        encoding="utf-8",
    )
    project_file = tmp_path / "proj.sase"
    project_file.write_text("# Project: proj\nRUNNING:\n", encoding="utf-8")
    record = resolving_record(
        launch_identity="launch-abc",
        admission_request_id="req-1",
        admission_identity="dispatch-fingerprint",
        launch_stage="prepared",
        reserved_successor_name="acme--4",
        successor_artifacts_dir=None,
        successor_pid=None,
        successor_process_identity_token=None,
        project_file=str(project_file),
        workspace_num=3,
        workspace_dir="/ws/3",
        expected_claim_owner_pid=111,
        pid=111,
        artifacts_dir=str(predecessor_artifacts),
        updated_at="2020-01-01T00:00:00+00:00",
        hijacked_at="2020-01-01T00:00:00+00:00",
    )
    record.update(overrides)
    return record


def _launched_admission(request_id: str) -> dict[str, Any]:
    return {
        "request_id": request_id,
        "state": "launched",
        "in_flight": False,
        "dispatch_fingerprint": "dispatch-fingerprint",
    }


def test_stuck_unlocated_successor_reclaims_and_pins_workspace(
    monkeypatch, tmp_path: Path
) -> None:
    record = _vacated_record(tmp_path)
    state = {"record": dict(record)}
    monkeypatch.setattr(ledger, "load_record", lambda _hid: dict(state["record"]))
    monkeypatch.setattr(
        "sase.agent.hijack._recover_reconcile_observation.successor_artifacts_dir",
        lambda _record, deps=None: None,
    )
    monkeypatch.setattr(
        "sase.agent.hijack.recover_reconcile.successor_artifacts_dir",
        lambda _record, deps=None: None,
    )

    def fail_to_held(_resolving: dict[str, Any], _message: str) -> None:
        state["record"] = {**state["record"], "state": "held"}

    monkeypatch.setattr(
        "sase.agent.hijack.recover_reconcile.fail_to_held", fail_to_held
    )
    monkeypatch.setattr(
        "sase.agent.hijack.recover_reconcile.reload_record",
        lambda _hid, fallback: dict(state["record"] or fallback),
    )
    removed: list[str] = []
    monkeypatch.setattr(
        "sase.agent.hijack.recovery_admission.remove_prepared_recovery_descriptor",
        lambda request_id: removed.append(request_id),
    )
    seams = dead_seams(observe_admission=_launched_admission)

    facts = gather_reconcile_facts(record, deps=seams)
    assert facts["successor"]["kind"] == "vacated"
    outcome = reconcile_recovery(record, deps=seams)

    claims = get_claimed_workspaces(record["project_file"])
    assert outcome["outcome"] == "return_to_held"
    assert outcome["code"] == "successor_vacated"
    assert outcome["action_taken"] == "returned_to_held"
    assert outcome["record"]["state"] == "held"
    assert removed == ["req-1"]
    assert len(claims) == 1
    assert claims[0].workspace_num == 3
    assert claims[0].pid == 111
    assert claims[0].pinned is True
    assert claims[0].workflow == "ace(run)-20261206082116"
    assert claims[0].cl_name == "acme--3"
    assert claims[0].artifacts_timestamp == "20261206082116"


def test_located_dead_successor_without_ack_is_vacated(tmp_path: Path) -> None:
    successor_artifacts = tmp_path / "successor" / "20261206082129"
    successor_artifacts.mkdir(parents=True)
    (successor_artifacts / "agent_meta.json").write_text(
        json.dumps({"pid": 4242, "process_identity": "boot:successor"}),
        encoding="utf-8",
    )
    record = _vacated_record(
        tmp_path,
        successor_artifacts_dir=str(successor_artifacts),
        successor_pid=4242,
        successor_process_identity_token="boot:successor",
    )
    seams = dead_seams(observe_admission=_launched_admission)

    facts = gather_reconcile_facts(record, deps=seams)

    assert facts["successor"]["kind"] == "vacated"
    assert facts["successor"]["pid"] == 4242


def test_live_successor_holding_claim_stays_live(tmp_path: Path) -> None:
    successor_artifacts = tmp_path / "successor" / "20261206082129"
    successor_artifacts.mkdir(parents=True)
    (successor_artifacts / "agent_meta.json").write_text(
        json.dumps({"pid": 4242, "process_identity": "boot:successor"}),
        encoding="utf-8",
    )
    record = _vacated_record(
        tmp_path,
        successor_artifacts_dir=str(successor_artifacts),
        successor_pid=4242,
        successor_process_identity_token="boot:successor",
    )
    Path(record["project_file"]).write_text(
        "# Project: proj\nRUNNING:\n"
        "  #3 | 4242 | run | acme--4 | 20261206082129 | PINNED\n",
        encoding="utf-8",
    )
    seams = ReconcileDeps(
        is_process_running=lambda pid: pid == 4242,
        process_identity_token=lambda _pid: "boot:successor",
        observe_admission=_launched_admission,
        now_unix=lambda: time.time(),
    )

    facts = gather_reconcile_facts(record, deps=seams)

    assert facts["successor"]["kind"] == "live"


def test_foreign_workspace_claim_keeps_vacated_successor_uncertain(
    tmp_path: Path,
) -> None:
    successor_artifacts = tmp_path / "successor" / "20261206082129"
    successor_artifacts.mkdir(parents=True)
    (successor_artifacts / "agent_meta.json").write_text(
        json.dumps({"pid": 4242, "process_identity": "boot:successor"}),
        encoding="utf-8",
    )
    record = _vacated_record(
        tmp_path,
        successor_artifacts_dir=str(successor_artifacts),
        successor_pid=4242,
        successor_process_identity_token="boot:successor",
    )
    Path(record["project_file"]).write_text(
        "# Project: proj\nRUNNING:\n"
        "  #3 | 5151 | run | foreign-agent | 20261206082129 | PINNED\n",
        encoding="utf-8",
    )
    seams = ReconcileDeps(
        is_process_running=lambda pid: pid == 5151,
        process_identity_token=lambda _pid: "boot:recycled",
        observe_admission=_launched_admission,
        now_unix=lambda: time.time(),
    )

    facts = gather_reconcile_facts(record, deps=seams)

    assert facts["successor"]["kind"] == "uncertain"


def test_failed_custody_restore_does_not_move_record(
    monkeypatch, tmp_path: Path
) -> None:
    record = _vacated_record(tmp_path)
    state = {"record": dict(record)}
    monkeypatch.setattr(ledger, "load_record", lambda _hid: dict(state["record"]))
    monkeypatch.setattr(
        "sase.agent.hijack._recover_reconcile_observation.successor_artifacts_dir",
        lambda _record, deps=None: None,
    )
    monkeypatch.setattr(
        "sase.agent.hijack.recover_reconcile._restore_vacated_workspace_custody",
        lambda _record, deps=None: (False, "foreign workspace owner"),
    )
    monkeypatch.setattr(
        "sase.agent.hijack.recover_reconcile.fail_to_held",
        lambda *_args: (_ for _ in ()).throw(AssertionError("must not settle")),
    )
    seams = dead_seams(observe_admission=_launched_admission)

    outcome = reconcile_recovery(record, deps=seams)

    assert outcome["outcome"] == "retain_with_error"
    assert outcome["code"] == "custody_unrestored"
    assert outcome["record"]["state"] == "resolving"
    assert state["record"]["state"] == "resolving"


def test_claims_read_failure_is_not_treated_as_empty(tmp_path: Path) -> None:
    successor_artifacts = tmp_path / "successor" / "20261206082129"
    successor_artifacts.mkdir(parents=True)
    (successor_artifacts / "agent_meta.json").write_text(
        json.dumps({"pid": 4242, "process_identity": "boot:successor"}),
        encoding="utf-8",
    )
    record = _vacated_record(
        tmp_path,
        successor_artifacts_dir=str(successor_artifacts),
        successor_pid=4242,
        successor_process_identity_token="boot:successor",
    )
    seams = ReconcileDeps(
        is_process_running=lambda _pid: False,
        process_identity_token=lambda _pid: None,
        observe_admission=_launched_admission,
        load_workspace_claims=lambda _path: (_ for _ in ()).throw(
            OSError("unreadable")
        ),
        now_unix=lambda: time.time(),
    )

    facts = gather_reconcile_facts(record, deps=seams)

    assert facts["successor"]["kind"] == "uncertain"


def _write_failed_done(successor_artifacts: Path) -> None:
    (successor_artifacts / "done.json").write_text(
        json.dumps({"outcome": "failed", "error": "bootstrap failed before ack"}),
        encoding="utf-8",
    )


def _failed_done_record(
    tmp_path: Path, *, with_recorded_identity: bool
) -> tuple[dict[str, Any], Path]:
    successor_artifacts = tmp_path / "successor" / "20261206082129"
    successor_artifacts.mkdir(parents=True)
    (successor_artifacts / "agent_meta.json").write_text(
        json.dumps({"pid": 4242, "process_identity": "boot:successor"}),
        encoding="utf-8",
    )
    _write_failed_done(successor_artifacts)
    overrides: dict[str, Any] = {"successor_artifacts_dir": str(successor_artifacts)}
    if with_recorded_identity:
        overrides.update(
            {
                "successor_pid": 4242,
                "successor_process_identity_token": "boot:successor",
            }
        )
    else:
        overrides.update(
            {"successor_pid": None, "successor_process_identity_token": None}
        )
    return _vacated_record(tmp_path, **overrides), successor_artifacts


def _reconcile_to_held_monkeypatches(
    monkeypatch, record: dict[str, Any]
) -> tuple[dict[str, Any], list[str]]:
    state = {"record": dict(record)}
    monkeypatch.setattr(ledger, "load_record", lambda _hid: dict(state["record"]))

    def fail_to_held(_resolving: dict[str, Any], _message: str) -> None:
        state["record"] = {**state["record"], "state": "held"}

    monkeypatch.setattr(
        "sase.agent.hijack.recover_reconcile.fail_to_held", fail_to_held
    )
    monkeypatch.setattr(
        "sase.agent.hijack.recover_reconcile.reload_record",
        lambda _hid, fallback: dict(state["record"] or fallback),
    )
    removed: list[str] = []
    monkeypatch.setattr(
        "sase.agent.hijack.recovery_admission.remove_prepared_recovery_descriptor",
        lambda request_id: removed.append(request_id),
    )
    return state, removed


def test_failed_done_with_recorded_identity_is_vacated(tmp_path: Path) -> None:
    record, _ = _failed_done_record(tmp_path, with_recorded_identity=True)
    seams = dead_seams(observe_admission=_launched_admission)

    facts = gather_reconcile_facts(record, deps=seams)
    assert facts["successor"]["kind"] == "vacated"

    decision = hijack_recovery_reconcile(dict(record), dict(facts))
    assert decision["outcome"] == "return_to_held"
    assert decision["code"] == "successor_vacated"


def test_failed_done_with_located_metadata_is_vacated(tmp_path: Path) -> None:
    record, _ = _failed_done_record(tmp_path, with_recorded_identity=False)
    seams = dead_seams(observe_admission=_launched_admission)

    facts = gather_reconcile_facts(record, deps=seams)
    assert facts["successor"]["kind"] == "vacated"
    assert facts["successor"]["pid"] == 4242

    decision = hijack_recovery_reconcile(dict(record), dict(facts))
    assert decision["outcome"] == "return_to_held"
    assert decision["code"] == "successor_vacated"


def test_failed_done_reconciles_to_held_with_custody_restored(
    monkeypatch, tmp_path: Path
) -> None:
    for with_recorded_identity in (True, False):
        subdir = tmp_path / f"case-{with_recorded_identity}"
        subdir.mkdir()
        record, _ = _failed_done_record(
            subdir, with_recorded_identity=with_recorded_identity
        )
        state, removed = _reconcile_to_held_monkeypatches(monkeypatch, record)
        seams = dead_seams(observe_admission=_launched_admission)

        outcome = reconcile_recovery(record, deps=seams)

        claims = get_claimed_workspaces(record["project_file"])
        assert outcome["outcome"] == "return_to_held"
        assert outcome["code"] == "successor_vacated"
        assert outcome["action_taken"] == "returned_to_held"
        assert outcome["record"]["state"] == "held"
        assert removed == ["req-1"]
        assert len(claims) == 1
        assert claims[0].workspace_num == 3
        assert claims[0].pid == 111
        assert claims[0].pinned is True
        assert claims[0].workflow == "ace(run)-20261206082116"
        assert claims[0].cl_name == "acme--3"
        assert claims[0].artifacts_timestamp == "20261206082116"
        assert state["record"]["state"] == "held"


def test_live_successor_with_failed_done_stays_live(tmp_path: Path) -> None:
    record, _ = _failed_done_record(tmp_path, with_recorded_identity=True)
    Path(record["project_file"]).write_text(
        "# Project: proj\nRUNNING:\n"
        "  #3 | 4242 | run | acme--4 | 20261206082129 | PINNED\n",
        encoding="utf-8",
    )
    seams = ReconcileDeps(
        is_process_running=lambda pid: pid == 4242,
        process_identity_token=lambda _pid: "boot:successor",
        observe_admission=_launched_admission,
        now_unix=lambda: time.time(),
    )

    facts = gather_reconcile_facts(record, deps=seams)

    assert facts["successor"]["kind"] == "live"


def test_foreign_claim_with_failed_done_stays_uncertain(tmp_path: Path) -> None:
    record, _ = _failed_done_record(tmp_path, with_recorded_identity=True)
    Path(record["project_file"]).write_text(
        "# Project: proj\nRUNNING:\n"
        "  #3 | 5151 | run | foreign-agent | 20261206082129 | PINNED\n",
        encoding="utf-8",
    )
    seams = ReconcileDeps(
        is_process_running=lambda pid: pid == 5151,
        process_identity_token=lambda _pid: "boot:recycled",
        observe_admission=_launched_admission,
        now_unix=lambda: time.time(),
    )

    facts = gather_reconcile_facts(record, deps=seams)

    assert facts["successor"]["kind"] == "uncertain"


def test_invalid_ack_with_failed_done_stays_conservative(tmp_path: Path) -> None:
    record, successor_artifacts = _failed_done_record(
        tmp_path, with_recorded_identity=True
    )
    (successor_artifacts / "hijack_recovery_ack.json").write_text(
        "{not valid json", encoding="utf-8"
    )
    seams = dead_seams(observe_admission=_launched_admission)

    facts = gather_reconcile_facts(record, deps=seams)
    assert facts["successor"]["kind"] == "completed"

    decision = hijack_recovery_reconcile(dict(record), dict(facts))
    assert decision["outcome"] == "retain_with_error"
    assert decision["outcome"] != "return_to_held"


def test_failed_done_custody_failure_does_not_move_record(
    monkeypatch, tmp_path: Path
) -> None:
    record, _ = _failed_done_record(tmp_path, with_recorded_identity=True)
    state = {"record": dict(record)}
    monkeypatch.setattr(ledger, "load_record", lambda _hid: dict(state["record"]))
    monkeypatch.setattr(
        "sase.agent.hijack.recover_reconcile._restore_vacated_workspace_custody",
        lambda _record, deps=None: (False, "foreign workspace owner"),
    )
    monkeypatch.setattr(
        "sase.agent.hijack.recover_reconcile.fail_to_held",
        lambda *_args: (_ for _ in ()).throw(AssertionError("must not settle")),
    )
    seams = dead_seams(observe_admission=_launched_admission)

    outcome = reconcile_recovery(record, deps=seams)

    assert outcome["outcome"] == "retain_with_error"
    assert outcome["code"] == "custody_unrestored"
    assert outcome["record"]["state"] == "resolving"
    assert state["record"]["state"] == "resolving"


def test_failed_done_unreadable_claims_stay_uncertain(tmp_path: Path) -> None:
    record, _ = _failed_done_record(tmp_path, with_recorded_identity=True)
    seams = ReconcileDeps(
        is_process_running=lambda _pid: False,
        process_identity_token=lambda _pid: None,
        observe_admission=_launched_admission,
        load_workspace_claims=lambda _path: (_ for _ in ()).throw(
            OSError("unreadable")
        ),
        now_unix=lambda: time.time(),
    )

    facts = gather_reconcile_facts(record, deps=seams)

    assert facts["successor"]["kind"] == "uncertain"


def test_acknowledged_completed_successor_is_adopted(
    monkeypatch, tmp_path: Path
) -> None:
    successor_artifacts = tmp_path / "successor" / "20261206082129"
    successor_artifacts.mkdir(parents=True)
    (successor_artifacts / "agent_meta.json").write_text(
        json.dumps(
            {
                "name": "acme--4",
                "pid": 4242,
                "process_identity": "boot:4242",
                "artifacts_dir": str(successor_artifacts),
                "workspace_num": 3,
            }
        ),
        encoding="utf-8",
    )
    (successor_artifacts / "done.json").write_text(
        json.dumps({"outcome": "completed"}), encoding="utf-8"
    )
    record = _vacated_record(tmp_path, successor_artifacts_dir=str(successor_artifacts))
    monkeypatch.setattr(
        "sase.agent.hijack.recovery_successor.read_recovery_ack",
        lambda _artifacts_dir: {
            "launch_identity": "launch-abc",
            "successor_name": "acme--4",
            "workspace_num": 3,
            "workspace_dir": "/ws/3",
            "lineage": {"hijack_id": "h-1", "predecessor": "acme--3"},
            "baseline_inherited": True,
        },
    )
    seams = ReconcileDeps(
        is_process_running=lambda _pid: False,
        process_identity_token=lambda _pid: "boot:999",
        observe_admission=lambda request_id: {
            "request_id": request_id,
            "state": "dispatched",
            "identity": "acme--4",
        },
        load_successor_artifacts=lambda _record: str(successor_artifacts),
        now_unix=lambda: time.time(),
    )

    facts = gather_reconcile_facts(record, deps=seams)
    assert facts["successor"]["kind"] == "completed"

    decision = hijack_recovery_reconcile(dict(record), dict(facts))
    assert decision["outcome"] == "adopt"
