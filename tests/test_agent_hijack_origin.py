"""Whose hold a hijack is, from its ledger record to the successor's prompt."""

from __future__ import annotations

import json
from collections.abc import Callable
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest

from sase.agent._user_kill_intent import (
    pending_hijack_recovery,
    write_user_kill_intent,
)
from sase.agent.hijack import _preview_prompt, ledger
from sase.agent.hijack._stop_claim import (
    apply_latched_settlement,
    ensure_hijacked_settlement,
)
from sase.agent.hijack._stop_models import HijackTarget, read_json_dict
from sase.agent.hijack._stop_orchestrator_common import HijackStopResult
from sase.agent.hijack._stop_orchestrator_targets import compute_target_key
from sase.agent.hijack._stop_orchestrator_transaction import execute_stop_transaction
from sase.agent.hijack.core import agent_hijack_provenance
from sase.agent.hijack.custody import expire_hijack_hold
from sase.agent.hijack.facts import resolve_and_decide
from sase.agent.hijack.preview import build_hijack_continuation_prompt
from sase.agent.hijack._release_settle import settle_release_dismiss
from sase.agent.hijack.recover_settle import settle_recovery
from sase.axe._run_agent_runner_shutdown_markers import ensure_failed_done_marker
from sase.axe.run_agent_exec import LoopState, _finalize_loop
from sase.axe.run_agent_exec_retry import RetryTracker
from sase.axe.run_agent_runner_finalize import write_error_done_marker
from sase.core.agent_scan_facade import (
    scan_agent_artifacts,
    scan_agent_artifacts_list,
)
from sase.running_field import ClaimResult, WorkspaceClaim
from tests._agent_hijack_stop_support import (
    AGENT,
    PID,
    WS,
    install_target,
    make_artifacts,
    make_project_file,
    shared_hijack_home,
    stop_deps,
)
from tests._axe_run_agent_exec_helpers import make_exec_ctx
from tests._run_agent_runner_lifecycle_helpers import make_context, make_state

__all__ = ["shared_hijack_home"]

RESTART = "restart-1"
REBOOT = {"origin": "reboot", "restart_id": RESTART}
PERSONAL_RECOVERY = {"state": "pending", "kind": "hijack", "hijack_id": "h-1"}


def _turn(phase: str = "provider_running", **fields: Any) -> dict[str, Any]:
    return {
        "turn_dir": "/artifacts/3",
        "artifacts_dir": "/artifacts/1",
        "pid": PID,
        "process_identity": "boot-1:99",
        "claim": "#4 | the claim",
        "turn_phase": phase,
        "finalizer_phase": None,
        **fields,
    }


def _requested(artifacts: Path, **fields: Any) -> dict[str, Any]:
    return ledger.new_requested_record(
        hijack_id="h-1",
        agent_name=AGENT,
        artifacts_dir=str(artifacts),
        provider="claude",
        model="opus",
        effort="high",
        target_key="target",
        **fields,
    )


def _held(artifacts: Path, **fields: Any) -> dict[str, Any]:
    record = ledger.create_record(_requested(artifacts, **fields))
    for event in ("begin_stop", "confirmed_stop"):
        record = ledger.cas_advance_record(record, {"event": event})
    return record


def _reboot(**turn: Any) -> dict[str, Any]:
    return {"restart_id": RESTART, "interrupted_turn": _turn(**turn)}


def _write_done(artifacts: Path, recovery: Any) -> None:
    (artifacts / "done.json").write_text(
        json.dumps({"outcome": "hijacked", "recovery": recovery})
    )


def _recovery(artifacts: Path) -> dict[str, Any]:
    done = read_json_dict(artifacts / "done.json")
    assert done is not None
    assert done["outcome"] == "hijacked"
    return done["recovery"]


@pytest.fixture(name="artifacts")
def _artifacts(tmp_path: Path, hijack_home: Path) -> Path:
    return make_artifacts(tmp_path)


