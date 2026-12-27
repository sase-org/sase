"""The healer starts a held handoff again, once, and never repeats its prompt."""

from __future__ import annotations

import dataclasses
import json
import os
from collections.abc import Callable
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from sase.agent.auto_restart import ledger as ledger_mod
from sase.agent.auto_restart.forward import (
    find_replacement_artifacts_dir,
    recovery_in_flight,
)
from sase.agent.auto_restart.healer import HealerOutcome, HealerTarget, heal_one
from sase.agent.staged_handoff import (
    STAGED_HANDOFF_RECEIPT_FILENAME,
    acquire_adoption_lock,
)
from sase.axe._run_agent_exec_staged_recovery_shared import StagedRecoveryResult
from tests._agent_auto_restart_healer_helpers import (
    healer_quiet_notifications as healer_quiet_notifications,
    healer_tmp_home as healer_tmp_home,
    ok_probe_result,
    ok_quiescence,
)
from tests._held_handoff_helpers import (
    AGENT_NAME,
    DEAD_PID,
    FAILED_AT,
    STAGED_ID,
    held_origin,
    read_json,
    write_json,
    write_receipt,
    write_successor,
)

NOW = FAILED_AT.timestamp() + 60
ADOPTED_AT = "2026-12-27T02:42:00Z"


class _Recovery:
    """Stands in for host recovery and records how often it was asked."""

    def __init__(self, effect: Callable[[Path], StagedRecoveryResult]) -> None:
        self.effect = effect
        self.calls: list[tuple[str, str]] = []

    def __call__(self, artifacts_dir: str, staged_id: str) -> StagedRecoveryResult:
        self.calls.append((artifacts_dir, staged_id))
        return self.effect(Path(artifacts_dir))


def _member(origin: Path) -> str:
    return str(origin.parent / "20261226213812")


def _adopts(origin: Path) -> StagedRecoveryResult:
    refs = {"member_artifacts_dir": _member(origin)}
    write_receipt(origin, outcome="adopted", refs=refs, adopted_at=ADOPTED_AT)
    return StagedRecoveryResult(True, False, "adopt", destination=refs)


def _holds(_origin: Path) -> StagedRecoveryResult:
    return StagedRecoveryResult(False, False, "hold", reason="claim conflict")


def _classify(assembled: Any) -> Any:
    """Classify for real, with the update witnesses this repo cannot supply."""
    from sase.core.agent_auto_restart_facade import classify_agent_failure

    witnesses = dataclasses.replace(
        assembled.witnesses,
        boot_identity="sase@35f95fcafb",
        current_identity="sase@6e73fa58e3",
    )
    return classify_agent_failure(assembled.context, witnesses, assembled.facts)


def _never(*_args: object, **_kwargs: object) -> None:
    pytest.fail("a held handoff must never relaunch its agent")


def _heal(origin: Path, recovery: _Recovery, **overrides: Any) -> HealerOutcome:
    options: dict[str, Any] = {
        "classify": _classify,
        "check_quiescence": ok_quiescence,
        "run_probe": lambda _modules, binding_checks: ok_probe_result(),
        "plan_restart": _never,
        "execute_restart": _never,
        "recover_handoff": recovery,
        "now": NOW,
        **overrides,
    }
    return heal_one(HealerTarget(origin, "proj", AGENT_NAME), **options)


def _record() -> ledger_mod.StoredLedgerRecord:
    (stored,) = ledger_mod.iter_ledger_records()
    return stored


def _recovery_state(origin: Path) -> dict[str, Any]:
    return read_json(origin / "done.json")["recovery"]


def _ring(origin: Path) -> None:
    write_json(
        ledger_mod.auto_restart_root() / "doorbell" / "bell.json",
        {"artifacts_dir": str(origin), "agent_name": AGENT_NAME, "project": "proj"},
    )


