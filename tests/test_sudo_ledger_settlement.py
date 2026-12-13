"""Coverage for sudo settlement fitting and finalize-failure notifications."""

from __future__ import annotations

import argparse
import json
import threading
from collections.abc import Mapping
from pathlib import Path
from typing import Any

import pytest

from sase.main.gate_handler import handle_gate_command
from sase.main.parser_sudo import register_sudo_parser
from sase.notification_gates.durability import canonical_json_bytes, read_json_object
from sase.notification_gates.input_bounds import MAX_INPUT_BYTES
from sase.notification_gates.models import GateError
from sase.notification_gates.service import create_gate
from sase.notifications.store import load_notifications
from sase.sudo.answer_ops import apply_approved_receipt, settle_shell
from sase.sudo.cli import handle_sudo_command
from sase.sudo.detach_finalize import _record_finalize_failure
from sase.sudo.execution_handoff import LEDGER_FILENAME
from sase.sudo.execution_state import SudoExecutionState
from sase.sudo.finalize_notifications import VIEW_ERROR_REPORT_ACTION
from sase.sudo.gate import build_sudo_gate_request
from sase.sudo.manifest import selected_sudo_manifest
from sase.sudo.core import DEFAULT_SUDO_CORE
from sase.sudo.receipt import (
    SUDO_MAX_DIAGNOSTIC_BYTES,
    SUDO_MAX_OUTPUT_TAIL_BYTES,
    fit_sudo_receipt_for_settlement,
    validate_sudo_receipt,
)
from tests._load_tolerant import LOAD_TOLERANT_TIMEOUT
from tests._sudo_gate_helpers import (
    _incident_request,
    _oversized_runner_ledger,
    _request,
    _runner_ledger,
)
from tests.gate_turn._settlement_followup_helpers import make_gate_turn_member
from tests.main.parser_cli_helpers import parse_sase_args


def _sudo_gate_with_turn(*, request_id: str) -> tuple[Any, dict[str, Any], Any, str]:
    request = _request()
    request["next_prompt"] = "Review the sudo results."
    gate = create_gate(build_sudo_gate_request(request, request_id=request_id))
    envelope = read_json_object(gate.bundle_path / "request.json")
    artifacts_dir = make_gate_turn_member(
        request_id,
        gate.bundle_path,
        turn=envelope["turn"],
        branches=(("approve",), ("deny",)),
        gate_kind="sudo",
        label="Sudo request",
    )
    from sase.gate_turn.store import read_gate_turn_marker

    record = read_gate_turn_marker("proj", artifacts_dir)
    assert record is not None
    return gate, envelope, record, artifacts_dir


def _apply_sudo_receipt(gate: Any, envelope: dict[str, Any]) -> dict[str, Any]:
    sudo_payload = envelope["payload"]["sudo"]
    manifest, selected, manifest_sha256 = selected_sudo_manifest(
        dict(sudo_payload["manifest"]), ()
    )
    receipt = _runner_ledger(manifest, manifest_sha256)
    from sase.notification_gates.cli_support import resolve_gate_cli_bundle

    return apply_approved_receipt(
        resolve_gate_cli_bundle("sudo", gate.request_id),
        receipt,
        selected_command_ids=selected,
        manifest=manifest,
        manifest_sha256=manifest_sha256,
        feedback=None,
        retry=None,
    )


def _handshake_for_digest(manifest_sha256: str) -> dict[str, Any]:
    return {
        "schema_version": 1,
        "kind": "sudo_exec_started",
        "manifest_sha256": manifest_sha256,
        "executor_pid": 1_000_000,
        "executor_identity": "boot-test:1",
        "ledger_path": "/tmp/ledger.json",
        "log_path": "/tmp/output.log",
        "started_at": 1_800_000_000.0,
    }


def _patch_handshake(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        "sase.sudo.core._RustSudoCoreBinding.validate_handshake",
        lambda self, handshake, manifest=None: dict(handshake),
    )
    monkeypatch.setattr(
        "sase.sudo.core._RustSudoCoreBinding.authorize_settlement",
        lambda self, request: {
            "authorized": True,
            "authorization_id": "e" * 64,
            "gate_id": request["attempt"]["gate_id"],
            "manifest_sha256": request["attempt"]["manifest_sha256"],
            "schema_version": 1,
            "selected_command_ids": request["attempt"]["selected_command_ids"],
            "status": "authorized",
        },
    )