def _target(artifacts: Path) -> HijackTarget:
    return HijackTarget(
        name=AGENT,
        artifacts_dir=str(artifacts),
        project_name="proj",
        project_file="/projects/proj.sase",
        artifacts_timestamp="20260712120000",
        is_home=False,
        pid=PID,
        claim_pid=PID,
        claim_pinned=True,
        cl_name="feature",
        workflow=None,
        workspace_num=WS,
        workspace_dir=None,
        status="RUNNING",
        lifecycle_phase="provider_running",
        is_monitor_turn=False,
        is_gate_turn=False,
        gate_state=None,
        agent_session=None,
        capabilities=["hijack"],
        model_alias=None,
        model_alias_trail=[],
        model_origin=None,
        provider="claude",
        model="opus",
        effort="high",
        run_started_at=None,
        done_outcome=None,
        done_recovery=None,
    )


# --- The ledger -------------------------------------------------------------


def test_a_hijack_is_personal_unless_a_restart_asks(artifacts: Path) -> None:
    held = _held(artifacts)
    assert held["origin"] == "person"
    assert held["restart_id"] is held["interrupted_turn"] is held["save_result"] is None
    assert agent_hijack_provenance(held)["held_by"] == "person"

    # A record from before these fields advances and stays personal.
    path = ledger.hijack_record_path("h-1")
    old = json.loads(path.read_text())
    for field in ("origin", "restart_id", "interrupted_turn", "save_result"):
        del old[field]
    path.write_text(json.dumps(old))
    assert agent_hijack_provenance(old)["held_by"] == "person"
    expired = ledger.cas_advance_record(old, {"event": "expire"})
    assert expired["origin"] == "person"


@pytest.mark.parametrize(
    "changes",
    [
        {"restart_id": " "},
        {"restart_id": None},
        {"origin": "person"},
        {"origin": "comet"},
    ],
)
def test_a_new_record_must_say_whose_hold_it_is(
    artifacts: Path, changes: dict[str, Any]
) -> None:
    record = {**_requested(artifacts, **_reboot()), **changes}
    assert agent_hijack_provenance(record)["held_by"] == "uncertain"
    with pytest.raises(ValueError, match="unusable hijack record"):
        ledger.create_record(record)
    assert ledger.list_active_records() == []


def test_a_reboot_hold_keeps_its_evidence_and_save_result(artifacts: Path) -> None:
    held = _held(artifacts, **_reboot(phase="finalizing"))
    assert agent_hijack_provenance(held) == {
        "held_by": "reboot",
        "restart_id": RESTART,
        "problem": None,
    }
    snapshot = {
        "repo": "/ws",
        "reference": "snap-1",
        "fingerprint": "tree-1",
        "manifest": "/snapshots/1/manifest.json",
    }
    failed = ledger.cas_advance_record(
        held,
        {
            "event": "record_save",
            "at": "2026-12-27T15:00:00-05:00",
            "save_result": {
                "state": "failed",
                "reason": "the pack is corrupt",
                "snapshots": [snapshot],
            },
        },
    )
    assert (failed["state"], failed["error"]) == ("held", None)
    assert failed["revision"] == held["revision"] + 1
    stored = ledger.load_record("h-1")
    assert stored == failed
    assert stored["interrupted_turn"] == _turn("finalizing")
    assert stored["save_result"] == {
        "state": "failed",
        "reason": "the pack is corrupt",
        "checked_at": "2026-12-27T15:00:00-05:00",
        "snapshots": [snapshot],
    }
    with pytest.raises(ledger.HijackLedgerConflict):
        ledger.cas_advance_record(
            held, {"event": "record_save", "save_result": {"state": "verified"}}
        )


# --- Stopping ---------------------------------------------------------------


def _stop(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, artifacts: Path, **reboot: Any
) -> HijackStopResult:
    install_target(monkeypatch, artifacts, make_project_file(tmp_path))
    deps = stop_deps(artifacts)
    subject, decision = resolve_and_decide(AGENT, deps=deps)
    assert subject.target is not None
    key = compute_target_key(subject, subject.target)
    assert ledger.claim_target_slot(key, "h-1") == "h-1"
    return execute_stop_transaction(
        AGENT,
        subject.target,
        target_key=key,
        resolved_id="h-1",
        adapter="llm",
        subject=subject,
        decision=decision,
        deps=deps,
        reason=None,
        source="test",
        **reboot,
    )