def _abandon_claim() -> None:
    """Make the recorded claim belong to a healer that is gone."""
    stored = _record()
    ledger_mod.store_ledger_record(stored, extra={"python_claimer_pid": DEAD_PID})


def test_the_incident_is_healed_without_repeating_the_prompt(
    tmp_home: Path, tmp_path: Path, quiet_notifications: dict[str, list]
) -> None:
    origin = held_origin(tmp_path)
    _ring(origin)
    recovery = _Recovery(_adopts)

    outcome = _heal(origin, recovery)

    assert (outcome.action, outcome.reason) == ("readopted", "readopt")
    assert recovery.calls == [(str(origin), STAGED_ID)]
    stored = _record()
    assert stored.record.state == "launched"
    assert stored.record.launched_artifacts_dir == _member(origin)
    assert ledger_mod.is_readopt(stored)
    assert stored.extra[ledger_mod.STAGED_ID_KEY] == STAGED_ID
    assert stored.extra["python_verdict"]["mode"] == "readopt"
    assert read_json(origin / "done.json")["outcome"] == "failed"
    assert _recovery_state(origin)["state"] == "readopted"
    assert ledger_mod.list_doorbells() == []
    (announced,) = quiet_notifications["relaunch"]
    assert announced["handoff"] is True
    assert quiet_notifications["escalation"] == quiet_notifications["resurface"] == []

    # The starter still exists, so a wait on it is not forwarded or parked.
    assert find_replacement_artifacts_dir(origin) is None
    assert not recovery_in_flight(origin)

    again = _heal(origin, recovery)
    assert again.reason == "already_launched"
    assert len(recovery.calls) == 1
    assert len(quiet_notifications["relaunch"]) == 1


@pytest.mark.parametrize("runner", ["alive", "unknown"])
def test_a_runner_not_proven_dead_defers_without_spending_the_attempt(
    tmp_home: Path,
    tmp_path: Path,
    quiet_notifications: dict[str, list],
    monkeypatch: pytest.MonkeyPatch,
    runner: str,
) -> None:
    origin = held_origin(tmp_path)
    recovery = _Recovery(_adopts)
    observed = [runner]
    monkeypatch.setattr(
        "sase.axe.run_agent_exec_staged_recovery_facts.observe_runner",
        lambda _meta: observed[0],
    )

    assert _heal(origin, recovery).action == "deferred"
    assert _record().record.state == "deferred"
    assert ledger_mod.ACTION_KEY not in _record().extra
    assert recovery.calls == []

    _abandon_claim()
    observed[0] = "dead"
    assert _heal(origin, recovery, now=NOW + 60).action == "readopted"
    assert len(recovery.calls) == 1


def test_a_runner_that_never_dies_ends_in_a_readopt_hint(
    tmp_home: Path, tmp_path: Path, quiet_notifications: dict[str, list]
) -> None:
    origin = held_origin(tmp_path)
    meta = read_json(origin / "agent_meta.json")
    del meta["pid"]
    write_json(origin / "agent_meta.json", meta)
    recovery = _Recovery(_adopts)

    assert _heal(origin, recovery).action == "deferred"
    _abandon_claim()
    outcome = _heal(origin, recovery, now=NOW + 86_400)

    assert outcome.reason == "deferred_expired"
    assert recovery.calls == []
    _assert_readopt_hint(quiet_notifications)


def _assert_readopt_hint(notifications: dict[str, list]) -> None:
    (message,) = [*notifications["escalation"], *notifications["resurface"]]
    text = " ".join(str(value) for value in message.values())
    assert f"sase agent readopt {AGENT_NAME}" in text
    assert ",x" not in text