class _IdentitySudoCore:
    def validate_ledger(
        self, ledger: Mapping[str, Any], manifest: Mapping[str, Any] | None = None
    ) -> dict[str, Any]:
        del manifest
        return dict(ledger)

    def fit_ledger(
        self, ledger: Mapping[str, Any], max_json_bytes: int
    ) -> dict[str, Any]:
        del max_json_bytes
        return dict(ledger)


def _receipt_with_output_tail(output_tail: str) -> dict[str, Any]:
    return {
        "manifest_sha256": "a" * 64,
        "entries": [{"id": "refresh", "output_tail": output_tail}],
        "diagnostic": None,
    }


def test_sudo_receipt_redacts_output_and_diagnostic_before_fitting() -> None:
    receipt = _receipt_with_output_tail("")
    command_ids = ("refresh",)
    manifest_sha256 = receipt["manifest_sha256"]
    output_value = "output-canary-27"
    diagnostic_value = "diagnostic-canary-81"
    receipt["entries"][0]["output_tail"] = (
        f'before token={output_value} middle password="quoted {output_value}" '
        f"after secret={output_value}"
    )
    receipt["diagnostic"] = f"runner failed token='{diagnostic_value}' safely"

    fitted = fit_sudo_receipt_for_settlement(
        receipt, selected_command_ids=command_ids, core=_IdentitySudoCore()
    )
    normalized = validate_sudo_receipt(
        fitted,
        manifest_sha256=manifest_sha256,
        selected_command_ids=command_ids,
        core=_IdentitySudoCore(),
    )
    tail = normalized["entries"][0]["output_tail"]
    assert tail == (
        "before token=[REDACTED] middle password=[REDACTED] after secret=[REDACTED]"
    )
    assert normalized["diagnostic"] == "runner failed token=[REDACTED] safely"
    assert output_value not in str(normalized)
    assert diagnostic_value not in str(normalized)

    # The approve command validates the already-fitted receipt a second time.
    assert (
        validate_sudo_receipt(
            normalized,
            manifest_sha256=manifest_sha256,
            selected_command_ids=command_ids,
            core=_IdentitySudoCore(),
        )
        == normalized
    )


def test_sudo_receipt_redacts_match_at_output_tail_truncation_boundary() -> None:
    receipt = _receipt_with_output_tail("")
    command_ids = ("refresh",)
    manifest_sha256 = receipt["manifest_sha256"]
    receipt["entries"][0]["output_tail"] = "x" * (8192 - len("token=sec")) + "token=sec"

    fitted = fit_sudo_receipt_for_settlement(
        receipt, selected_command_ids=command_ids, core=_IdentitySudoCore()
    )
    normalized = validate_sudo_receipt(
        fitted,
        manifest_sha256=manifest_sha256,
        selected_command_ids=command_ids,
        core=_IdentitySudoCore(),
    )

    assert normalized["entries"][0]["output_tail"].endswith("token=[REDACTED]")


def test_sudo_receipt_still_rejects_credential_keys() -> None:
    with pytest.raises(GateError) as excinfo:
        validate_sudo_receipt(
            {"password": "still forbidden"},
            manifest_sha256="a" * 64,
            selected_command_ids=(),
        )
    assert excinfo.value.code == "credential_field_rejected"

    receipt = _receipt_with_output_tail("")
    receipt["entries"][0]["status"] = "token=still-forbidden"
    with pytest.raises(GateError) as excinfo:
        validate_sudo_receipt(
            receipt,
            manifest_sha256=receipt["manifest_sha256"],
            selected_command_ids=("refresh",),
            core=_IdentitySudoCore(),
        )
    assert excinfo.value.code == "credential_field_rejected"


def _sudo_failure_rows() -> list[Any]:
    return [
        row
        for row in load_notifications(include_dismissed=True)
        if row.action == VIEW_ERROR_REPORT_ACTION
        and row.action_data.get("request_kind") == "sudo"
    ]