def test_a_stop_repeats_the_restart_in_the_intent_and_the_marker(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, artifacts: Path
) -> None:
    result = _stop(tmp_path, monkeypatch, artifacts, **_reboot())

    assert result.status == "held"
    assert result.record is not None
    assert agent_hijack_provenance(result.record)["restart_id"] == RESTART
    assert result.record["interrupted_turn"] == _turn()
    intent = read_json_dict(artifacts / ".sase_user_kill_pending")
    assert intent is not None
    assert (intent["mode"], intent["hijack_id"]) == ("hijack", "h-1")
    assert {key: intent[key] for key in REBOOT} == REBOOT
    assert _recovery(artifacts) == {**PERSONAL_RECOVERY, **REBOOT}


def test_a_personal_stop_leaves_its_markers_as_they_were(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, artifacts: Path
) -> None:
    result = _stop(tmp_path, monkeypatch, artifacts)

    assert result.status == "held"
    intent = read_json_dict(artifacts / ".sase_user_kill_pending")
    assert intent is not None
    assert not REBOOT.keys() & intent.keys()
    assert _recovery(artifacts) == PERSONAL_RECOVERY


def test_a_stop_without_a_usable_restart_id_touches_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, artifacts: Path
) -> None:
    result = _stop(tmp_path, monkeypatch, artifacts, restart_id="")

    assert (result.status, result.reason) == ("error", "record_refused")
    assert "nothing was signalled" in result.message
    assert ledger.list_active_records() == []
    assert not list(
        (ledger.hijack_record_path("h-1").parent / ledger.TARGET_INDEX_DIRNAME).glob(
            "*.json"
        )
    )
    assert not (artifacts / ".sase_user_kill_pending").exists()
    assert not (artifacts / "done.json").exists()


# --- The marker writers -----------------------------------------------------


def _write_intent(artifacts: Path, record: dict[str, Any]) -> None:
    assert write_user_kill_intent(
        artifacts,
        pid=PID,
        source="test",
        mode="hijack",
        hijack_id="h-1",
        provenance=record,
    )


@pytest.mark.parametrize(
    ("reboot", "expected"),
    [({}, PERSONAL_RECOVERY), (_reboot(), {**PERSONAL_RECOVERY, **REBOOT})],
)
def test_both_runner_writers_repeat_the_intent(
    tmp_path: Path,
    artifacts: Path,
    reboot: dict[str, Any],
    expected: dict[str, Any],
) -> None:
    _write_intent(artifacts, _requested(artifacts, **reboot))
    ensure_failed_done_marker(
        context=make_context(tmp_path),
        state=make_state(current_artifacts_dir=str(artifacts), exec_outcome="hijacked"),
        write_error_done_marker=write_error_done_marker,
    )
    assert _recovery(artifacts) == expected

    (artifacts / "done.json").unlink()
    loop = LoopState(
        current_prompt="prompt",
        current_role_suffix="",
        current_artifacts_dir=str(artifacts),
        loop_outcome="hijacked",
        sdd_spec_path=None,
        original_prompt="prompt",
    )
    other = tmp_path / "launch"
    other.mkdir()
    with patch(
        "sase.axe.run_agent_exec_finalize.save_chat_history",
        return_value=str(tmp_path / "chat.md"),
    ):
        _finalize_loop(
            make_exec_ctx(other, is_home_mode=False),
            loop,
            RetryTracker(retry_cfg=None),
            None,
        )
    assert _recovery(artifacts) == expected


def test_an_unknown_origin_reaches_the_marker_unchanged(artifacts: Path) -> None:
    _write_intent(artifacts, {"origin": "comet", "restart_id": ""})
    recovery = pending_hijack_recovery(artifacts)
    assert (recovery["origin"], recovery["restart_id"]) == ("comet", "")
    assert agent_hijack_provenance(recovery)["held_by"] == "uncertain"


def _settle_stop(artifacts: Path) -> None:
    ensure_hijacked_settlement(_target(artifacts), "h-1", pinned_by_us=False)


def _settle_latch(artifacts: Path) -> None:
    apply_latched_settlement(_target(artifacts), "h-1")