@pytest.mark.parametrize("probe_result", ["failed", "empty"])
def test_a_probe_that_proves_nothing_defers(
    tmp_home: Path,
    tmp_path: Path,
    quiet_notifications: dict[str, list],
    monkeypatch: pytest.MonkeyPatch,
    probe_result: str,
) -> None:
    origin = held_origin(tmp_path)
    recovery = _Recovery(_adopts)
    probed: list[list[str]] = []

    def probe(modules: list[str], *, binding_checks: object) -> SimpleNamespace:
        del binding_checks
        probed.append(modules)
        return SimpleNamespace(ok=False, failures=("sase.procs: torn",), detail="")

    if probe_result == "empty":
        monkeypatch.setattr(
            "sase.agent.auto_restart.probe.probe_modules_for_frames",
            lambda *_args, **_kwargs: [],
        )

    outcome = _heal(origin, recovery, run_probe=probe)

    assert outcome.action == "deferred"
    assert "probe" in outcome.reason_text
    assert recovery.calls == []
    if probe_result == "failed":
        assert "sase.procs.runtime" in probed[0]
        assert "sase.monitor.start_stage_adopt" in probed[0]
    else:
        assert probed == []


def test_a_dry_run_changes_nothing(
    tmp_home: Path, tmp_path: Path, quiet_notifications: dict[str, list]
) -> None:
    from sase.agent.auto_restart.healer_flow import heal_claimed

    origin = held_origin(tmp_path)
    before = {p: p.read_bytes() for p in origin.iterdir() if p.is_file()}
    record = ledger_mod.claim_ledger_record(
        key="k", lineage_root="r", agent_name=AGENT_NAME, project="proj"
    )
    assert record is not None
    recovery = _Recovery(_adopts)

    outcome = heal_claimed(
        record,
        HealerTarget(origin, "proj", AGENT_NAME),
        done=read_json(origin / "done.json"),
        meta=read_json(origin / "agent_meta.json"),
        dry_run=True,
        classify=_classify,
        check_quiescence=ok_quiescence,
        run_probe=lambda _modules, binding_checks: ok_probe_result(),
        recover_handoff=recovery,
        now=NOW,
    )

    assert (outcome.action, outcome.reason) == ("dry_run", "would_readopt")
    assert recovery.calls == []
    assert _record().record.state == "claimed"
    after = {p: p.read_bytes() for p in origin.iterdir() if p.is_file()}
    assert after == before


def _ask_question(origin: Path) -> None:
    write_json(origin / "pending_question.json", {"question": "?"})


def _legacy_marker(origin: Path) -> None:
    write_json(origin / ".sase_monitor_pending", {"monitor_id": "old"})


@pytest.mark.parametrize("wait", [_ask_question, _legacy_marker])
def test_a_row_that_waits_on_someone_is_left_alone(
    tmp_home: Path,
    tmp_path: Path,
    quiet_notifications: dict[str, list],
    wait: Callable[[Path], None],
) -> None:
    origin = held_origin(tmp_path)
    wait(origin)
    recovery = _Recovery(_adopts)

    outcome = _heal(origin, recovery)

    assert (outcome.action, outcome.reason) == ("declined", "needs_user_decision")
    assert recovery.calls == []
    _assert_readopt_hint(quiet_notifications)


def test_a_delivery_without_its_successor_is_left_alone(
    tmp_home: Path, tmp_path: Path, quiet_notifications: dict[str, list]
) -> None:
    origin = held_origin(tmp_path, "pipe")
    recovery = _Recovery(_adopts)

    assert _heal(origin, recovery).reason == "needs_user_decision"
    assert recovery.calls == []