def test_oversized_ledger_finalize_settles_with_fitted_receipt(
    gate_home: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    del gate_home
    monkeypatch.setenv("SASE_HOME", str(tmp_path / "home"))
    gate = create_gate(build_sudo_gate_request(_incident_request()))
    parser = argparse.ArgumentParser(prog="sase")
    register_sudo_parser(parser.add_subparsers(dest="command"))
    args = parser.parse_args(["sudo", "answer", gate.request_id, "--run", "--json"])
    monkeypatch.setattr("sase.sudo.cli.has_controlling_tty", lambda: True)
    monkeypatch.setattr(
        "sase.notification_gates.executor.has_controlling_tty",
        lambda: True,
    )
    monkeypatch.setattr(
        "sase.sudo.cli.runner_supports_detached_execution", lambda: True
    )
    _patch_handshake(monkeypatch)
    captured: dict[str, Any] = {}

    def fake_detached(
        manifest_path: Path,
        *,
        manifest_sha256: str,
        detach_dir: Path,
        **_kwargs: Any,
    ) -> dict[str, Any]:
        del manifest_path
        captured["detach_dir"] = Path(detach_dir)
        captured["manifest_sha256"] = manifest_sha256
        return _handshake_for_digest(manifest_sha256)

    def fake_submit(request: Any) -> Any:
        captured["request"] = request
        return argparse.Namespace(proc_id="proc-sudo-fit-1")

    monkeypatch.setattr("sase.sudo.detach.run_sudo_runner_detached", fake_detached)
    monkeypatch.setattr("sase.sudo.detach.submit_proc_request", fake_submit)

    assert handle_sudo_command(args) == 0
    capsys.readouterr()

    envelope = read_json_object(gate.bundle_path / "request.json")
    sudo_payload = envelope["payload"]["sudo"]
    ledger = _oversized_runner_ledger(
        sudo_payload["manifest"], captured["manifest_sha256"]
    )
    command_ids = [entry["id"] for entry in ledger["entries"]]
    approve_input = {"command_ids": command_ids, "receipt": ledger}
    assert len(canonical_json_bytes(approve_input)) > MAX_INPUT_BYTES
    handoff = captured["detach_dir"]
    (handoff / LEDGER_FILENAME).write_text(json.dumps(ledger), encoding="utf-8")

    sidecar = tmp_path / "finalize-request.json"
    from sase.ops.io import write_operation_request
    from sase.ops.models import DurableOperationRequest
    from sase.ops.names import SUDO_FINALIZE

    write_operation_request(
        sidecar,
        DurableOperationRequest(
            operation=SUDO_FINALIZE,
            payload=dict(captured["request"].operation_payload),
        ),
    )
    finalize_args = parser.parse_args(
        [
            "sudo",
            "finalize",
            gate.request_id,
            "--json",
            "--request-path",
            str(sidecar),
        ]
    )
    monkeypatch.setattr(
        "sase.notification_gates.executor.has_controlling_tty",
        lambda: False,
    )
    monkeypatch.setattr(
        "sase.sudo.answer_ops.settle_shell",
        lambda gate_id, *, retry: "deferred",
    )

    assert handle_sudo_command(finalize_args) == 0

    raw = capsys.readouterr().out
    finished = json.loads(raw[raw.index("{") :])
    assert finished["status"] == "answered"
    assert finished["outcome"] == "completed"
    assert finished["settlement"] == "deferred"
    from sase.sudo.execution_state import load_execution_state

    assert load_execution_state(gate.bundle_path) is None
    assert not handoff.exists()
    response = read_json_object(gate.response_path)
    [approve_result] = response["option_results"]
    fitted = approve_result["result"]["receipt"]
    fitted_input = {
        "command_ids": approve_result["result"]["command_ids"],
        "receipt": fitted,
    }
    assert len(canonical_json_bytes(fitted_input)) <= MAX_INPUT_BYTES
    by_id = {entry["id"]: entry for entry in fitted["entries"]}
    assert by_id["verify-units"]["output_tail"] == "v" * 375
    assert by_id["daemon-reload"]["output_tail"] == ""
    assert by_id["nft-ruleset"]["output_tail"].startswith("[sase sudo: ")
    assert "omitted to fit the settlement budget" in by_id["nft-ruleset"]["output_tail"]
    assert not _sudo_failure_rows()


def test_sudo_answer_waits_for_concurrent_reclaimer_without_failure(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("SASE_HOME", str(tmp_path / "sase-home"))
    gate, envelope, record, artifacts_dir = _sudo_gate_with_turn(
        request_id="sudo-followup-race"
    )
    import sase.gate_turn.settlement as settlement_module

    monkeypatch.setattr(settlement_module, "FOLLOWUP_LOCK_TIMEOUT_SECONDS", 0.05)
    # The answer must wait out the reclaimer's launch rather than fail. That
    # wait ends when the reclaimer releases the lock; its bound (like the
    # thread hand-off waits below) only detects a hang, so it is sized for a
    # loaded host rather than for an idle one.
    monkeypatch.setattr(
        settlement_module,
        "CREATOR_LIVE_FOLLOWUP_LOCK_TIMEOUT_SECONDS",
        LOAD_TOLERANT_TIMEOUT,
    )
    monkeypatch.setattr(
        "sase.notification_gates.executor.has_controlling_tty", lambda: True
    )
    monkeypatch.setattr(
        settlement_module, "hold_gate_turn_claim_for_settlement", lambda *a, **k: None
    )
    monkeypatch.setattr(
        settlement_module, "finalize_turn_workflow_state", lambda *_args: None
    )
    monkeypatch.setattr(
        settlement_module, "touch_turn_refresh_pulse", lambda *_args: None
    )

    answer_written = threading.Event()
    launch_started = threading.Event()
    release_launch = threading.Event()
    launch_calls: list[str] = []
    thread_errors: list[BaseException] = []

    def blocked_followup(
        called_dir: str,
        meta: dict[str, Any],
        **kwargs: Any,
    ) -> None:
        del called_dir, kwargs
        launch_calls.append("launched")
        meta["gate_followup_agent"] = "sudo-followup"
        meta["gate_followup_outcome"] = "launched"
        launch_started.set()
        timer = threading.Timer(0.15, release_launch.set)
        timer.start()
        release_launch.wait(timeout=2)

    monkeypatch.setattr(
        settlement_module, "launch_or_record_followup", blocked_followup
    )
    from sase.sudo import answer_ops

    real_execute = answer_ops.execute_gate_selection

    def execute_then_wait_for_reclaimer(*args: Any, **kwargs: Any) -> Any:
        result = real_execute(*args, **kwargs)
        answer_written.set()
        assert launch_started.wait(timeout=LOAD_TOLERANT_TIMEOUT)
        return result

    monkeypatch.setattr(
        answer_ops, "execute_gate_selection", execute_then_wait_for_reclaimer
    )

    def reclaim() -> None:
        try:
            assert answer_written.wait(timeout=LOAD_TOLERANT_TIMEOUT)
            settlement_module.settle_gate_turn(
                record, gate_state="answered", reason="gate answered"
            )
        except BaseException as exc:
            thread_errors.append(exc)

    reclaim_thread = threading.Thread(target=reclaim)
    reclaim_thread.start()
    try:
        payload = _apply_sudo_receipt(gate, envelope)
    finally:
        release_launch.set()
        reclaim_thread.join(timeout=LOAD_TOLERANT_TIMEOUT)

    assert not reclaim_thread.is_alive()
    assert thread_errors == []
    assert payload["settlement"] == "settled"
    assert launch_calls == ["launched"]
    from sase.gate_turn.store import read_gate_turn_marker

    settled = read_gate_turn_marker("proj", artifacts_dir)
    assert settled is not None and settled.gate_state == "answered"
    assert _sudo_failure_rows() == []


def test_sudo_answer_defers_after_long_lock_timeout_and_reclaim_settles_later(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("SASE_HOME", str(tmp_path / "sase-home"))
    gate, envelope, record, artifacts_dir = _sudo_gate_with_turn(
        request_id="sudo-followup-deferred"
    )
    import sase.gate_turn.settlement as settlement_module
    from sase.gate_turn.handoff import with_gate_followup_lock

    monkeypatch.setattr(settlement_module, "FOLLOWUP_LOCK_TIMEOUT_SECONDS", 0.02)
    monkeypatch.setattr(
        settlement_module, "CREATOR_LIVE_FOLLOWUP_LOCK_TIMEOUT_SECONDS", 0.05
    )
    monkeypatch.setattr(
        "sase.notification_gates.executor.has_controlling_tty", lambda: True
    )
    monkeypatch.setattr(
        settlement_module, "hold_gate_turn_claim_for_settlement", lambda *a, **k: None
    )
    monkeypatch.setattr(
        settlement_module, "finalize_turn_workflow_state", lambda *_args: None
    )
    monkeypatch.setattr(
        settlement_module, "touch_turn_refresh_pulse", lambda *_args: None
    )

    lock_held = threading.Event()
    release_lock = threading.Event()

    def hold_lock() -> None:
        with with_gate_followup_lock(artifacts_dir, timeout=1.0):
            lock_held.set()
            release_lock.wait()

    lock_thread = threading.Thread(target=hold_lock)
    lock_thread.start()
    try:
        assert lock_held.wait(timeout=2)
        payload = _apply_sudo_receipt(gate, envelope)
    finally:
        release_lock.set()
        lock_thread.join(timeout=2)

    assert not lock_thread.is_alive()
    assert payload["settlement"] == "deferred"
    assert _sudo_failure_rows() == []

    launches: list[str] = []

    def record_followup(
        called_dir: str,
        meta: dict[str, Any],
        **kwargs: Any,
    ) -> None:
        del called_dir, kwargs
        launches.append("launched")
        meta["gate_followup_agent"] = "sudo-followup"
        meta["gate_followup_outcome"] = "launched"

    monkeypatch.setattr(settlement_module, "launch_or_record_followup", record_followup)
    settlement_module.settle_gate_turn(
        record, gate_state="answered", reason="gate answered"
    )
    from sase.gate_turn.store import read_gate_turn_marker

    settled = read_gate_turn_marker("proj", artifacts_dir)
    assert settled is not None and settled.gate_state == "answered"
    assert launches == ["launched"]


def test_sudo_answered_shell_resume_does_not_rerun_approved_commands(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("SASE_HOME", str(tmp_path / "sase-home"))
    gate, envelope, record, _artifacts_dir = _sudo_gate_with_turn(
        request_id="sudo-resume-no-rerun"
    )
    monkeypatch.setattr(
        "sase.sudo.answer_ops.settle_shell", lambda gate_id, *, retry: "settled"
    )
    monkeypatch.setattr(
        "sase.notification_gates.executor.has_controlling_tty", lambda: True
    )
    _apply_sudo_receipt(gate, envelope)
    settle_kwargs: list[dict[str, object]] = []

    def recording_settle(gate_record: Any, **kwargs: Any) -> Any:
        settle_kwargs.append(dict(kwargs))
        return gate_record

    monkeypatch.setattr(
        "sase.notification_gates.cli_answer_resume.find_gate_turn_by_gate_id",
        lambda *args, **kwargs: record,
    )
    monkeypatch.setattr(
        "sase.notification_gates.cli_answer_resume.settle_gate_turn",
        recording_settle,
    )
    monkeypatch.setattr(
        "sase.notification_gates.cli_answer_resume.execute_gate_selection",
        lambda *args, **kwargs: pytest.fail(
            "resuming an answered sudo shell must not rerun the approved commands"
        ),
    )
    args = parse_sase_args(
        [
            "gate",
            "answer",
            "--kind",
            "sudo",
            "--id",
            gate.request_id,
            "--option",
            "approve",
            "--resume",
        ]
    )
    with pytest.raises(SystemExit) as exit_info:
        handle_gate_command(args)

    assert exit_info.value.code == 0
    assert settle_kwargs[0]["wait_out_contention"] is True


def test_finalize_failure_notification_dedupes_and_settlement_dismisses(
    gate_home: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    del capsys
    gate = create_gate(build_sudo_gate_request(_request()))
    envelope = read_json_object(gate.bundle_path / "request.json")
    sudo_payload = envelope["payload"]["sudo"]
    receipt = _runner_ledger(sudo_payload["manifest"], sudo_payload["manifest_sha256"])
    state = SudoExecutionState(
        gate_id=gate.request_id,
        selected_command_ids=tuple(entry["id"] for entry in receipt["entries"]),
        manifest_sha256=sudo_payload["manifest_sha256"],
        handoff_dir=str(tmp_path / "handoff"),
        finalize_proc_id="proc-sudo-fail-1",
        target_kind="local",
    )
    error = GateError(
        "input_too_large",
        "option approve input",
        "forced finalize failure",
    )
    _record_finalize_failure(gate.bundle_path, error, receipt=receipt, state=state)
    _record_finalize_failure(gate.bundle_path, error, receipt=receipt, state=state)

    rows = _sudo_failure_rows()
    assert len(rows) == 1
    row = rows[0]
    assert row.dismissed is False
    assert row.action == VIEW_ERROR_REPORT_ACTION
    assert row.action_data["request_id"] == gate.request_id
    assert row.action_data["request_kind"] == "sudo"
    assert row.plus_one_count >= 1
    assert any("commands ran:" in note for note in row.notes)
    assert any("sase sudo answer" in note for note in row.notes)
    assert any("--run reruns the selected commands" in note for note in row.notes)

    parser = argparse.ArgumentParser(prog="sase")
    register_sudo_parser(parser.add_subparsers(dest="command"))
    args = parser.parse_args(
        ["sudo", "answer", gate.request_id, "--run", "--no-detach", "--json"]
    )
    monkeypatch.setattr("sase.sudo.cli.has_controlling_tty", lambda: True)
    monkeypatch.setattr(
        "sase.notification_gates.executor.has_controlling_tty",
        lambda: True,
    )
    monkeypatch.setattr(
        "sase.sudo.cli.run_sudo_runner",
        lambda manifest, **kwargs: _runner_ledger(
            manifest, str(kwargs["manifest_sha256"])
        ),
    )
    assert handle_sudo_command(args) == 0

    settled = _sudo_failure_rows()
    assert len(settled) == 1
    assert settled[0].dismissed is True


def test_finalize_failure_with_durable_answer_points_to_handoff_resume(
    gate_home: Path,
) -> None:
    gate = create_gate(build_sudo_gate_request(_request()))
    gate.response_path.write_text('{"selected_option_ids": ["approve"]}\n')
    _record_finalize_failure(
        gate.bundle_path,
        GateError("side_effect_failed", "approve", "post-answer failure"),
        receipt=None,
        state=None,
    )

    [row] = _sudo_failure_rows()
    note = " ".join(row.notes)
    assert "the answer is recorded" in note
    assert "do not rerun the commands" in note
    assert "sase gate answer --kind sudo --id" in note
    assert "--option approve --resume" in note
    assert "--run reruns the selected commands" not in note


def test_settle_shell_defers_only_lock_timeout(
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    record = object()
    monkeypatch.setattr(
        "sase.sudo.answer_ops.find_gate_turn_by_gate_id",
        lambda *args, **kwargs: record,
    )

    def timeout(*args: Any, **kwargs: Any) -> None:
        del args, kwargs
        raise GateError("lock_timeout", "gate_followup.lock", "held by pid 123")

    monkeypatch.setattr("sase.sudo.answer_ops.settle_gate_turn", timeout)
    assert settle_shell("sudo-test", retry=None) == "deferred"
    assert "sudo-test" in caplog.text
    assert "held by pid 123" in caplog.text

    failure = GateError("invalid_gate", "gate", "unexpected settlement error")

    def fail(*args: Any, **kwargs: Any) -> None:
        del args, kwargs
        raise failure

    monkeypatch.setattr("sase.sudo.answer_ops.settle_gate_turn", fail)
    with pytest.raises(GateError) as exc_info:
        settle_shell("sudo-test", retry=None)
    assert exc_info.value is failure


def _completed_ledger_with_tail(tail: str, *, request_id: str) -> dict[str, Any]:
    return {
        "schema_version": 1,
        "request_id": request_id,
        "manifest_sha256": "a" * 64,
        "outcome": "completed",
        "entries": [
            {
                "id": "refresh",
                "status": "ran",
                "exit_code": 0,
                "duration_seconds": 0.0,
                "output_tail": tail,
            }
        ],
        "diagnostic": None,
    }


def _settle_with_real_core(
    ledger: dict[str, Any], *, request_id: str
) -> dict[str, Any]:
    fitted = fit_sudo_receipt_for_settlement(
        ledger,
        selected_command_ids=("refresh",),
        core=DEFAULT_SUDO_CORE,
    )
    return validate_sudo_receipt(
        fitted,
        manifest_sha256="a" * 64,
        selected_command_ids=("refresh",),
        core=DEFAULT_SUDO_CORE,
    )


def test_sudo_redacted_tail_at_core_limit_settles_with_real_core() -> None:
    tail = "x" * (SUDO_MAX_OUTPUT_TAIL_BYTES - len("token=abc")) + "token=abc"
    assert len(tail.encode("utf-8")) == SUDO_MAX_OUTPUT_TAIL_BYTES
    ledger = _completed_ledger_with_tail(tail, request_id="sudo-redact-tail-limit")
    normalized = _settle_with_real_core(ledger, request_id="sudo-redact-tail-limit")
    result_tail = normalized["entries"][0]["output_tail"]
    assert len(result_tail.encode("utf-8")) <= SUDO_MAX_OUTPUT_TAIL_BYTES
    assert result_tail.endswith("token=[REDACTED]")
    assert "token=abc" not in str(normalized)
    assert tail not in str(normalized)


def test_sudo_redacted_tail_of_many_matches_settles_with_real_core() -> None:
    tail = "token=a " * (SUDO_MAX_OUTPUT_TAIL_BYTES // len("token=a "))
    assert len(tail.encode("utf-8")) == SUDO_MAX_OUTPUT_TAIL_BYTES
    ledger = _completed_ledger_with_tail(tail, request_id="sudo-redact-many")
    normalized = _settle_with_real_core(ledger, request_id="sudo-redact-many")
    result_tail = normalized["entries"][0]["output_tail"]
    assert len(result_tail.encode("utf-8")) <= SUDO_MAX_OUTPUT_TAIL_BYTES
    assert "token=[REDACTED]" in result_tail
    assert tail not in str(normalized)


def test_sudo_redacted_tail_trims_multibyte_without_splitting() -> None:
    prefix = "é" * 1000
    filler_len = SUDO_MAX_OUTPUT_TAIL_BYTES - len(prefix.encode("utf-8")) - 9
    tail = prefix + "x" * filler_len + "token=abc"
    assert len(tail.encode("utf-8")) == SUDO_MAX_OUTPUT_TAIL_BYTES
    ledger = _completed_ledger_with_tail(tail, request_id="sudo-redact-multibyte")
    normalized = _settle_with_real_core(ledger, request_id="sudo-redact-multibyte")
    result_tail = normalized["entries"][0]["output_tail"]
    assert len(result_tail.encode("utf-8")) <= SUDO_MAX_OUTPUT_TAIL_BYTES
    result_tail.encode("utf-8").decode("utf-8")
    assert "token=abc" not in str(normalized)
    assert tail not in str(normalized)


def test_sudo_redacted_diagnostic_at_core_limit_settles_with_real_core() -> None:
    diagnostic = "y" * (SUDO_MAX_DIAGNOSTIC_BYTES - len("token=abc")) + "token=abc"
    assert len(diagnostic.encode("utf-8")) == SUDO_MAX_DIAGNOSTIC_BYTES
    ledger = {
        "schema_version": 1,
        "request_id": "sudo-redact-diagnostic",
        "manifest_sha256": "a" * 64,
        "outcome": "runner_error",
        "entries": [
            {
                "id": "refresh",
                "status": "skipped",
                "exit_code": None,
                "duration_seconds": 0.0,
                "output_tail": "",
            }
        ],
        "diagnostic": diagnostic,
    }
    normalized = _settle_with_real_core(ledger, request_id="sudo-redact-diagnostic")
    assert isinstance(normalized["diagnostic"], str)
    assert len(normalized["diagnostic"].encode("utf-8")) <= SUDO_MAX_DIAGNOSTIC_BYTES
    assert "token=abc" not in str(normalized)
    assert diagnostic not in str(normalized)


def test_sudo_redacted_receipt_refit_is_stable_with_real_core() -> None:
    tail = "x" * (SUDO_MAX_OUTPUT_TAIL_BYTES - len("token=abc")) + "token=abc"
    ledger = _completed_ledger_with_tail(tail, request_id="sudo-redact-refit")
    first = fit_sudo_receipt_for_settlement(
        ledger,
        selected_command_ids=("refresh",),
        core=DEFAULT_SUDO_CORE,
    )
    second = fit_sudo_receipt_for_settlement(
        first,
        selected_command_ids=("refresh",),
        core=DEFAULT_SUDO_CORE,
    )
    normalized = validate_sudo_receipt(
        second,
        manifest_sha256="a" * 64,
        selected_command_ids=("refresh",),
        core=DEFAULT_SUDO_CORE,
    )
    assert "token=abc" not in str(normalized)
    assert tail not in str(normalized)


def test_sudo_oversize_tail_before_redaction_still_refused() -> None:
    tail = "z" * (SUDO_MAX_OUTPUT_TAIL_BYTES + 1)
    ledger = _completed_ledger_with_tail(tail, request_id="sudo-over-limit")
    with pytest.raises(GateError) as excinfo:
        fit_sudo_receipt_for_settlement(
            ledger,
            selected_command_ids=("refresh",),
            core=DEFAULT_SUDO_CORE,
        )
    assert excinfo.value.code == "invalid_sudo_ledger"
