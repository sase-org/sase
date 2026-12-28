"""Boot discovery, durable pause checkpoints and the job that consumes them."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from sase.ace.scheduler.stale_running_cleanup import cleanup_stale_running_entries
from sase.agent.hijack import ledger
from sase.core.process_identity import process_identity_token
from sase.reboot import _pause_stop, facts, pause, scan, successor
from sase.reboot.claims import RestartClaims
from sase.reboot.facts import judge_turns, read_claims
from sase.reboot.readiness import Readiness
from sase.reboot.recovery import due_agents, look_after_boot, recover
from sase.reboot.status import agent_statuses
from tests._reboot_helpers import Agents, Machine, change_json
from tests.test_reboot_pause import _plan, _turn
from tests.test_reboot_successor import Paused
from tests.workspace_provider.test_rescue._helpers import init_repo, redirect_state


@pytest.fixture
def agents(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Agents:
    redirect_state(tmp_path, monkeypatch)
    machine = Machine(monkeypatch)
    machine.restart("a")
    monkeypatch.setattr("sase.agent.bead_cancel.cancel_stops_agents", lambda: False)
    agents = Agents(machine, tmp_path)
    init_repo(agents.workspace)
    return agents


def _opt_in(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("sase.config.get_reboot_continue_after_unplanned", lambda: True)


def test_checkpoint_before_capture_and_after_pin(
    agents: Agents, monkeypatch: pytest.MonkeyPatch
) -> None:
    machine = agents.machine
    turn = _turn(agents)
    key = turn.turn_dir
    waiting = agents.waiting("sibling", workspace=13)
    machine.boot("b")
    # Exhaust this pass between classification and the first snapshot.
    for _ in range(10):
        if machine.scan(seconds=0).decided:
            break
    state = machine.state()
    assert state.agent_row(key)["state"] == "pausing"
    assert state.turns[key] == turn and not ledger.list_active_records()
    assert due_agents(state) == [str(waiting)]
    assert RestartClaims().owner(key, turn.process_identity) == "restart"
    assert cleanup_stale_running_entries() == 0
    assert not read_claims(turn.project_file)[0].pinned

    with monkeypatch.context() as patch:
        patch.setattr(_pause_stop, "ensure_hijacked_settlement", lambda *a, **kw: None)
        result = machine.scan()
    assert not result.complete and result.unfinished
    assert machine.state().unhandled_boot_ids == ("a",)
    (stopping,) = ledger.list_active_records()
    assert stopping["state"] == "stopping"
    assert cleanup_stale_running_entries() == 0
    assert read_claims(turn.project_file)[0].pinned
    assert machine.state().turns[key] == turn

    # A second power cut cannot turn this into a different pause.
    _opt_in(monkeypatch)
    machine.boot("c", after=60)
    done = recover(machine.store, seconds=30)
    assert (done.settled, done.notices, done.back) == (True, 1, 0)
    row = machine.state().agent_row(key)
    assert (row["state"], row["reason"]) == ("held", "repeated_restart")
    assert row["hold"]["hijack_id"] == stopping["hijack_id"]
    assert row["hold"]["restart_id"] == "boot-b" and row["hold"]["work_saved"]
    assert machine.state().unhandled_boot_ids == ()
    assert not recover(machine.store, seconds=30).notices


def test_a_slow_failed_pause_goes_behind_the_others(
    agents: Agents, monkeypatch: pytest.MonkeyPatch
) -> None:
    machine = agents.machine
    keys = {
        str(agents.working(name, workspace=n))
        for n, name in enumerate(("one", "two"), 12)
    }
    machine.boot("b")
    attempted: list[str] = []

    def interrupt(target: Any, *args: Any, **kwargs: Any) -> None:
        attempted.append(target.artifacts_dir)
        raise OSError("interrupted after pinning")

    with monkeypatch.context() as patch:
        patch.setattr(_pause_stop, "ensure_hijacked_settlement", interrupt)
        for n in range(2):
            patch.setattr(
                scan._Scan, "_out_of_time", lambda self, limit=n: len(attempted) > limit
            )
            assert not machine.scan().complete
            assert len(attempted) == n + 1
    assert set(attempted) == keys
    assert machine.scan().complete
    assert all(machine.state().agent_row(key)["hold"]["work_saved"] for key in keys)


def test_a_later_opt_in_does_not_change_an_earlier_user_decision(
    agents: Agents, monkeypatch: pytest.MonkeyPatch
) -> None:
    machine = agents.machine
    turn = _turn(agents)
    machine.boot("b")
    assert machine.scan().complete
    held = machine.state().agent_row(turn.turn_dir)
    _opt_in(monkeypatch)
    carried = machine.restart("c")
    (judged,) = judge_turns(carried, [turn])
    assert judged.verdict["hold"] == held["hold"]
    assert judged.verdict["verdict"] == "hold"
    assert machine.scan().complete
    assert not due_agents(machine.state())


def test_planned_pause_keeps_consent_only_for_its_member(
    agents: Agents, monkeypatch: pytest.MonkeyPatch
) -> None:
    machine = agents.machine
    turn = _turn(agents)
    signals = _plan(machine, turn, monkeypatch)
    saved = pause.pause_turn(machine.store, "planned", turn)
    assert saved.work_saved
    machine.advance({"event": "reboot_ordered"})
    other = agents.waiting("family--next", workspace=13, agent_session="family")
    machine.boot("b")
    assert look_after_boot(machine.store, seconds=30) is None
    state = machine.state()
    assert state.agent_row(turn.turn_dir)["hold"] == saved.hold
    assert state.agent_row(str(other))["how"] == "start"
    assert set(due_agents(state)) == {str(other), turn.turn_dir}
    (judged,) = judge_turns(state, [turn])
    assert judged.verdict["consent"] == "planned"
    assert signals == [turn.pid]


@pytest.mark.parametrize("finishing", [False, True])
def test_startup_preserves_work_even_when_capture_fails(
    agents: Agents, monkeypatch: pytest.MonkeyPatch, finishing: bool
) -> None:
    _opt_in(monkeypatch)
    machine = agents.machine
    turn = _turn(
        agents, lifecycle_phase="finalizing" if finishing else "provider_running"
    )

    def fail(record: Any) -> None:
        raise OSError("unreadable pack")

    monkeypatch.setattr(pause, "verify_workspace_snapshots", fail)
    machine.boot("b")
    assert look_after_boot(machine.store, seconds=30) is None
    state = machine.state()
    status = agent_statuses(state)[turn.turn_dir]
    assert (status.status, status.save_state, status.save_reason) == (
        "paused",
        "failed",
        "unreadable pack",
    )
    assert status.finishing is finishing
    assert not due_agents(state) and read_claims(turn.project_file)[0].pinned


def test_finishing_evidence_survives_settlement_and_later_opt_in(
    agents: Agents, monkeypatch: pytest.MonkeyPatch
) -> None:
    _opt_in(monkeypatch)
    machine = agents.machine
    turn = _turn(agents, finalizer_status={"phase": "executing"})
    machine.boot("b")
    assert machine.scan().complete
    row = machine.state().agent_row(turn.turn_dir)
    assert row["hold"]["work_saved"] and row["hold"]["finishing"]
    assert row["reason"] == "finishing"
    change_json(
        Path(turn.turn_dir) / "agent_meta.json",
        lambda meta: meta.pop("finalizer_status"),
    )
    machine.boot("c")
    assert machine.scan().complete
    state = machine.state()
    (judged,) = judge_turns(state, [turn])
    assert judged.verdict["reason"] == "finishing"
    assert judged.verdict["hold"] == row["hold"] and not due_agents(state)


@pytest.mark.parametrize("outcome", ["continue", "off", "canceled", "repeat"])
def test_job_rechecks_automatic_consent_and_readiness(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, outcome: str
) -> None:
    work = Paused(tmp_path, monkeypatch)
    machine = work.machine
    _opt_in(monkeypatch)
    monkeypatch.setattr(successor, "RecoveryDeps", work.txn.deps)
    machine.boot("b")
    work.txn.token = process_identity_token(work.txn.pid)
    with monkeypatch.context() as patch:
        patch.setattr(
            Readiness, "of_git", lambda *args: pytest.fail("startup went online")
        )
        assert look_after_boot(machine.store, seconds=30) is None
    assert due_agents(machine.state()) == [work.key] and not work.txn.provider_calls
    work.txn.hijack_id = work.row()["hold"]["hijack_id"]
    with monkeypatch.context() as patch:
        patch.setattr(Readiness, "of_git", lambda *args: "offline")
        blocked = recover(machine.store, seconds=30)
    assert blocked.waiting == {work.key: "offline"} and not blocked.settled
    assert work.row()["launches"] == 0
    if outcome == "off":
        monkeypatch.setattr("sase.config.get_reboot_recover_agents", lambda: False)
    if outcome == "canceled":
        monkeypatch.setattr("sase.agent.bead_cancel.cancel_stops_agents", lambda: True)
        monkeypatch.setattr(facts, "_canceled_beads", lambda *args: {work.key: True})
    if outcome == "repeat":
        machine.boot("c", after=60)
    done = recover(machine.store, seconds=30)
    assert done.settled
    assert (
        work.row()["state"]
        == {
            "continue": "back",
            "off": "held",
            "canceled": "left_alone",
            "repeat": "held",
        }[outcome]
    )
    assert not recover(machine.store, seconds=30).notices
    assert len(work.txn.provider_calls) == int(outcome == "continue")
