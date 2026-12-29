"""One reboot continuation uses one ordinary recovery, even across crashes."""

from __future__ import annotations

import shutil
import threading
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

from sase.agent.hijack import ledger, recover_settle
from sase.agent.hijack import _recover_dispatch as dispatch
from sase.agent.hijack import _recover_reconcile_observation as evidence
from sase.agent.hijack.recover import recover_hijacked_agent
from sase.agent.user_kill import AgentTerminationResult
from sase.core.machine_restart_facade import (
    begin_planned_restart,
    judge_before_restart,
    judge_restart_hold,
)
from sase.core.process_identity import process_identity_token
from sase.reboot import facts, recovery, successor
from sase.reboot._pause_stop import hold_observation
from sase.reboot.facts import read_claims, turn_of_process
from sase.reboot.pause import pause_turn
from sase.reboot.readiness import Readiness
from sase.reboot.records import read_record, read_turn_records
from sase.reboot.replay import settle_launches
from sase.reboot.returns import ReturnResult
from sase.reboot.successor import continue_turn
from tests._agent_hijack_recovery_transaction_support import Transaction, parent_done
from tests._reboot_helpers import PROJECT, Agents, Machine, change_json
from tests.workspace_provider.test_rescue._helpers import init_repo, redirect_state


class Interrupted(BaseException):
    """A process disappeared between two durable steps."""