@pytest.mark.parametrize("settle", [_settle_stop, _settle_latch])
def test_the_fallback_writer_takes_the_restart_from_the_ledger(
    artifacts: Path, settle: Callable[[Path], None]
) -> None:
    _held(artifacts, **_reboot())
    # The intent of an older SASE does not name the restart.
    _write_intent(artifacts, {})
    settle(artifacts)
    assert _recovery(artifacts) == {**PERSONAL_RECOVERY, **REBOOT}


def test_the_fallback_writer_completes_the_marker_of_an_older_runner(
    artifacts: Path,
) -> None:
    _held(artifacts, **_reboot())
    _write_done(artifacts, {**PERSONAL_RECOVERY, "updated_at": "kept"})
    _settle_stop(artifacts)
    assert _recovery(artifacts) == {
        **PERSONAL_RECOVERY,
        **REBOOT,
        "updated_at": "kept",
    }

    # The marker of another hijack is not this restart's.
    other = {**PERSONAL_RECOVERY, "hijack_id": "h-2"}
    _write_done(artifacts, other)
    _settle_stop(artifacts)
    assert _recovery(artifacts) == other


# --- Rewrites ---------------------------------------------------------------


def _expire(record: dict[str, Any]) -> None:
    claim = WorkspaceClaim(WS, "ace(run)-1", "feature", pid=PID, pinned=True)
    with (
        patch(
            "sase.reboot.expiry.sweep_reboot_hold",
            side_effect=lambda *_: ledger.cas_advance_record(
                record, {"event": "expire"}
            ),
        ),
        patch(
            "sase.running_field.release_workspace",
            return_value=ClaimResult(success=True),
        ),
    ):
        assert expire_hijack_hold("/projects/proj.sase", claim, record, held_ttl_days=1)


def _resolve(record: dict[str, Any], action: str) -> dict[str, Any]:
    return ledger.cas_advance_record(
        record, {"event": "begin_resolution", "action": action}
    )


def _dismiss(record: dict[str, Any]) -> None:
    settle_release_dismiss(_resolve(record, "dismiss"))


def _continue(record: dict[str, Any]) -> None:
    settle_recovery(
        _resolve(record, "continue"), action="continue", successor_name="next"
    )


@pytest.mark.parametrize(
    ("rewrite", "state"),
    [(_expire, "expired"), (_dismiss, "dismissed"), (_continue, "resolved")],
)
@pytest.mark.parametrize("recovery", [{**PERSONAL_RECOVERY, **REBOOT}, None])
def test_a_rewrite_keeps_whose_hold_it_was(
    artifacts: Path,
    rewrite: Callable[[dict[str, Any]], None],
    state: str,
    recovery: dict[str, Any] | None,
) -> None:
    held = _held(artifacts, **_reboot())
    _write_done(artifacts, recovery)
    rewrite(held)
    written = _recovery(artifacts)
    assert written["state"] == state
    assert agent_hijack_provenance(written)["restart_id"] == RESTART


def test_a_rewrite_never_drops_a_restart_that_only_the_marker_names(
    artifacts: Path,
) -> None:
    # An older core drops fields that it does not know from the ledger.
    held = _held(artifacts)
    _write_done(artifacts, {**PERSONAL_RECOVERY, **REBOOT})
    _dismiss(held)
    assert agent_hijack_provenance(_recovery(artifacts))["held_by"] == "reboot"


# --- Scans ------------------------------------------------------------------


@pytest.mark.parametrize(
    ("fields", "expected"),
    [(REBOOT, ("reboot", RESTART)), ({}, (None, None))],
)
def test_full_and_compact_scans_decode_the_origin(
    tmp_path: Path, fields: dict[str, Any], expected: tuple[str | None, str | None]
) -> None:
    projects = tmp_path / "projects"
    artifacts = projects / "proj" / "artifacts" / "ace-run" / "20261227100000"
    artifacts.mkdir(parents=True)
    (artifacts / "agent_meta.json").write_text(json.dumps({"name": AGENT}))
    _write_done(artifacts, {**PERSONAL_RECOVERY, **fields})
    for scan in (scan_agent_artifacts, scan_agent_artifacts_list):
        (row,) = scan(projects).records
        assert row.done is not None and row.done.recovery is not None
        recovery = row.done.recovery
        assert recovery.hijack_id == "h-1"
        assert (recovery.origin, recovery.restart_id) == expected