def test_a_canceled_bead_starts_nothing_and_says_nothing(
    tmp_home: Path,
    tmp_path: Path,
    quiet_notifications: dict[str, list],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    origin = held_origin(tmp_path)
    monkeypatch.setattr(
        "sase.agent.auto_restart._healer_common.canceled_start",
        lambda _dir: SimpleNamespace(reason="its bead was canceled"),
    )
    recovery = _Recovery(_adopts)

    assert _heal(origin, recovery).reason == "bead_canceled"
    assert recovery.calls == []
    assert not any(quiet_notifications.values())


def test_a_handoff_already_started_by_hand_is_not_announced(
    tmp_home: Path, tmp_path: Path, quiet_notifications: dict[str, list]
) -> None:
    origin = held_origin(tmp_path)
    write_receipt(origin, outcome="adopted", adopted_at="2026-12-27T02:41:00Z")
    recovery = _Recovery(_adopts)

    outcome = _heal(origin, recovery)

    assert (outcome.action, outcome.reason) == ("declined", "already_readopted")
    assert _recovery_state(origin)["state"] == "readopted"
    assert recovery.calls == []
    assert not any(quiet_notifications.values())


def test_an_adoption_by_hand_during_the_attempt_is_reused_quietly(
    tmp_home: Path, tmp_path: Path, quiet_notifications: dict[str, list]
) -> None:
    origin = held_origin(tmp_path)

    def loses_the_race(path: Path) -> StagedRecoveryResult:
        _adopts(path)
        return StagedRecoveryResult(False, False, "hold", reason="lock is busy")

    outcome = _heal(origin, _Recovery(loses_the_race))

    assert (outcome.action, outcome.reason) == ("readopted", "already_readopted")
    assert _record().record.launched_artifacts_dir == _member(origin)
    assert _record().extra[ledger_mod.ADOPTED_BY_HAND_KEY] is True
    assert not any(quiet_notifications.values())


def test_a_busy_adoption_lock_defers_before_the_attempt_is_spent(
    tmp_home: Path, tmp_path: Path, quiet_notifications: dict[str, list]
) -> None:
    origin = held_origin(tmp_path)
    recovery = _Recovery(_adopts)

    with acquire_adoption_lock(origin):
        assert _heal(origin, recovery).action == "deferred"

    assert _record().record.state == "deferred"
    assert recovery.calls == []


def _raises(_origin: Path) -> StagedRecoveryResult:
    raise ImportError("still torn")


def _adopts_nowhere(origin: Path) -> StagedRecoveryResult:
    refs = {"member_artifacts_dir": str(origin / "missing")}
    write_receipt(origin, outcome="adopted", refs=refs, adopted_at=ADOPTED_AT)
    return StagedRecoveryResult(True, False, "adopt", destination=refs)


@pytest.mark.parametrize(
    ("effect", "reason"),
    [
        (_holds, "claim conflict"),
        (_raises, "ImportError: still torn"),
        (_adopts_nowhere, "could not be verified"),
    ],
)
def test_a_failed_attempt_settles_loudly_and_is_never_repeated(
    tmp_home: Path,
    tmp_path: Path,
    quiet_notifications: dict[str, list],
    effect: Callable[[Path], StagedRecoveryResult],
    reason: str,
) -> None:
    origin = held_origin(tmp_path)
    _ring(origin)
    recovery = _Recovery(effect)

    outcome = _heal(origin, recovery)

    assert outcome.action == "declined"
    assert reason in outcome.reason_text
    stored = _record()
    assert stored.record.state == "settled_failed"
    assert stored.record.decline_reason == "readopt_failed"
    assert stored.record.launched_artifacts_dir is None
    assert _recovery_state(origin)["state"] == "declined"
    assert reason in _recovery_state(origin)["reason_text"]
    assert ledger_mod.list_doorbells() == []
    assert quiet_notifications["relaunch"] == []
    assert len(quiet_notifications["escalation"]) == 1
    if effect is not _adopts_nowhere:
        _assert_readopt_hint(quiet_notifications)

    # A later doorbell for the same lineage finds its one attempt spent.
    _ring(origin)
    assert _heal(origin, recovery, now=NOW + 60).action == "declined"
    assert len(recovery.calls) == 1
    assert ledger_mod.list_doorbells() == []


def _interrupt(origin: Path, *, adopt: bool) -> None:
    """Leave the ledger as a healer that died during its attempt would."""

    class _Died(BaseException):
        pass

    def dies(path: Path) -> StagedRecoveryResult:
        if adopt:
            _adopts(path)
        raise _Died

    with pytest.raises(_Died):
        _heal(origin, _Recovery(dies))
    assert _record().record.state == "launching"
    assert _recovery_state(origin)["state"] == "launching"
    _abandon_claim()


def test_an_attempt_interrupted_before_adoption_is_not_repeated(
    tmp_home: Path, tmp_path: Path, quiet_notifications: dict[str, list]
) -> None:
    origin = held_origin(tmp_path)
    _interrupt(origin, adopt=False)
    recovery = _Recovery(_adopts)

    outcome = _heal(origin, recovery, now=NOW + 60)

    # The member's name and age predate the attempt, so they prove nothing.
    assert outcome.action == "declined"
    assert "interrupted" in outcome.reason_text
    assert recovery.calls == []
    assert _record().record.state == "settled_failed"
    _assert_readopt_hint(quiet_notifications)


def test_an_attempt_interrupted_after_adoption_is_found_by_its_receipt(
    tmp_home: Path, tmp_path: Path, quiet_notifications: dict[str, list]
) -> None:
    origin = held_origin(tmp_path)
    _interrupt(origin, adopt=True)
    recovery = _Recovery(_adopts)

    outcome = _heal(origin, recovery, now=NOW + 60)

    assert outcome.action == "readopted"
    assert recovery.calls == []
    assert _record().record.launched_artifacts_dir == _member(origin)
    assert len(quiet_notifications["relaunch"]) == 1


def test_an_attempt_interrupted_after_delivery_only_finishes_its_bookkeeping(
    tmp_home: Path, tmp_path: Path, quiet_notifications: dict[str, list]
) -> None:
    origin = held_origin(tmp_path, "pipe")
    child = write_successor(
        tmp_path, origin, delivery_state="submitted", updates={"launch_pid": 4242}
    )
    _interrupt(origin, adopt=False)
    refs = {"successor_artifacts_dir": str(child)}
    recovery = _Recovery(
        lambda _origin: StagedRecoveryResult(True, False, "adopt", destination=refs)
    )

    outcome = _heal(origin, recovery, now=NOW + 60)

    assert outcome.action == "readopted"
    assert len(recovery.calls) == 1
    assert _record().record.launched_artifacts_dir == str(child)


def test_the_one_allowed_replacement_is_told_to_readopt(
    tmp_home: Path, tmp_path: Path, quiet_notifications: dict[str, list]
) -> None:
    """An agent restarted once already gets no second automatic attempt."""
    origin = held_origin(tmp_path)
    meta = read_json(origin / "agent_meta.json")
    write_json(
        origin / "agent_meta.json",
        {**meta, "auto_restart": {"lineage_root": "root", "ledger_key": "proj__root"}},
    )
    recovery = _Recovery(_adopts)

    assert _heal(origin, recovery).reason == "already_restarted"
    assert recovery.calls == []


def test_the_receipt_of_a_failed_attempt_stays_held(
    tmp_home: Path, tmp_path: Path, quiet_notifications: dict[str, list]
) -> None:
    """With the real host recovery: an unusable claim keeps the hold retryable."""
    origin = held_origin(tmp_path)
    (origin / "finalizer_result.json").unlink()
    before = (origin / STAGED_HANDOFF_RECEIPT_FILENAME).read_text(encoding="utf-8")

    outcome = heal_one(
        HealerTarget(origin, "proj", AGENT_NAME),
        classify=_classify,
        check_quiescence=ok_quiescence,
        run_probe=lambda _modules, binding_checks: ok_probe_result(),
        plan_restart=_never,
        execute_restart=_never,
        now=NOW,
    )

    assert outcome.reason == "readopt_failed"
    assert "settlement" in outcome.reason_text
    after = (origin / STAGED_HANDOFF_RECEIPT_FILENAME).read_text(encoding="utf-8")
    assert json.loads(after) == json.loads(before)
    assert os.path.exists(_member(origin))