class Paused:
    def __init__(
        self,
        root: Path,
        monkeypatch: pytest.MonkeyPatch,
        *,
        beside: Paused | None = None,
        session: str = "acme",
        project: str = PROJECT,
    ) -> None:
        """With *beside* it works in *project* on the machine of that agent."""
        if beside is None:
            redirect_state(root, monkeypatch)
            self.machine = Machine(monkeypatch)
            self.machine.restart("a")
        else:
            root.mkdir()
            self.machine = beside.machine
        machine = self.machine
        self.txn = txn = Transaction(
            monkeypatch, root, create_hold=False, session=session
        )
        if beside is not None:
            txn.state_root = beside.txn.state_root
            monkeypatch.setenv("SASE_HOME", str(txn.state_root))
        monkeypatch.setattr("sase.agent.bead_cancel.cancel_stops_agents", lambda: False)
        monkeypatch.setattr(Readiness, "of_provider", lambda self, provider: None)
        monkeypatch.setattr(Readiness, "of_beads", lambda self, project: None)
        init_repo(txn.workspace_dir)
        init_repo(txn.linked_repo)
        meta = read_record(txn.parent / "agent_meta.json")
        directory = Agents(machine, root).working(
            **meta,
            project=project,
            agent_session=session,
            llm_provider="claude",
            model="opus",
            effort="high",
            workspace=3,
            workspace_dir=str(txn.workspace_dir),
            pid=111,
            saved_start=False,
        )
        for path in txn.parent.iterdir():
            if path.name not in {"agent_meta.json", "done.json"}:
                shutil.copy(path, directory / path.name)
        txn.parent = directory
        self.key = str(directory)
        turn = turn_of_process([read_turn_records(directory)])
        txn.project_file = Path(turn.project_file)
        (claim,) = read_claims(turn.project_file)
        self.turn = replace(turn, claim=claim.to_line().strip())

    def pause(self, *, opt_in: bool = False) -> None:
        self.machine.restart("b")
        self.hold_after_boot(opt_in=opt_in)
        with self.machine.store.change("boot-b") as change:
            change.retire_boots()
            if not opt_in:
                change.advance([{"event": "settled"}])

    def hold_after_boot(self, *, opt_in: bool = False, saved: bool = True) -> None:
        self.txn.token = process_identity_token(self.txn.pid)
        paused = pause_turn(self.machine.store, "boot-b", self.turn)
        assert paused.hold and paused.hijack_id and paused.work_saved is saved, paused
        self.txn.hijack_id = paused.hijack_id
        self.hold = paused.hold
        state = self.machine.state()
        assert state.record
        observed = hold_observation(
            state, self.turn, self.txn.record(), continue_after_unplanned=opt_in
        )
        decision = judge_restart_hold(state.record, observed)
        self.machine.advance({"event": "agent_decided", "verdict": decision["verdict"]})

    def row(self) -> dict[str, Any]:
        return self.machine.state().agent_row(self.key)

    def run(self, *, resume: bool = False, **kw: Any) -> ReturnResult:
        return continue_turn(
            self.machine.store,
            self.key,
            resume=self.hold if resume else None,
            deps=replace(self.txn.deps(), load_subject=None),
            **kw,
        )

    def resolver_died(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr(evidence, "_pid_live", lambda *a, **kw: False)
        monkeypatch.setattr(evidence, "_resolving_age_seconds", lambda *a, **kw: 600.0)


@pytest.fixture
def work(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Paused:
    work = Paused(tmp_path, monkeypatch)
    work.pause()
    return work


def test_resume_after_settlement_without_a_runner_start(work: Paused) -> None:
    assert work.run().outcome == "left"
    assert work.row()["state"] == "held"
    assert work.machine.state().record["state"] == "settled"  # type: ignore[index]
    result = work.run(resume=True)
    assert result.outcome == "back", result
    assert work.row()["launch_id"] == work.txn.record()["launch_identity"]
    assert work.txn.record()["inheritance_acknowledged"]
    assert parent_done(work.txn)["recovery"]["successor"] == "acme--4"
    assert work.run(resume=True).outcome == "back"
    assert not settle_launches(work.machine.store)
    (call,) = work.txn.provider_calls
    assert (call["workspace_num"], call["workspace_dir"]) == (
        3,
        str(work.txn.workspace_dir),
    )
    assert (call["bead"], call["goal"], call["model"]) == (
        "sase-1",
        "goal-1",
        "claude/opus@high",
    )
    assert "Finish the task." in call["prompt"]
    assert "restart" in call["prompt"].lower()
    assert len(work.txn.bundles()) == 1


def _same_boot(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Paused:
    """An agent that works in this boot, and that a stop would end."""
    work = Paused(tmp_path, monkeypatch)
    live = {work.turn.pid}
    monkeypatch.setattr("sase.agent.process_tree.process_is_running", live.__contains__)
    monkeypatch.setattr(
        "sase.reboot._facts_reader.process_identity_token",
        lambda pid: work.turn.process_identity,
    )
    monkeypatch.setattr(
        "sase.agent.user_kill.surviving_agent_processes",
        lambda pid, **kw: tuple(live),
    )

    def terminate(pid: int, **kw: Any) -> AgentTerminationResult:
        live.remove(pid)
        return AgentTerminationResult(True, "killed", pid, pid)

    monkeypatch.setattr("sase.agent.user_kill.terminate_agent_processes", terminate)
    return work


def _plan_same_boot(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Paused:
    work = _same_boot(tmp_path, monkeypatch)
    machine = work.machine
    with machine.store.change(None) as change:
        change.begin_restart(
            begin_planned_restart(
                restart_id="planned",
                host="athena",
                boot_id="a",
                at=machine.now,
                previous=None,
            )
        )
        (before,) = judge_before_restart(
            [facts.pause_facts(change.state, work.turn, None)]
        )
        change.advance(
            [
                {"event": "agent_listed", "verdict": before, "name": "acme--3"},
                {"event": "pausing_began"},
            ],
            turns=[work.turn],
        )
    return work


def test_same_boot_cancel_keeps_planned_consent(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    work = _plan_same_boot(tmp_path, monkeypatch)
    machine = work.machine
    paused = pause_turn(machine.store, "planned", work.turn)
    assert paused.hold and paused.hijack_id
    work.txn.hijack_id = paused.hijack_id
    machine.advance({"event": "cancel_began", "note": "called off"})
    monkeypatch.setattr(
        successor, "RecoveryDeps", lambda: replace(work.txn.deps(), load_subject=None)
    )
    done = recovery.recover(machine.store, seconds=30)
    assert done.canceled and done.back == 1, done
    (call,) = work.txn.provider_calls
    assert "has not restarted" in call["prompt"]
    record = machine.state().record
    assert record and record["state"] == "canceled" and record["note"] == "called off"
    assert work.row()["state"] == "back"


@pytest.mark.parametrize("path", ["reboot", "cancel", "retry_on_cancel"])
def test_planned_failure_survives_until_an_explicit_resume_or_verified_retry(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, path: str
) -> None:
    from sase.reboot.status import agent_statuses

    work = _plan_same_boot(tmp_path, monkeypatch)
    machine = work.machine
    monkeypatch.setattr("sase.config.get_reboot_continue_after_unplanned", lambda: True)
    # A broken inventory makes actual snapshot verification fail even if
    # every known checkout saved successfully.
    broken = work.txn.parent / "opened_siblings.json"
    broken.write_text("{}")
    first = pause_turn(machine.store, "planned", work.turn)
    assert first.custody and not first.work_saved and first.hold and first.hijack_id, (
        first
    )
    assert "missing opened repository list" in first.reason
    assert work.row()["state"] == "pausing"
    work.txn.hijack_id = first.hijack_id
    if path == "reboot":
        accepted = pause_turn(
            machine.store, "planned", work.turn, accept_unsaved=first.hold
        )
        assert accepted == first
        assert work.row()["state"] == "paused" and not work.row()["continue_agreed"]
        machine.advance({"event": "reboot_ordered"})
        machine.boot("b")
        assert machine.scan().complete
        assert work.row()["reason"] == "work_not_saved"
        machine.advance({"event": "settled"})
        machine.boot("c")
        assert machine.scan().complete
        machine.advance({"event": "settled"})
        work.txn.token = process_identity_token(work.txn.pid)
    else:
        # Simulate losing the caller before it could answer. Reopen the
        # original turn from disk, including the claim as it was before pinning.
        machine.advance({"event": "cancel_began"})
        if path == "retry_on_cancel":
            broken.unlink()
        repaired = pause_turn(machine.store, "planned", machine.state().turns[work.key])
        assert repaired.custody and repaired.hijack_id == first.hijack_id
        if path == "retry_on_cancel":
            assert repaired.work_saved and work.row()["continue_agreed"]
            assert work.run().outcome == "back"
            machine.advance({"event": "canceled"})
            assert len(work.txn.provider_calls) == 1
            return
        assert not repaired.work_saved
        assert work.run(continue_after_unplanned=True).outcome == "left"
        machine.advance({"event": "canceled"})

    assert work.row()["state"] == "held"
    assert work.row()["hold"] == first.hold and work.row()["note"] == first.reason
    assert not work.row()["continue_agreed"] and not work.row()["resume_requested"]
    assert read_claims(work.turn.project_file)[0].pinned
    status = agent_statuses(machine.state())[work.key]
    assert (
        status.action == "resume" and status.save_state == "failed" and status.warnings
    )
    assert not work.txn.provider_calls
    broken.unlink()
    work.hold = first.hold
    assert work.run(resume=True).outcome == "back"
    assert len(work.txn.provider_calls) == 1


def test_bare_predecessor_promoted_before_reservation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    work = Paused(tmp_path, monkeypatch)
    meta = work.txn.parent / "agent_meta.json"
    change_json(meta, lambda row: row.update(name="acme", agent_session=None))
    work.pause()

    def interrupt(*args: Any, **kw: Any) -> None:
        raise Interrupted

    with monkeypatch.context() as patch, pytest.raises(Interrupted):
        patch.setattr(ledger, "cas_advance_record", interrupt)
        work.run(resume=True)
    assert read_record(meta)["name"].endswith("acme--0")
    settle_launches(work.machine.store)
    change_json(meta, lambda row: row.update(name="acme--2"))
    assert "session member changed" in work.run().note
    change_json(meta, lambda row: row.update(name="acme--0"))
    result = work.run()
    assert result.outcome == "back", result
    assert len(work.txn.provider_calls) == 1


@pytest.mark.parametrize("enabled", [True, False])
def test_unplanned_consent_is_rechecked_before_launch(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, enabled: bool
) -> None:
    work = Paused(tmp_path, monkeypatch)
    work.pause(opt_in=True)
    assert work.row()["state"] == "pending"
    monkeypatch.setattr("sase.config.get_reboot_recover_agents", lambda: enabled)
    work.run(continue_after_unplanned=True)
    assert work.row()["state"] == ("back" if enabled else "held")
    assert len(work.txn.provider_calls) == int(enabled)


@pytest.mark.parametrize("probe", ["of_git", "of_provider", "of_beads"])
def test_defer_preserves_only_the_exact_request(
    work: Paused, monkeypatch: pytest.MonkeyPatch, probe: str
) -> None:
    def offline(self: Readiness, *args: Any) -> str:
        with work.machine.store.change("boot-b", timeout=0):
            return "offline"

    with monkeypatch.context() as patch:
        patch.setattr(Readiness, probe, offline)
        result = work.run(resume=True)
    assert result.outcome == "deferred" and result.note == "offline"
    assert work.row()["resume_requested"] and work.row()["note"] == "offline"
    assert not work.txn.bundles()
    assert work.run().outcome == "back"


def test_changed_claim_or_stale_resume_cannot_launch(work: Paused) -> None:
    stale = {**work.hold, "revision": 1}
    assert continue_turn(work.machine.store, work.key, resume=stale).outcome == "left"
    spec = work.txn.project_file
    spec.write_text(spec.read_text().replace(" | PINNED", ""))
    assert "claim" in work.run(resume=True).note
    assert not work.row()["resume_requested"] and not work.txn.bundles()


def test_canceled_after_refresh_is_not_launched(
    work: Paused, monkeypatch: pytest.MonkeyPatch
) -> None:
    def refresh(self: Readiness, project: str) -> None:
        monkeypatch.setattr("sase.agent.bead_cancel.cancel_stops_agents", lambda: True)
        monkeypatch.setattr(facts, "_canceled_beads", lambda *a: {work.key: True})

    monkeypatch.setattr(Readiness, "of_beads", refresh)
    assert work.run(resume=True).outcome == "left"
    assert work.row()["reason"] == "bead_canceled"
    assert not work.txn.bundles()


def test_pending_request_can_refresh_unknown_bead(
    work: Paused, monkeypatch: pytest.MonkeyPatch
) -> None:
    with monkeypatch.context() as patch:
        patch.setattr(Readiness, "of_provider", lambda *a: "offline")
        assert work.run(resume=True).outcome == "deferred"
    monkeypatch.setattr("sase.agent.bead_cancel.cancel_stops_agents", lambda: True)
    answers: dict[str, bool] = {}
    monkeypatch.setattr(facts, "_canceled_beads", lambda *a: answers)
    assert work.run().outcome == "deferred"
    assert not work.txn.bundles()

    def refresh(self: Readiness, project: str) -> None:
        answers[work.key] = False

    monkeypatch.setattr(Readiness, "of_beads", refresh)
    assert work.run().outcome == "back"


def test_stop_during_downtime_wins_over_resume(work: Paused) -> None:
    from sase.agent._user_kill_intent import user_kill_intent_path
    from tests._reboot_helpers import write_json

    write_json(user_kill_intent_path(work.key), {"mode": "kill", "pid": work.turn.pid})
    assert work.run(resume=True).outcome == "left"
    assert not work.row()["resume_requested"] and not work.txn.bundles()


def test_missing_journal_after_possible_dispatch_blocks_retry(
    work: Paused, monkeypatch: pytest.MonkeyPatch
) -> None:
    def lost(*args: Any, **kw: Any) -> None:
        raise OSError("admission connection lost")

    monkeypatch.setattr(dispatch, "dispatch_recovery_admission", lost)
    work.run(resume=True)
    assert work.txn.record()["launch_stage"] == "dispatching"
    work.resolver_died(monkeypatch)
    settle_launches(work.machine.store)
    assert work.row()["state"] == "needs_you"
    assert work.txn.record()["state"] == "resolving"
    assert work.run(resume=True).outcome == "left"
    assert work.row()["launches"] == 1


def test_cancellation_at_dispatch_is_not_accepted(
    work: Paused, monkeypatch: pytest.MonkeyPatch
) -> None:
    original = dispatch.dispatch_recovery_admission

    def cancel(*args: Any, **kw: Any) -> Any:
        monkeypatch.setattr("sase.agent.bead_cancel.cancel_stops_agents", lambda: True)
        monkeypatch.setattr(facts, "_canceled_beads", lambda *a: {work.key: True})
        return original(*args, **kw)

    monkeypatch.setattr(dispatch, "dispatch_recovery_admission", cancel)
    assert work.run(resume=True).outcome == "not_started"
    assert work.txn.record()["state"] == "held"
    assert work.run().outcome == "left"
    assert not work.txn.provider_calls


@pytest.mark.parametrize(
    "stage", ["starting", "begin_resolution", "record_launch", "complete_resolution"]
)
def test_crash_between_durable_writes(
    work: Paused, monkeypatch: pytest.MonkeyPatch, stage: str
) -> None:
    cas = ledger.cas_advance_record

    def interrupt(*args: Any, **kw: Any) -> Any:
        if stage == "starting":
            raise Interrupted
        saved = cas(*args, **kw)
        if args[1]["event"] == stage:
            assert saved["launch_identity"] == work.row()["launch_id"]
            raise Interrupted
        return saved

    with monkeypatch.context() as patch, pytest.raises(Interrupted):
        if stage == "starting":
            patch.setattr(successor, "recover_hijacked_agent", interrupt)
        else:
            patch.setattr(ledger, "cas_advance_record", interrupt)
        work.run(resume=True)
    assert work.row()["state"] == "starting"
    work.resolver_died(monkeypatch)
    (settled,) = settle_launches(work.machine.store)
    if stage == "complete_resolution":
        assert settled.outcome == "back"
        assert parent_done(work.txn)["recovery"]["successor"] == "acme--4"
    else:
        assert settled.outcome == "not_started", settled
        assert work.row()["resume_requested"]
        assert work.run().outcome == "back"
    assert len(work.txn.provider_calls) == 1


def test_interrupted_confirmation_repairs_from_ack_after_second_boot(
    work: Paused, monkeypatch: pytest.MonkeyPatch
) -> None:
    def interrupt(*a: Any, **kw: Any) -> None:
        raise Interrupted

    with monkeypatch.context() as patch, pytest.raises(Interrupted):
        patch.setattr(recover_settle, "_cas_advance", interrupt)
        work.run(resume=True)
    before = work.row()
    work.machine.restart("c", after=60)
    assert work.machine.state().carried[work.key].agent == before
    work.resolver_died(monkeypatch)
    (result,) = settle_launches(work.machine.store)
    assert result.outcome == "back", result
    assert work.row()["launch_id"] == before["launch_id"]
    assert len(work.txn.provider_calls) == 1
    assert not work.machine.state().carried


def test_late_ack_must_prove_inheritance_before_takeover(
    work: Paused, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The child was launched but its acknowledgement wasn't yet readable.
    result = continue_turn(
        work.machine.store,
        work.key,
        resume=work.hold,
        seconds=0,
        deps=replace(work.txn.deps(), read_ack=lambda path: None),
    )
    assert result.outcome == "starting", result
    assert not work.txn.terminations
    record = work.txn.record()
    path = Path(record["successor_artifacts_dir"]) / "hijack_recovery_ack.json"
    saved = path.read_bytes()
    change_json(path, lambda ack: ack.update(goal="another goal"))
    work.resolver_died(monkeypatch)
    settle_launches(work.machine.store)
    assert work.row()["state"] == "needs_you"
    assert work.txn.record()["state"] == "resolving"
    path.write_bytes(saved)
    (settled,) = settle_launches(work.machine.store)
    assert settled.outcome == "back", settled
    assert len(work.txn.provider_calls) == 1


@pytest.mark.parametrize("state", ["waiting", "uncertain"])
def test_unconfirmed_launch_never_starts_another(
    work: Paused, monkeypatch: pytest.MonkeyPatch, state: str
) -> None:
    def interrupt(*a: Any, **kw: Any) -> None:
        raise Interrupted

    with monkeypatch.context() as patch, pytest.raises(Interrupted):
        patch.setattr(dispatch, "dispatch_recovery_admission", interrupt)
        work.run(resume=True)
    work.resolver_died(monkeypatch)
    monkeypatch.setattr(
        evidence,
        "_observe_admission",
        lambda request, **kw: {
            "request_id": request,
            "state": state,
            "in_flight": state == "waiting",
        },
    )
    work.machine.restart("c", after=60)
    settle_launches(work.machine.store)
    assert work.row()["state"] == ("starting" if state == "waiting" else "needs_you")
    work.run(resume=True)
    assert work.row()["launches"] == 1
    assert work.txn.record()["state"] == "resolving"
    assert not work.txn.provider_calls


@pytest.mark.parametrize("action", ["dismiss", "expire", "continue"])
def test_ordinary_recovery_is_observed_even_after_settlement(
    work: Paused, action: str
) -> None:
    if action == "continue":
        assert work.txn.recover().kind == "launched"
    elif action == "dismiss":
        record = ledger.cas_advance_record(
            work.txn.record(), {"event": "begin_resolution", "action": "dismiss"}
        )
        ledger.cas_advance_record(record, {"event": "complete_resolution"})
    else:
        ledger.cas_advance_record(work.txn.record(), {"event": "expire"})
    (result,) = settle_launches(work.machine.store)
    assert result.outcome == ("back" if action == "continue" else "left")
    assert not settle_launches(work.machine.store)
    assert (
        work.row()["reason"]
        == {
            "continue": "hold_resolved",
            "dismiss": "hold_dismissed",
            "expire": "hold_expired",
        }[action]
    )


def test_job_two_resumes_and_panel_share_one_admission(
    work: Paused, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The CLI already requested a resume but lost its network.
    with monkeypatch.context() as patch:
        patch.setattr(Readiness, "of_provider", lambda *a: "offline")
        assert work.run(resume=True).outcome == "deferred"
    start = threading.Barrier(4)
    monkeypatch.setattr(successor, "RecoveryDeps", work.txn.deps)

    def race(i: int) -> None:
        start.wait(timeout=10)
        if i == 0:
            recovery.recover(work.machine.store, seconds=30)
        elif i == 1:
            recover_hijacked_agent(
                work.txn.hijack_id,
                action="continue",
                deps=work.txn.deps(),
                expected_hijack_id=work.txn.hijack_id,
                expected_revision=work.hold["revision"],
            )
        else:
            work.run(resume=True)

    with ThreadPoolExecutor(max_workers=4) as pool:
        list(pool.map(race, range(4)))
    settle_launches(work.machine.store)
    assert work.row()["state"] == "back"
    assert len(work.txn.provider_calls) == len(work.txn.bundles()) == 1