# --- The prompt -------------------------------------------------------------


def _prompt(artifacts: Path, record: dict[str, Any], context: str = "fork") -> Any:
    (artifacts / "raw_prompt.md").write_text(
        "%wait:other\n%model:@large\nDo the task.\n"
    )
    with patch.object(
        _preview_prompt, "_budget_decision", lambda *_, **__: {"kind": "fits"}
    ):
        return build_hijack_continuation_prompt(record, successor_context=context)


def _checks_the_restart_frame(prompt: str) -> None:
    assert "A restart of this machine interrupted `sase-7f.2`" in prompt
    assert "`git status` and `git diff`" in prompt
    assert "The user stopped" not in prompt
    assert prompt.endswith("\n\nDo the task.\n")
    assert "%wait" not in prompt and "@large" not in prompt


@pytest.mark.parametrize("scope", ["llm", "processless"])
@pytest.mark.parametrize("context", ["fork", "brief"])
def test_a_working_turn_that_a_restart_cut_off_keeps_its_transcript(
    artifacts: Path, scope: str, context: str
) -> None:
    (artifacts / "chat.md").write_text(
        "## Prompt\n\nDo the task.\n\n## Response\n\nPartial work\n"
    )
    result = _prompt(artifacts, _held(artifacts, scope=scope, **_reboot()), context)
    _checks_the_restart_frame(result.prompt)
    assert result.context_mode == context
    assert (f"#fork:{AGENT}" in result.prompt) is (context == "fork")
    assert result.transcript_path == str(artifacts / "chat.md")
    assert "check whether it already took effect" in result.prompt
    assert "half done" not in result.prompt


def test_same_boot_continuation_does_not_claim_a_reboot(
    artifacts: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr("sase.core.process_identity.current_boot_id", lambda: "boot-1")
    prompt = _prompt(artifacts, _held(artifacts, **_reboot())).prompt
    assert "This machine has not restarted" in prompt
    assert "A restart of this machine interrupted" not in prompt
    assert prompt.endswith("\n\nDo the task.\n")


def test_the_phase_from_before_the_stop_decides_about_the_warning(
    artifacts: Path,
) -> None:
    meta = read_json_dict(artifacts / "agent_meta.json")
    assert meta is not None
    # What the shutdown wrote afterwards does not count.
    (artifacts / "agent_meta.json").write_text(
        json.dumps({**meta, "lifecycle_phase": "waiting"})
    )
    result = _prompt(artifacts, _held(artifacts, **_reboot(phase="finalizing")))
    assert result.context_mode == "brief"
    assert "a commit may be half done" in result.prompt


@pytest.mark.parametrize("phase", ["booting", "waiting", "preparing"])
def test_a_turn_that_had_not_started_is_relaunched(artifacts: Path, phase: str) -> None:
    held = _held(artifacts, scope="processless", **_reboot(phase=phase))
    result = _prompt(artifacts, held)
    _checks_the_restart_frame(result.prompt)
    assert result.context_mode == "unstarted"
    assert "before it reached its provider" in result.prompt


def test_only_a_verified_snapshot_is_offered(artifacts: Path) -> None:
    held = _held(artifacts, **_reboot())
    held["snapshots"] = [{"reference": "snap-best-effort"}]
    unverified = _prompt(artifacts, held).prompt
    assert "no verified recovery snapshot" in unverified
    assert "snap-best-effort" not in unverified

    held["save_result"] = {
        "state": "verified",
        "snapshots": [{"reference": "snap-verified"}],
    }
    assert "`snap-verified`" in _prompt(artifacts, held).prompt


@pytest.mark.parametrize("old", [False, True])
def test_a_personal_hijack_keeps_its_wording(artifacts: Path, old: bool) -> None:
    held = _held(artifacts)
    if old:
        for field in ("origin", "restart_id", "interrupted_turn", "save_result"):
            del held[field]
    prompt = _prompt(artifacts, held).prompt
    assert "**Hijack continuation.** The user stopped `sase-7f.2`" in prompt
    assert "restart" not in prompt.lower()
