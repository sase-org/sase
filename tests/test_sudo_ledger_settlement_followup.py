"""Focused sudo ledger settlement tests."""

from __future__ import annotations

import threading
from typing import Any

import pytest

from sase.main.gate_handler import handle_gate_command
from sase.notification_gates.durability import read_json_object
from sase.notification_gates.service import create_gate
from sase.sudo.answer_ops import apply_approved_receipt
from sase.sudo.gate import build_sudo_gate_request
from sase.sudo.manifest import selected_sudo_manifest
from tests._load_tolerant import LOAD_TOLERANT_TIMEOUT
from tests._sudo_gate_helpers import (
    request as make_request,
    runner_ledger as make_runner_ledger,
)
from tests._sudo_ledger_settlement_helpers import sudo_failure_rows
from tests.gate_turn._settlement_followup_helpers import make_gate_turn_member
from tests.main.parser_cli_helpers import parse_sase_args

__all__ = [
    "test_sudo_answer_waits_for_concurrent_reclaimer_without_failure",
    "test_sudo_answer_defers_after_long_lock_timeout_and_reclaim_settles_later",
    "test_sudo_answered_shell_resume_does_not_rerun_approved_commands",
]


def _sudo_gate_with_turn(*, request_id: str) -> tuple[Any, dict[str, Any], Any, str]:
    request = make_request()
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
    receipt = make_runner_ledger(manifest, manifest_sha256)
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
    assert sudo_failure_rows() == []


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
    assert sudo_failure_rows() == []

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
